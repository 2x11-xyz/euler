"""Synchronous client for native Euler coding sessions, one journal per task."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import tempfile
import time

EULER = Path(__file__).resolve().parents[1] / "euler"


class Rejected(RuntimeError):
    """The native server explicitly rejected a request, not a lost reply."""


def _workspace(cwd):
    path = Path.cwd() if cwd is None else Path(cwd).resolve(strict=True)
    if not path.is_dir():
        raise NotADirectoryError(path)
    if (Path.home() / ".local/share/euler/runs").resolve().is_relative_to(path):
        raise ValueError("Choose a workspace that does not contain Euler journals")
    return path


class Session:
    def __init__(self, journal=None, *, cwd=None, deadline=None):
        self._cwd = _workspace(cwd)
        self._deadline = deadline
        self.journal = None if journal is None else Path(journal).absolute()
        if self.journal is not None and (not self.journal.is_file() or self.journal.is_symlink()):
            raise ValueError("Expected an existing regular journal")
        self._id = 0
        self._poisoned = False
        self._stderr = None

    def __enter__(self):
        fresh = self.journal is None
        if fresh:
            runs = Path.home() / ".local/share/euler/runs"
            runs.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, path = tempfile.mkstemp(dir=runs, suffix=".jsonl")
            os.close(fd)
            self.journal = Path(path).absolute()
        self._stderr = tempfile.TemporaryFile()
        try:
            self._proc = subprocess.Popen(
                [EULER, "rpc", self.journal, "--code"], cwd=self._cwd,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._stderr,
                start_new_session=True,
            )
        except OSError:
            self._stderr.close()
            self._stderr = None
            if fresh:
                self.journal.unlink(missing_ok=True)
                self.journal = None
            raise
        self.pid = self._proc.pid
        return self

    def _stderr_tail(self):
        if self._stderr is None:
            return ""
        try:
            self._stderr.seek(0, os.SEEK_END)
            size = self._stderr.tell()
            self._stderr.seek(max(0, size - 4096))
            raw = self._stderr.read(4096)
            return raw.decode("utf-8", errors="replace").strip()[-512:]
        except OSError:
            return ""

    def _poison(self):
        self._poisoned = True
        proc = getattr(self, "_proc", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _reply(self):
        # One outstanding request. Bound partial replies as well as silence.
        poll = select.poll()
        poll.register(self._proc.stdout, select.POLLIN)
        deadline = time.monotonic() + 10
        if self._deadline is not None:
            deadline = min(deadline, self._deadline)
        data = bytearray()
        while not data.endswith(b"\n"):
            left = deadline - time.monotonic()
            if left <= 0 or not poll.poll(left * 1000):
                self._poison()
                raise TimeoutError("No response from Euler RPC")
            chunk = os.read(self._proc.stdout.fileno(), 65536)
            if not chunk:
                self._poison()
                detail = self._stderr_tail()
                msg = f"Unexpected EOF from Euler RPC: {detail}" if detail else "Unexpected EOF from Euler RPC"
                raise RuntimeError(msg)
            data.extend(chunk)
            if len(data) > 2 * 1024 * 1024:
                self._poison()
                raise RuntimeError("Oversized Euler reply")
        try:
            return json.loads(data)
        except ValueError as exc:
            self._poison()
            raise RuntimeError("Malformed JSON from Euler RPC") from exc

    def _check_deadline(self):
        if self._deadline is not None and time.monotonic() >= self._deadline:
            raise TimeoutError("Euler session timed out")

    def call(self, method, **params) -> dict:
        if self._poisoned:
            raise RuntimeError("Euler RPC session closed after transport error; reopen journal")
        self._check_deadline()
        self._id += 1
        request = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        try:
            self._proc.stdin.write(json.dumps(request).encode() + b"\n")
            self._proc.stdin.flush()
        except OSError:
            self._poison()
            raise
        reply = self._reply()
        self._check_deadline()
        if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or
                type(reply.get("id")) is not int or reply["id"] != self._id or
                ("result" in reply) == ("error" in reply)):
            self._poison()
            raise RuntimeError("Invalid Euler RPC envelope")
        if "error" in reply:
            error = reply["error"]
            if not isinstance(error, dict) or not isinstance(error.get("message"), str) or type(error.get("code")) is not int:
                self._poison()
                raise RuntimeError("Invalid Euler RPC error")
            raise Rejected(error["message"])
        result = reply["result"]
        if not isinstance(result, dict):
            self._poison()
            raise RuntimeError("Invalid Euler RPC result")
        if method not in ("event", "results"):
            state = result.get("state")
            if (state not in ("running", "approval", "complete", "unknown", "ready", "checkpoint", "failed") or
                    result.get("running") is not (state == "running") or
                    state == "complete" and not isinstance(result.get("answer"), str) or
                    state == "checkpoint" and not (isinstance(result.get("token"), str) and result["token"]) or
                    state == "approval" and not (isinstance(result.get("proposal"), dict) and
                                                isinstance(result.get("token"), str) and result["token"])):
                self._poison()
                raise RuntimeError("Invalid Euler status")
        return result

    def __exit__(self, exc_type, exc, tb):
        proc = self._proc
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # Native workers lead separate process groups inside our session.
                # On a wedged supervisor, kill those groups before losing the parent.
                try:
                    children = Path(f"/proc/{self.pid}/task/{self.pid}/children").read_text()
                except (FileNotFoundError, ProcessLookupError):
                    children = ""
                for pid in [*map(int, children.split()), self.pid]:
                    try:
                        if os.getsid(pid) == self.pid:
                            os.killpg(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
        finally:
            proc.stdout.close()
            if self._stderr is not None:
                self._stderr.close()
                self._stderr = None


def run(tasks, *, concurrency=1, model=None, thinking=None, cwd=None, approve=None, cancel=None):
    """Return one status and private journal path per prompt, in input order.

    Edits and unsandboxed commands run automatically unless EULER_ASK=1
    pauses them or you supply approve(index, proposal). Return True to
    approve once, False to deny or None to pause. A set cancellation event
    also stops queued work.
    """

    if not isinstance(tasks, (list, tuple)) or not all(isinstance(t, str) and t.strip() for t in tasks):
        raise ValueError("tasks must be a list or tuple of nonblank strings")
    if type(concurrency) is not int or not 1 <= concurrency <= 4:
        raise ValueError("concurrency must be an integer from 1 to 4")
    if approve is not None and not callable(approve):
        raise TypeError("approve must be callable")
    cwd = _workspace(cwd)
    options = {k: v for k, v in dict(model=model, thinking=thinking).items() if v is not None}
    if not all(isinstance(v, str) for v in options.values()):
        raise TypeError("model and thinking must be strings")
    if approve is not None:
        options["ask"] = True
    tasks = tuple(tasks)
    results = [dict(state="cancelled", journal=None) for _ in tasks]
    active = {}
    cursor = 0

    def cancelled():
        return cancel is not None and cancel.is_set()

    with ExitStack() as cleanup:
        while active or (cursor < len(tasks) and not cancelled()):
            while cursor < len(tasks) and len(active) < concurrency and not cancelled():
                i = cursor
                cursor += 1
                slot = cleanup.enter_context(ExitStack())
                try:
                    s = Session(cwd=cwd)
                    slot.enter_context(s)
                except (OSError, ValueError) as exc:
                    results[i] = dict(state="failed", failure=str(exc), journal=None)
                    slot.close()
                    continue
                try:
                    s.call("start", prompt=tasks[i], **options)
                except (OSError, RuntimeError, ValueError) as exc:
                    state = "failed" if isinstance(exc, Rejected) else "unknown"
                    results[i] = dict(state=state, failure=str(exc), journal=s.journal)
                    slot.close()
                else:
                    active[i] = s, slot
            for i, (s, slot) in list(active.items()):
                try:
                    status = s.call("cancel" if cancelled() else "status")
                except (OSError, RuntimeError, ValueError) as exc:
                    status = dict(state="unknown", failure=str(exc))
                token = status.pop("token", None)
                if status["state"] == "running":
                    continue
                if status["state"] == "approval" and approve is not None and not cancelled():
                    choice = approve(i, status["proposal"])
                    if choice is not None and type(choice) is not bool:
                        raise TypeError("approve must return True, False or None")
                    if choice is not None and not cancelled():
                        try:
                            s.call("approve" if choice else "deny", token=token)
                            continue
                        except (OSError, RuntimeError, ValueError) as exc:
                            status = dict(state="unknown", failure=str(exc))
                results[i] = dict(status, journal=s.journal)
                del active[i]
                slot.close()
            if active:
                time.sleep(0.1)
    return results
