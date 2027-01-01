"""Exercise coding follow-ups against the native RPC host with an isolated provider."""
import hashlib
import json
import signal
import subprocess as sp
import tempfile
from pathlib import Path

from coding import DONE, EDIT, server, setup, start, stopped, verify
from rpc import BIN, FIXTURE, call


def autonomous(root):
    edit = dict(EDIT, on_success='Fixed addition.')
    run = dict(tool='run', argv=['python3', '-c', 'from calc import add; print(add(2,3))'], basis='Check result')
    setup(root, edit, run)
    with server(root) as p:
        call(p, 'start', dict(prompt='Fix addition'))
        done = stopped(p, 'complete')
        assert done['answer'] == edit['on_success'] and done['attempts'] == 1
        assert 'a+b' in (root / 'work/calc.py').read_text()
    with server(root) as p:
        assert call(p, 'resume') == done
        call(p, 'prompt', dict(prompt='Verify it', cursor=done['cursor']))
        assert stopped(p, 'complete')['attempts'] == 3 and call(p, 'results') == DONE
    journal = root / 'journal.jsonl'
    rows = journal.read_bytes().splitlines()
    events = [json.loads(row)['event']['Code']['0'] for row in rows]
    begin = events[0]['Begin']
    assert begin['autonomous'] is True and 'Edits and commands require approval.' not in begin['profile']['system']
    for i, action in ((2, edit), (7, run)):
        assert events[i]['Proposal']['action'] == action and events[i + 1]['Started']['automatic'] is True
        result = events[i + 2]['Result']
        if action == edit:
            assert result['answer'] == edit['on_success']
        else:
            assert 'exit 0\n5' in result['output']
    assert verify(root).count('Started automatically') == 2
    first = json.loads(rows[0])
    for marker in (False, None):
        first['event']['Code']['0']['Begin']['autonomous'] = marker
        journal.write_text(json.dumps(first) + '\n')
        assert sp.run([BIN, 'status', journal], capture_output=True).returncode != 0
    first = json.loads(rows[0])
    first['event']['Code']['0']['Begin']['work'] = dict(max_calls=20, checkpoint_every=1)
    journal.write_text(json.dumps(first) + '\n')
    assert sp.run([BIN, 'status', journal], capture_output=True).returncode != 0
    for kind in ('Started', 'Denied'):
        row = json.loads(rows[3])
        row['event']['Code']['0'] = {kind: dict(token=events[3]['Started']['token'])}
        journal.write_bytes(b'\n'.join([*rows[:3], json.dumps(row).encode(), b'']))
        assert sp.run([BIN, 'status', journal], capture_output=True).returncode != 0
    journal.write_bytes(b'\n'.join(rows[:4]) + b'\n')
    with server(root, EULER_ASK='1') as p:
        unknown = stopped(p, 'unknown')
        call(p, 'resolve', dict(token=unknown['token'], output='Inspected'), error='automatic')
        assert call(p, 'status') == unknown


def followup(root):
    read = dict(tool='read', path='calc.py', basis='Inspect addition')
    first = dict(DONE, answer='Addition subtracts.')
    denied = dict(DONE, answer='Edit denied.')
    setup(root, read, first, EDIT, denied, EDIT)
    source = root / 'work/calc.py'
    with server(root) as p:
        start(p)
        done = stopped(p, 'complete')
        assert call(p, 'results') == first and done['attempts'] == 2
    with server(root) as p:
        assert not call(p, 'resume')['running'] and call(p, 'status') == done
        params = dict(prompt='Apply the fix', cursor=done['cursor'])
        call(p, 'prompt', params)
        pending = stopped(p, 'approval')
        event = call(p, 'event', {'id': done['cursor'] + 1})['event']['Code']['0']
        assert event['Turn']['prompt'] == params['prompt']
        call(p, 'prompt', dict(prompt='Skip approval', cursor=pending['cursor']), error='finish')
        call(p, 'deny', {'token': pending['token']})
        done = stopped(p, 'complete')
        assert call(p, 'results') == denied and 'a-b' in source.read_text()
        call(p, 'prompt', params, error='cursor')
        assert call(p, 'status') == done
        call(p, 'prompt', dict(prompt='Try again', cursor=done['cursor']))
        fresh = stopped(p, 'approval')
        assert fresh['proposal'] == pending['proposal'] == EDIT and fresh['token'] != pending['token']
        call(p, 'approve', dict(token=pending['token']), error='token')
        assert call(p, 'status') == fresh and 'a-b' in source.read_text()
        call(p, 'approve', {'token': fresh['token']})
        assert stopped(p, 'complete')['attempts'] == 6 and call(p, 'results') == DONE
        assert 'a+b' in source.read_text()
    calls = list(map(json.loads, (root / 'calls').read_text().splitlines()))
    assert [c['prompt'] for c in calls] == ['Fix addition'] * 2 + ['Apply the fix'] * 2 + ['Try again'] * 2
    observation = calls[1]['history'][1]
    assert 'a-b' in observation['output'] and calls[1]['history'] == [read, observation]
    prior = [{'prompt': 'Fix addition'}, read, observation, first]
    assert calls[2]['history'] == prior and calls[3]['history'] == prior + [EDIT, {'denied': True}]
    prior += [{'prompt': 'Apply the fix'}, EDIT, {'denied': True}, denied]
    assert calls[4]['history'] == prior and calls[5]['history'][:-1] == prior + [EDIT]
    assert calls[5]['history'][-1]['output']
    verify(root, pending['token'], fresh['token'])


