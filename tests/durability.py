"""Linux black-box acceptance. Only --live permits real ChatGPT calls."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / 'euler'
FIXTURE = ROOT / 'target/test-host'


def offline(root, *blocked):
    provider = root / 'responses'
    provider.write_text(f'#!{sys.executable}\n' + Path(__file__).with_name('responses.py').read_text())
    provider.chmod(0o700)
    for agent in blocked:
        (root / f'block-{agent}').touch()
    return dict(os.environ, PATH=str(root))


def interrupt(proc):
    # Euler puts workers in separate process groups. Adopt and reap them, not
    # just the supervisor. A child PID can't be reused before we wait for it.
    proc.kill()
    proc.wait()
    while True:
        children = Path('/proc/thread-self/children').read_text().split()
        if not children:
            return
        for child in map(int, children):
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)


def run(root, live, api_key=False):
    if live:
        env = {k: v for k, v in os.environ.items() if k in ('HOME', 'PATH', 'USER', 'LANG', 'LC_ALL', 'TMPDIR', 'SSL_CERT_FILE', 'SSL_CERT_DIR')}
        env['EULER_MODEL'] = 'openai/gpt-6.3-astra'
        if api_key and 'OPENAI_API_KEY' in os.environ:
            env['OPENAI_API_KEY'] = os.environ['OPENAI_API_KEY']
    else:
        env = offline(root, 3, 4)
    binary = BIN if live else FIXTURE
    offline_env = dict(env, PATH='')

    def command(*args, environment=offline_env, error=None):
        with sp.Popen([binary, *args], cwd=root, env=environment, stdout=sp.PIPE, stderr=sp.PIPE) as p:
            try:
                output, errors = p.communicate(timeout=600)
            except BaseException:
                interrupt(p)
                raise
            if error:
                assert p.returncode == 1 and error in errors, errors
            else:
                assert p.returncode == 0, errors
            return output

    def timeout(*_):
        raise TimeoutError('no fourth launch')

    signal.signal(signal.SIGALRM, timeout)
    proc = sp.Popen([binary, 'run', ROOT / 'examples/visits.json'], cwd=root, env=env, stderr=sp.PIPE)
    try:
        signal.alarm(400)
        for line in proc.stderr:
            if line.startswith(b'Agent 1:'):
                journal, = root.glob('euler-*.jsonl')
                assert journal.stat().st_mode & 0o777 == 0o600
                assert b'provisional' in command('status', journal)
                command('resume', journal, error=b'journal in use')
            if line.startswith(b'Agent 4:'):
                break  # fourth launch follows the second synced worker decision
        else:
            raise AssertionError('run stopped before the fourth launch')
    finally:
        signal.alarm(0)
        interrupt(proc)
    assert proc.returncode == -signal.SIGKILL
    prefix = journal.read_bytes()
    status = command('status', journal)
    assert b'Workers: 2/4' in status and b'Attempts: 4/7' in status
    assert status.count(b'no recorded result') == 2
    command('resume', journal, error=b'--retry-uncertain')
    assert journal.read_bytes() == prefix
    if not live:
        for agent in (3, 4):
            (root / f'block-{agent}').unlink()
    report = command('resume', journal, '--retry-uncertain', environment=env)
    final = journal.read_bytes()
    assert final.startswith(prefix)
    assert report == command('verify', journal) == command('resume', journal)
    assert final == journal.read_bytes()
    entries = [json.loads(line) for line in final.splitlines()]
    calls = {e['id']: e['event']['Snapshot']['0']['agent'] for e in entries if 'Snapshot' in e['event']}
    attempts = [calls[e['event']['Attempt']['call_id']] for e in entries if 'Attempt' in e['event']]
    decisions = {e['id']: e['event']['Decide']['0'] for e in entries if 'Decide' in e['event']}
    assert attempts[:4] == [1, 2, 3, 4] and attempts[-1] == 0
    assert sorted(calls.values()) == sorted(calls[d['call_id']] for d in decisions.values()) == list(range(5))
    parent = decisions.pop(len(entries))
    assert calls[parent['call_id']] == 0 and sorted(parent['refs']) == sorted(decisions)
    assert all(d['refs'] == [2] for d in decisions.values())
    settled = {calls[d['call_id']] for i, d in decisions.items() if i <= prefix.count(b'\n')}
    assert len(settled) == 2 and sorted(attempts[4:-1]) == sorted({1, 2, 3, 4} - settled)
    if not live:
        launched = (root / 'calls').read_text().splitlines()
        assert all(launched.count(str(i)) == 1 for i in (0, 1, 2))
    print('PASS: SIGKILL at 2/4, refused implicit retry, reaped children, 7/7 attempts, 5 decisions, identical replay')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='use ChatGPT quota, including two uncertain retries')
    parser.add_argument('--api-key', action='store_true', help='with --live, permit OPENAI_API_KEY billing instead of ChatGPT quota')
    args = parser.parse_args()
    if not __debug__ or ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise RuntimeError('requires Linux and enabled assertions')
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), args.live, args.api_key)
