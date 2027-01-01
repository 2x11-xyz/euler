"""Exercise the actual stdio server and isolated provider processes. Never uses quota."""
import fcntl
import json
import os
import signal
import subprocess as sp
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from durability import BIN, FIXTURE, offline

SPEC = dict(goal='Audit', tasks=['Count', 'Compare', 'Check'], evidence='Redacted observations', concurrency=2)


@contextmanager
def server(root, live=True):
    args = [FIXTURE if live else BIN, 'rpc', root / 'events'] + (['--live'] if live else [])
    with sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, env=dict(os.environ, PATH=str(root))) as proc:
        try:
            yield proc
        finally:
            if not proc.stdin.closed:
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except sp.TimeoutExpired:
                proc.kill()
                raise


def call(proc, method, params=None, error=None):
    request = dict(jsonrpc='2.0', id=method, method=method)
    if params is not None:
        request['params'] = params
    proc.stdin.write(json.dumps(request).encode() + b'\n')
    proc.stdin.flush()
    reply = json.loads(proc.stdout.readline())
    assert reply['id'] == method
    if error:
        assert error in reply['error']['message'], reply
    else:
        return reply['result']


def until(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise TimeoutError('no progress')


def children(proc):
    return Path(f'/proc/{proc.pid}/task/{proc.pid}/children').read_text().split()


def lifecycle(root):
    env = offline(root, 2, 3)
    journal = root / 'events'
    with server(root, False) as p:
        call(p, 'start', SPEC, error='--live')
        call(p, 'resume', error='--live')
        assert not journal.read_bytes() and not (root / 'calls').exists()
    with server(root) as p:
        call(p, 'start', SPEC | {'concurrency': 5}, error='concurrency')
        call(p, 'start', SPEC | {'model': 'other/gpt-6.2-sol'}, error='model')
        call(p, 'start', SPEC | {'thinking': 'extreme'}, error='thinking')
        assert not journal.read_bytes()
        selected = SPEC | {'model': 'openai/gpt-6.2-sol', 'thinking': 'medium'}
        assert call(p, 'start', selected)['running']
        call(p, 'start', SPEC, error='status')
        call(p, 'resume', error='running')
        call(p, 'results', error='completed')
        call(p, 'decide', error='read-only')
        until(lambda: call(p, 'status')['completed'] == 1)
        s = call(p, 'status')
        assert s['running'] and s['attempts'] == 3 and s['max_attempts'] == 6
        assert [j['agent'] for j in s['pending']] == [2, 3] and len(children(p)) == 2
        assert not s['retry_token']
        for j in s['pending']:
            ctx = call(p, 'context', {'id': j['call_id']})
            assert ctx['task'] == SPEC['tasks'][j['agent'] - 1]
            assert [e['id'] for e in ctx['evidence']] == [2]
        blocked = sp.run([BIN, 'rpc', journal, '--live'], env=env, input=b'', capture_output=True, timeout=2)
        assert blocked.returncode and b'in use' in blocked.stderr
        stopped = call(p, 'cancel')
        assert not stopped['running'] and not children(p)
        token = stopped['retry_token']
    before = journal.read_bytes()
    with server(root) as p:
        assert call(p, 'status')['retry_token'] == token
        call(p, 'resume', error='retry')
        call(p, 'resume', {'retry_token': token + '-stale'}, error='retry')
        assert journal.read_bytes() == before
        for agent in (2, 3):
            (root / f'block-{agent}').unlink()
        assert call(p, 'resume', {'retry_token': token})['running']
        until(lambda: not call(p, 'status')['running'])
        s = call(p, 'status')
        assert s['outcome'] == s['cursor'] and s['attempts'] == 6 and s['completed'] == 3
        results = call(p, 'results')
        assert [r['agent'] for r in results] == [1, 2, 3, 0]
        assert all('trace' not in r for r in results)
        assert results[-1]['decision']['refs'] == [r['id'] for r in results[:-1]]
        assert journal.read_bytes().startswith(before)
    assert (root / 'calls').read_text().splitlines().count('1') == 1
    assert (root / 'selections').read_text().splitlines() == ['gpt-6.2-sol medium'] * 4
    policy = dict(target='Roll out', identified=True, rationale='Synthetic test', refs=[s['outcome']],
                  states=[dict(probability_bp=10000, payoff=50)], ship_cost=1)
    final = journal.read_bytes()
    receipts = []
    with server(root, False) as p:
        assert call(p, 'results') == results
        for cost, action in [(1, 'ship'), (90, 'hold')]:
            policy['ship_cost'] = cost
            r = call(p, 'evaluate', policy)
            assert r['action'] == action
            receipts.append(r)
    for receipt in receipts:
        path = root / 'policy'
        path.write_text(json.dumps(receipt['assumptions']))
        assert receipt == json.loads(sp.check_output([BIN, 'evaluate', journal, path], env=env))
    with server(root) as p:
        assert not call(p, 'resume')['running']
    assert journal.read_bytes() == final


def provider_failure(root):
    # No fixture in the isolated PATH. A failed launch is observable and charged,
    # and recorded as a definitive preflight failure so resume needs no retry_token.
    with server(root) as p:
        call(p, 'start', SPEC)
        until(lambda: not call(p, 'status')['running'])
        s = call(p, 'status')
        assert s['failure'] and s['attempts'] == 1 and not s.get('retry_token')
        assert not children(p)
        offline(root)
        assert call(p, 'resume')['running']
        # Leave a partial frame on stdin: work must finish without more input.
        p.stdin.write(b'{"jsonrpc":"2.0",')
        p.stdin.flush()
        until(lambda: (root / 'calls').exists() and '0' in (root / 'calls').read_text().splitlines())
        p.stdin.write(b'"method":"status","id":7}\n')
        p.stdin.flush()
        assert json.loads(p.stdout.readline())['id'] == 7
        until(lambda: call(p, 'status')['outcome'])
        assert not call(p, 'status')['failure']


def disconnect(root, sig):
    offline(root, 1, 2)
    with server(root) as p:
        call(p, 'start', SPEC)
        until(lambda: len(children(p)) == 2)
        pids = children(p)
        if sig:
            p.send_signal(sig)
        else:
            p.stdin.close()
        p.wait(timeout=3)
        assert all(not Path('/proc', pid).exists() for pid in pids)
    with server(root) as p:
        token = call(p, 'status')['retry_token']
        assert token and call(p, 'resume', {'retry_token': token})['running']
        until(lambda: len(children(p)) == 2)
        stopped = call(p, 'cancel')
        assert stopped['exhausted'] and stopped['retry_token'] is None
        call(p, 'resume', {'retry_token': token}, error='retry')
        call(p, 'resume', error='not enough')
        assert call(p, 'status')['exhausted'] and not children(p)


def stalled_reader(root):
    offline(root, 1, 2)
    with server(root) as p:
        fcntl.fcntl(p.stdout, fcntl.F_SETPIPE_SZ, 4096)
        evidence = 'a' * 16000
        call(p, 'start', dict(SPEC, evidence=evidence))
        until(lambda: len(children(p)) == 2)
        pids = children(p)
        assert call(p, 'event', {'id': 2})['event']['Share']['0']['evidence'] == evidence
        p.stdin.write(b'{"jsonrpc":"2.0","method":"event","params":{"id":2},"id":7}\n')
        p.stdin.flush()
        assert p.wait(timeout=3) == 1
        assert all(not Path('/proc', pid).exists() for pid in pids)
    with server(root) as p:
        assert call(p, 'status')['retry_token'] and not children(p)


def redact_manual(root):
    secret = 'Bearer seeded-token'
    plan = dict(key='offline', goal='Count', tasks=['Audit'], concurrency=1)
    with server(root, False) as p:
        assert call(p, 'status')['cursor'] == 0

        def reject(method, params):
            journal = root / 'events'
            before = journal.read_bytes()
            call(p, method, params, error='credential')
            assert journal.read_bytes() == before
        for field in ('key', 'goal', 'tasks'):
            reject('submit', plan | {field: [secret] if field == 'tasks' else secret})
        assert call(p, 'submit', plan) == 1
        reject('dispatch', dict(evidence=secret))
        reject('observe', dict(agent=1, text=secret))
        assert call(p, 'observe', dict(agent=1, text='redacted')) == 2
        call(p, 'snapshot', dict(agent=1, visible=[2]))
        decision = dict(call_id=3, kind='conclusion', claim='Found', basis='Read', refs=[2], terminal=True)
        for field in ('claim', 'basis'):
            reject('decide', decision | {field: secret})
        assert call(p, 'decide', decision) == 4


def boundaries(root):
    other = root / 'other'
    other.mkdir()
    for folder in (root, other):
        offline(folder, 1, 2)
    refused = sp.run([BIN, 'rpc', root / 'events', '--live'], stdin=sp.DEVNULL, capture_output=True, timeout=3)
    assert refused.returncode == 1 and b'pipe' in refused.stderr
    with server(root) as p, server(other) as q:
        for child in (p, q):
            child.stdin.write(json.dumps(dict(jsonrpc='2.0', method='start', params=SPEC)).encode() + b'\n')
            child.stdin.flush()
            assert call(child, 'status')['cursor'] == 0
            call(child, 'start', SPEC)
            until(lambda: len(children(child)) == 2)
        a, b = call(p, 'cancel'), call(q, 'cancel')
        assert a['cursor'] == b['cursor'] and a['retry_token'] != b['retry_token']
        call(p, 'resume', {'retry_token': b['retry_token']}, error='stale')
        assert not children(p)
    # Replay a crash after saving the plan and evidence but before any launch.
    journal = root / 'events'
    journal.write_bytes(b''.join(journal.read_bytes().splitlines(keepends=True)[:2]))
    (root / 'fail-1').touch()
    with server(root) as p:
        assert call(p, 'resume')['running']
        until(lambda: len(children(p)) == 2)
        (root / 'block-1').unlink()
        until(lambda: call(p, 'status')['failure'])
        assert not children(p) and call(p, 'status')['retry_token']
    with server(other) as p:
        assert call(p, 'resume', {'retry_token': b['retry_token']})['running']
        until(lambda: len(children(p)) == 2)
        pids = children(p)
        p.stdin.write(b'{')
        p.stdin.close()
        assert p.wait(timeout=3) == 1
        assert all(not Path('/proc', pid).exists() for pid in pids)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    signal.alarm(30)
    for case in (stalled_reader, redact_manual):
        with tempfile.TemporaryDirectory() as tmp:
            case(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        lifecycle(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        provider_failure(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        boundaries(Path(tmp))
    for sig in (None, signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        with tempfile.TemporaryDirectory() as tmp:
            disconnect(Path(tmp), sig)
    print('PASS: live gating, bounded fan-out, status, cancel, reconnect, consent, results, evaluation, EOF, SIGINT, exhaustion')