def budget(root):
    read = dict(tool='read', path='calc.py', basis='Check the source')
    setup(root, *[read] * 19, DONE)
    with server(root) as p:
        start(p)
        done = stopped(p, 'complete')
        assert done['attempts'] == done['turn_attempts'] == 20
    with server(root) as p:
        assert call(p, 'resume') == done
        call(p, 'prompt', dict(prompt='Next', cursor=done['cursor']))
        done = stopped(p, 'complete')
        assert done['attempts'] == 21 and done['turn_attempts'] == 1
    calls = [json.loads(row) for row in (root / 'calls').read_text().splitlines()]
    assert [call['turns_left'] for call in calls] == [*range(20, 0, -1), 20]


def pinned_resume(root):
    setup(root, DONE, DONE)
    script = root / 'responses'
    with script.open('a') as provider:
        provider.write('''
import os
with (root / 'contracts').open('a') as out:
    print(json.dumps([os.environ['EULER_CODE_SESSION'], os.environ['EULER_CODE_SYSTEM']]), file=out)
''')
    with server(root) as p:
        start(p)
        done = stopped(p, 'complete')
    journal = root / 'journal.jsonl'
    rows = journal.read_bytes().splitlines(keepends=True)
    first = json.loads(rows[0])
    begin = first['event']['Code']['0']['Begin']
    system = begin['profile']['system']
    # The alpha.1 Begin must still open without any new policy fields.
    assert set(begin) <= {'key', 'root', 'prompt', 'profile', 'work', 'version'} and begin.get('work') is None
    assert 'For read, optional start_line' in system
    begin['autonomous'] = True
    journal.write_text(json.dumps(first) + '\n')
    assert sp.run([BIN, 'status', journal], capture_output=True).returncode != 0
    del begin['autonomous']
    previous = system.split(' For read, optional start_line')[0].split(' Group independent replacements')[0]
    assert previous != system
    begin['profile']['system'] = previous
    journal.write_bytes(json.dumps(first).encode() + b'\n' + b''.join(rows[1:]))
    with server(root) as p:
        call(p, 'prompt', dict(prompt='Explain', cursor=done['cursor']))
        assert stopped(p, 'complete')['attempts'] == 2
    (session, current), (resumed, pinned) = map(json.loads, (root / 'contracts').read_text().splitlines())
    assert current == system and pinned == previous
    assert session == resumed and session and begin['key'] not in session


def legacy_limit(root):
    # Last call lost on an old shared-budget journal: reopening cannot fund a retry.
    setup(root, *[dict(tool='read', path='calc.py', basis='Inspect')] * 18, DONE, 'fail')
    with server(root) as p:
        start(p)
        done = stopped(p, 'complete')
        call(p, 'prompt', dict(prompt='Follow up', cursor=done['cursor']))
        stopped(p, 'unknown')
    journal = root / 'journal.jsonl'
    events = [json.loads(line) for line in journal.read_bytes().splitlines()]
    # Legacy journals ended at Call, before observed stop reasons existed.
    assert 'Stopped' in events.pop()['event']['Code']['0']
    del events[-2]['event']['Code']['0']['Turn']['renewed']
    journal.write_text(''.join(json.dumps(event) + '\n' for event in events))
    with server(root) as p:
        assert stopped(p, 'failed')['attempts'] == 20
        call(p, 'resume', {}, error='budget')
    assert len((root / 'calls').read_text().splitlines()) == 20


