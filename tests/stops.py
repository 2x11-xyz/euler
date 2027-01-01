"""Offline stop attribution through the real coding RPC, CLI and journal."""
from contextlib import contextmanager
import json
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile

from coding import DONE, EDIT, server, setup, start, stopped, verify
from rpc import BIN, call, until


def failure(root, action, reason):
    env = setup(root, action)
    journal = root / 'journal.jsonl'
    with server(root) as p:
        start(p)
        lost = stopped(p, 'unknown')
        assert lost['stop_reason'] == reason and lost['attempts'] == 1
        assert call(p, 'cancel')['cursor'] == lost['cursor']
    rows = journal.read_bytes().splitlines(keepends=True)
    stop = json.loads(rows[-1])
    assert stop['event']['Code']['0'] == {'Stopped': {'reason': reason}}
    assert b'private-canary' not in journal.read_bytes()
    status = sp.check_output([BIN, 'status', journal], env=env, text=True)
    assert 'Stopped: ' + reason in status
    with server(root) as p:
        restored = call(p, 'status')
        assert all(restored[k] == lost[k] for k in ('token', 'attempts', 'cursor', 'stop_reason'))
        call(p, 'resume', dict(token='stale'), error='retry')
        call(p, 'resume', dict(token=restored['token']))
        done = stopped(p, 'complete')
        assert done['attempts'] == 2 and 'stop_reason' not in done
    assert 'Stopped: ' + reason in verify(root, restored['token'])
    assert json.loads((root / 'calls').read_text().splitlines()[1])['history'] == []
    for forged in ('private-canary', 'command_timeout', 'budget', None):
        entry = json.loads(rows[-1])
        if forged:
            entry['event']['Code']['0']['Stopped']['reason'] = forged
        else:
            entry['id'] += 1
        journal.write_bytes(b''.join(rows[:-1] if forged else rows) + json.dumps(entry).encode() + b'\n')
        bad = sp.run([BIN, 'status', journal], capture_output=True)
        assert bad.returncode and b'invalid coding stop' in bad.stderr


def provider_stop(root, reason, payload=b'', code=0, usage=None):
    setup(root)
    (root / 'payload').write_bytes(payload)
    (root / 'responses').write_text(f'''#!{sys.executable}
import pathlib, sys
sys.stdin.buffer.read()
sys.stdout.buffer.write(pathlib.Path(__file__).with_name('payload').read_bytes())
sys.exit({code})
''')
    with server(root) as p:
        start(p)
        lost = stopped(p, 'unknown')
        assert lost['stop_reason'] == reason, lost
    with server(root) as p:
        assert call(p, 'status')['stop_reason'] == reason
        call(p, 'resume', error='retry')
    data = (root / 'journal.jsonl').read_bytes()
    assert b'private-canary' not in data
    assert json.loads(data.splitlines()[-1])['event']['Code']['0']['Stopped'].get('usage') == usage


