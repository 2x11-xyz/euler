"""Exercise conditional edit completion with the real native journal and isolated model."""
import json
import os
import shutil
import sys
from pathlib import Path
import signal
import subprocess as sp
import tempfile

from coding import DONE, EDIT, FIXTURE, read_until, server, setup, start, stopped, terminal, verify
from rpc import BIN, call


FINAL = dict(EDIT, on_success='Changed subtraction to addition. No tests run.')


def pane(root, approve):
    if approve is None:
        run = dict(tool='run', argv=['python3', '-c', 'print(123)'], basis='Check Python')
        env = setup(root, run, FINAL)
    else:
        env = setup(root, FINAL)
        env['EULER_ASK'] = '1'
    env.update(HERDR_ENV='1', HERDR_BIN_PATH='/usr/bin/true', HERDR_PANE_ID='1', HERDR_SOCKET_PATH='unused')
    (root / 'euler').symlink_to(FIXTURE)
    client = root / 'integrations'
    client.mkdir()
    for name in ('herdr.py', 'euler.py'):
        shutil.copy(BIN.parent / 'integrations' / name, client)
    if approve == 'no-tty':
        proc = sp.run([sys.executable, client / 'herdr.py', 'Fix addition'], cwd=root / 'work',
                      env=env, stdin=sp.DEVNULL, capture_output=True, timeout=5)
        assert proc.returncode and b'interactive terminal' in proc.stderr
        assert 'a-b' in (root / 'work/calc.py').read_text()
        return
    with terminal(root, env, client / 'herdr.py', 'Fix addition', binary=sys.executable) as (p, fd):
        if approve is not None:
            preview = read_until(fd, b'Enter to deny:')
            assert b'a-b' in preview and b'a+b' in preview and FINAL['on_success'].encode() not in preview
            os.write(fd, b'yes\n' if approve else b'\n')
        applied = approve is not False
        answer = read_until(fd, (FINAL['on_success'] if applied else DONE['answer']).encode())
        assert (FINAL['on_success'].encode() in answer) == applied
        if approve is None:
            assert b'Enter to deny:' not in answer and b'opaque-canary' not in answer
            assert b'Check Python' in answer and b'exit 0\\n123' in answer
            assert answer.index(b'edited calc.py') < answer.index(FINAL['on_success'].encode())
        assert p.wait(timeout=3) == 0
    assert ('a+b' in (root / 'work/calc.py').read_text()) == applied


def applied(root):
    setup(root, FINAL)
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        assert 'answer' not in pending and 'a-b' in (root / 'work/calc.py').read_text()
        call(p, 'approve', {'token': pending['token']})
        done = stopped(p, 'complete')
        assert done['attempts'] == 1 and done['answer'] == FINAL['on_success']
        assert 'a+b' in (root / 'work/calc.py').read_text()
    journal = root / 'journal.jsonl'
    before = journal.read_bytes()
    assert FINAL['on_success'] in verify(root, pending['token'])
    with server(root) as p:
        assert call(p, 'resume') == done and journal.read_bytes() == before
        assert call(p, 'results') == dict(tool='finish', basis=EDIT['basis'], answer=FINAL['on_success'])
        call(p, 'prompt', dict(prompt='Explain', cursor=done['cursor']))
        assert stopped(p, 'complete')['attempts'] == 2
    assert len((root / 'calls').read_text().splitlines()) == 2
    # Only a new prompt can authorize another model call after an answered Result.
    rows = before.splitlines(keepends=True)
    extra = json.loads(rows[1])
    extra['id'] = len(rows) + 1
    journal.write_bytes(before + json.dumps(extra).encode() + b'\n')
    assert b'coding run complete' in sp.run([BIN, 'verify', journal], capture_output=True).stderr
    for bad in ({'answer': 'Tested successfully'}, {'output': 'Edit refused: stale'}):
        last = json.loads(rows[-1])
        last['event']['Code']['0']['Result'].update(bad)
        journal.write_bytes(b''.join(rows[:-1]) + json.dumps(last).encode() + b'\n')
        assert sp.run([BIN, 'verify', journal], capture_output=True).returncode != 0


def refused(root, mode):
    setup(root, FINAL)
    source = root / 'work/calc.py'
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        if mode == 'stale':
            source.write_text('changed\na-b\n')
        call(p, 'deny' if mode == 'denied' else 'approve', {'token': pending['token']})
        done = stopped(p, 'complete')
        assert done['attempts'] == 2 and call(p, 'results') == DONE
        assert 'a-b' in source.read_text()
    assert FINAL['on_success'] not in verify(root)


def invalid_target(root):
    setup(root, dict(FINAL, path='missing.py'))
    with server(root) as p:
        start(p)
        assert stopped(p, 'complete')['attempts'] == 2 and call(p, 'results') == DONE
    assert FINAL['on_success'] not in verify(root)


def uncertain(root):
    setup(root, FINAL)
    journal = root / 'journal.jsonl'
    with server(root) as p:
        call(p, 'start', dict(prompt='Fix', work=dict(max_calls=3, checkpoint_every=1, edit_paths=['calc.py'])))
        done = stopped(p, 'complete')
        assert done['attempts'] == 1 and 'token' not in done and call(p, 'resume') == done
    # Lost the synced result. Even a matching operator report isn't a native success.
    journal.write_bytes(b''.join(journal.read_bytes().splitlines(keepends=True)[:-1]))
    with server(root) as p:
        unknown = stopped(p, 'unknown')
        call(p, 'resolve', dict(token=unknown['token'], output='edited calc.py'))
        paused = stopped(p, 'checkpoint')
        call(p, 'resume', dict(token=paused['token']))
        assert stopped(p, 'complete')['attempts'] == 2 and call(p, 'results') == DONE


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(20)
    for approve in (None, False, True, 'no-tty'):
        with tempfile.TemporaryDirectory() as temp:
            pane(Path(temp), approve)
    for case in (applied, lambda r: refused(r, 'denied'), lambda r: refused(r, 'stale'), invalid_target, uncertain):
        with tempfile.TemporaryDirectory() as temp:
            case(Path(temp))
    print('PASS: one-call edit, replay integrity, follow-up, denial, stale edit and manual recovery')