def recovery(root):
    env = setup(root, DONE, 'fail')
    journal = root / 'journal.jsonl'
    with server(root) as p:
        call(p, 'prompt', dict(prompt='Start', cursor=0), error='start')
        start(p)
        done = stopped(p, 'complete')
        params = dict(prompt='Explain that answer', cursor=done['cursor'])
        before = journal.read_bytes()
        call(p, 'prompt', {'prompt': 'No cursor'}, error='param')
        call(p, 'prompt', dict(params, model='gpt-6.2-sol'), error='param')
        for prompt in (' ', 'a' * 16385, "Bearer " + 'fake-seeded-token'):
            call(p, 'prompt', dict(params, prompt=prompt), error='credential' if prompt.startswith('Bearer') else 'prompt')
        assert journal.read_bytes() == before
    with server(root, root) as p:
        call(p, 'prompt', params, error='original working directory')
    with sp.Popen([BIN, 'rpc', journal], stdin=sp.PIPE, stdout=sp.PIPE) as p:
        call(p, 'prompt', params, error='--code')
        p.stdin.close()
    assert journal.read_bytes() == before
    with server(root) as p:
        call(p, 'prompt', params)
        lost = stopped(p, 'unknown')
        call(p, 'prompt', dict(params, cursor=lost['cursor']), error='finish')
        call(p, 'resume', error='retry')
        call(p, 'resume', {'token': lost['token']})
        assert stopped(p, 'complete')['attempts'] == 3
    verify(root, lost['token'])
    calls = list(map(json.loads, (root / 'calls').read_text().splitlines()))
    assert calls[1]['prompt'] == calls[2]['prompt'] == params['prompt']
    assert calls[1]['history'] == calls[2]['history'] == [{'prompt': 'Fix addition'}, DONE]

    # Simulate a stop after the synced Turn but before the next Call.
    turn = journal.read_bytes()[len(before):].splitlines(keepends=True)[0]
    journal.write_bytes(before + turn)
    (root / 'calls').unlink()
    (root / 'actions').write_text(json.dumps([DONE, DONE]))
    with server(root) as p:
        ready = call(p, 'status')
        assert ready['state'] == 'ready' and ready['attempts'] == 1
        call(p, 'prompt', dict(params, cursor=ready['cursor']), error='finish')
        call(p, 'resume')
        assert stopped(p, 'complete')['attempts'] == 2
    assert json.loads((root / 'calls').read_text().splitlines()[-1]) == calls[1]
    assert verify(root).count('Follow-up:') == 1

    # Replay must refuse a Turn after an unfinished model call.
    forged = dict(json.loads(turn), id=done['cursor'])
    journal.write_bytes(b''.join(before.splitlines(keepends=True)[:-1]) + json.dumps(forged).encode() + b'\n')
    bad = sp.run([BIN, 'verify', journal], env=env, capture_output=True)
    assert bad.returncode and b'finish' in bad.stderr, bad


def cli(root):
    env = setup(root, DONE, dict(DONE, answer='Second answer.'))
    with server(root) as p:
        start(p)
        stopped(p, 'complete')
    command = [FIXTURE, 'resume', root / 'journal.jsonl']
    for args in (['--typo'], [' '], ['--retry-uncertain', 'Follow up']):
        assert sp.run([*command, *args], env=env, cwd=root / 'work', capture_output=True).returncode == 2
    for args in (['What did you find?'], []):
        reply = sp.check_output([*command, *args], env=env, cwd=root / 'work', text=True)
        assert reply == 'Second answer.\n'
    reply_json = sp.check_output([*command, '--json'], env=env, cwd=root / 'work', text=True)
    assert json.loads(reply_json) == 'Second answer.'
    assert len((root / 'calls').read_text().splitlines()) == 2
    report = verify(root)
    assert report.index('Done.') < report.index('Follow-up: "What did you find?"') < report.index('Second answer.')


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    for case in (autonomous, followup, recovery, cli, budget, legacy_limit, pinned_resume):
        with tempfile.TemporaryDirectory() as temp:
            case(Path(temp))
    print('PASS: follow-ups, context order, fresh approval, replay, CLI, retry, stale cursors and current/legacy budgets')