def provider_stages():
    for code, reason in [(44, 'framing_error'), (45, 'transport_error'),
                         (46, 'transport_error')]:
        with tempfile.TemporaryDirectory() as tmp:
            provider_stop(Path(tmp), reason, code=code)

    usage = dict(input_tokens=17, input_tokens_details=dict(cached_tokens=5), output_tokens=4)
    reply = dict(id='r', model='gpt-6.3-astra', status='completed', output=[], usage=usage)
    completed = json.dumps(dict(type='response.completed', response=reply)).encode() + b'\n'
    for tail, reason in [(b'{', 'framing_error'), (b'{}\n', 'validation_error')]:
        with tempfile.TemporaryDirectory() as tmp:
            provider_stop(Path(tmp), reason, completed + tail, usage=usage)

    def item(i, ident):
        part = dict(type='reasoning', id=ident, summary=[], encrypted_content='private-canary')
        return json.dumps(dict(type='response.output_item.done', output_index=i, item=part)).encode() + b'\n'

    for payload, reason in [
        (b'private-canary', 'framing_error'),
        (b' ' * (1024 * 1024 + 1), 'framing_error'),
        (b'private-canary\n', 'parse_error'),
        (b'{"type":1}\n', 'validation_error'),
        (b'{"type":"keepalive"}\n', 'validation_error'),
        (b'{"type":"response.failed"}\n', 'provider_error'),
        (item(0, ''), 'validation_error'),
        (item(0, 'a') + item(1, 'a'), 'validation_error'),
        (item(0, 'x' * (512 * 1024)), 'output_limit'),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            provider_stop(Path(tmp), reason, payload)


def rejected_usage(root):
    # Invalid model action self-corrects in-budget: records Invalid with usage,
    # feeds error back to model history, never leaks canaries, and completes without --retry-uncertain.
    setup(root, dict(DONE, extra='private-canary'))
    script = root / 'responses'
    usage = dict(input_tokens=17, input_tokens_details=dict(cached_tokens=5), output_tokens=4)
    script.write_text(script.read_text().replace('output=[trace,msg]', f'output=[trace,msg], usage={usage!r}'))
    with server(root) as p:
        start(p)
        done = stopped(p, 'complete')
        assert done['attempts'] == 2 and done['answer'] == DONE['answer']
    data = (root / 'journal.jsonl').read_bytes()
    assert b'private-canary' not in data
    invalid_row = next(line for line in data.splitlines() if b'"Invalid"' in line)
    assert b'opaque-canary' not in invalid_row
    invalid_ev = json.loads(invalid_row)['event']['Code']['0']['Invalid']
    assert invalid_ev['usage'] == usage
    second_call = json.loads((root / 'calls').read_text().splitlines()[1])
    assert any('invalid_action' in item for item in second_call['history'])
    assert 'Invalid action:' in verify(root)


def interruption(root, mode):
    setup(root)
    (root / 'responses').write_text(f'''#!{sys.executable}
import pathlib, sys, time
sys.stdin.read()
pathlib.Path(__file__).with_name('waiting').touch()
time.sleep(3)
''')
    with server(root) as p:
        start(p)
        until((root / 'waiting').exists)
        if mode == 'cancel':
            assert call(p, 'cancel')['stop_reason'] == 'cancelled'
        elif mode == 'kill':
            p.kill()
        elif mode == 'signal':
            p.terminate()
    with server(root) as p:
        paused = stopped(p, 'unknown')
        assert paused['attempts'] == 1
        assert paused.get('stop_reason') == {'kill': None, 'cancel': 'cancelled'}.get(mode, 'interrupted')
        call(p, 'resume', error='retry')


def legacy_capacity(root):
    # Fill a legacy journal to its last admissible Turn using actual native rows.
    setup(root, dict(EDIT, on_success='Done'), DONE, dict(tool='run', argv=[sys.executable, '-c', 'import time; time.sleep(5)'], basis='Check'))
    with server(root) as p:
        start(p)
        call(p, 'approve', dict(token=stopped(p, 'approval')['token']))
        done = stopped(p, 'complete')
        call(p, 'prompt', dict(prompt='Next', cursor=done['cursor']))
        stopped(p, 'complete')
    journal = root / 'journal.jsonl'
    *prefix, request, proposal = map(json.loads, journal.read_bytes().splitlines())
    with journal.open('w') as out:
        for row in prefix:
            print(json.dumps(row), file=out)
        for i in range(len(prefix) + 1, 8192 - 4 * 20, 3):
            request['id'] = proposal['trace']['attempt'] = i
            proposal['id'] = i + 1
            turn = dict(prefix[-1], id=i + 2)
            for row in (request, proposal, turn):
                print(json.dumps(row), file=out)
    with server(root) as p:
        call(p, 'resume')
        pending = stopped(p, 'approval')
        call(p, 'approve', dict(token=pending['token']))
        p.kill()
    with server(root) as p:
        lost = stopped(p, 'unknown')
        assert lost['cursor'] == 8192 - 4 * 19 - 1 and 'stop_reason' not in lost
        call(p, 'resolve', dict(token=lost['token'], output='Inspected'))
        done = stopped(p, 'complete')
        call(p, 'prompt', dict(prompt='Another', cursor=done['cursor']), error='journal full')


@contextmanager
def command(root, action, ask):
    setup(root, action)
    with server(root) as p:
        if ask:
            start(p)
            grant = stopped(p, 'approval')
            assert grant['proposal'] == action
            call(p, 'approve', dict(token=grant['token']))
        else:
            call(p, 'start', dict(prompt='Check the command'))
        yield p


def spawn_failure(root, ask):
    # A command that never launched has zero workspace side effects and returns a normal Result.
    action = dict(tool='run', argv=['/not-an-installed-command'], basis='Check the command')
    with command(root, action, ask) as p:
        done = stopped(p, 'complete')
        assert done['attempts'] == 2 and done['answer'] == DONE['answer']
    history = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
    assert history[0] == action and 'command failed to launch' in history[1]['output']


def bounded_result(root, expression, marker):
    action = dict(tool='run', basis='Check output', argv=[sys.executable, '-c',
                  f"print({expression}, end=''); raise SystemExit(9)"])
    with command(root, action, False) as p:
        stopped(p, 'complete')
    output = json.loads((root / 'calls').read_bytes().splitlines()[-1])['history'][-1]['output']
    assert output.startswith('exit 9\n') and marker in output
    assert 'Bearer example' not in (root / 'journal.jsonl').read_text()


def noisy_command(root, ask):
    script = "print('x' * 100000, flush=True); open('finished','a').write('1'); raise SystemExit(7)"
    action = dict(tool='run', argv=[sys.executable, '-c', script], basis='Check noisy command')
    with command(root, action, ask) as p:
        assert stopped(p, 'complete')['attempts'] == 2
    assert (root / 'work/finished').read_text() == '1'
    history = json.loads((root / 'calls').read_bytes().splitlines()[-1])['history']
    output = history[-1]['output']
    assert history[0] == action and output.startswith('exit 7\n') and '[truncated]' in output
    assert 'x' * 100 in output and len(output) < 24576
    assert '[truncated]' in verify(root)


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    provider_stages()
    with tempfile.TemporaryDirectory() as tmp:
        rejected_usage(Path(tmp))
    for action, reason in [('fail', 'worker_exit')]:
        with tempfile.TemporaryDirectory() as tmp:
            failure(Path(tmp), action, reason)
    for mode in ('cancel', 'signal', 'eof', 'kill'):
        with tempfile.TemporaryDirectory() as tmp:
            interruption(Path(tmp), mode)
    for expression, marker in [('chr(10)*12287', '[truncated]'), ('chr(1)*4095', '[truncated]'),
                               ('chr(34)*12285', '[truncated]'), ("'Bear'+'er example'", 'withheld'),
                               ("'x'*2043 + chr(34) + 'gh'+'p_' + chr(34) + 'x'*20000", 'withheld')]:
        with tempfile.TemporaryDirectory() as tmp:
            bounded_result(Path(tmp), expression, marker)
    for case in (spawn_failure, noisy_command):
        for ask in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                case(Path(tmp), ask)
    with tempfile.TemporaryDirectory() as tmp:
        legacy_capacity(Path(tmp))
    print('PASS: durable stop categories, crash uncertainty, replay, cancellation and consent')
