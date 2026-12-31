"""Offline acceptance tests for single-turn headless work grants."""
import json
import signal
import subprocess as sp
import tempfile
from pathlib import Path
from coding import DONE, EDIT, server, setup, stopped, verify
from rpc import FIXTURE, call

READ = dict(tool='read', path='calc.py', basis='Check addition')


def start(p, limit, every):
    work = dict(max_calls=limit, checkpoint_every=every, edit_paths=['calc.py'])
    assert call(p, 'start', dict(prompt='Fix addition', work=work))['running']


def progress(p, state, count, limit):
    s = stopped(p, state)
    assert s['attempts'] == s['turn_attempts'] == count and s['max_calls'] == limit, s
    return s


def job(root):
    setup(root, *[READ] * 11, EDIT, *[READ] * 11, DONE, EDIT)
    source = root / 'work/calc.py'
    original = source.read_text()
    with server(root) as p:
        start(p, 24, 6)
        paused = progress(p, 'checkpoint', 6, 24)
    for count in (12, 18, 24):
        with server(root) as p:
            assert call(p, 'status') == paused
            call(p, 'resume', {}, error='checkpoint')
            call(p, 'resume', dict(token=paused['token']))
            paused = progress(p, 'complete' if count == 24 else 'checkpoint', count, 24)
            assert 'a+b' in source.read_text()
            if count == 12:
                events = [call(p, 'event', {'id': i})['event']['Code']['0']
                          for i in range(1, paused['cursor'] + 1)]
                started, = [e['Started'] for e in events if 'Started' in e]
                assert started['automatic'] is True
    assert 'Started automatically' in verify(root)
    calls = (root / 'calls').read_text().splitlines()
    assert [json.loads(row)['turns_left'] for row in calls] == list(range(24, 0, -1))
    source.write_text(original)  # Make the identical edit applicable again.
    with server(root) as p:
        assert call(p, 'results') == DONE
        call(p, 'prompt', dict(prompt='Fix it again', cursor=paused['cursor']))
        pending = stopped(p, 'approval')
        assert pending['proposal'] == EDIT and source.read_text() == original
        assert pending['turn_attempts'] == 1 and pending['max_calls'] == 20
        call(p, 'approve', {'token': pending['token']})
        assert stopped(p, 'complete')['attempts'] == 26 and 'a+b' in source.read_text()
    assert verify(root, pending['token']).count('Started automatically') == 1



def manual(root):
    other = dict(EDIT, path='calc.py.bak')
    run = dict(tool='run', argv=['python3', '-c', "open('ran','w').close()"], basis='Check')
    setup(root, other, run)
    target = root / 'work/calc.py.bak'
    target.write_text('a-b\n')
    with server(root) as p:
        start(p, 3, 1)
        for n, action in enumerate((other, run), 1):
            pending = stopped(p, 'approval')
            assert pending['proposal'] == action
            call(p, 'deny', {'token': pending['token']})
            paused = progress(p, 'checkpoint', n, 3)
            call(p, 'resume', dict(token=paused['token']))
        progress(p, 'complete', 3, 3)
    assert target.read_text() == 'a-b\n' and not (root / 'work/ran').exists()



def cli(root):
    env = setup(root, READ, READ)
    with server(root) as p:
        start(p, 3, 1)
        progress(p, 'checkpoint', 1, 3)
    command = [FIXTURE, 'resume', root / 'journal.jsonl']
    first = sp.run(command, env=env, cwd=root / 'work', capture_output=True, check=True)
    assert b'Checkpoint reached' in first.stderr and not first.stdout
    with server(root) as p:
        progress(p, 'checkpoint', 2, 3)
    assert b'Done.' in sp.check_output(command, env=env, cwd=root / 'work')
    assert len((root / 'calls').read_text().splitlines()) == 3


def exhaustion(root):
    setup(root, READ, READ, READ, EDIT)
    with server(root) as p:
        start(p, 4, 2)
        paused = progress(p, 'checkpoint', 2, 4)
        call(p, 'resume', dict(token=paused['token']))
        assert 'budget' in progress(p, 'failed', 4, 4)['failure']
    with server(root) as p:
        call(p, 'resume', {}, error='budget')
    assert 'a-b' in (root / 'work/calc.py').read_text() and len((root / 'calls').read_text().splitlines()) == 4



def invalid(root):
    setup(root)
    valid = dict(max_calls=1, checkpoint_every=1)
    bad = [{}, dict(max_calls=1), dict(checkpoint_every=1), dict(valid, max_calls=0),
           dict(valid, max_calls=101), dict(valid, checkpoint_every=0), dict(valid, checkpoint_every=2)]
    bad += [dict(valid, edit_paths=[path]) for path in ('', '../calc.py', '/calc.py', 'a/../calc.py')]
    with server(root, EULER_ASK='1') as p:
        call(p, 'start', dict(prompt='Fix addition', work=valid), error='work')
    with server(root) as p:
        for work in bad:
            call(p, 'start', dict(prompt='Fix addition', work=work), error='work')
        call(p, 'start', dict(prompt='Fix addition', work=valid, ask=True), error='work')
        assert not (root / 'calls').exists()
        call(p, 'start', dict(prompt='Finish', work=valid))
        progress(p, 'complete', 1, 1)



def interrupted(root):
    setup(root, EDIT)
    journal = root / 'journal.jsonl'
    source = root / 'work/calc.py'
    with server(root) as p:
        start(p, 3, 1)
        progress(p, 'checkpoint', 1, 3)
    entries = journal.read_bytes().splitlines(keepends=True)
    assert 'Started' in json.loads(entries[-2])['event']['Code']['0']
    # Power loss after the edit but before the result was persisted.
    journal.write_bytes(b''.join(entries[:-1]))
    source.write_text('a-b\n')  # A second application would be visible.
    with server(root, EULER_ASK='1') as p:
        call(p, 'resume', error='automatic')
        call(p, 'resolve', dict(token=stopped(p, 'unknown')['token'], output='Reverted'), error='automatic')
    with server(root) as p:
        unknown = stopped(p, 'unknown')
        call(p, 'resume', {}, error='unknown tool')
        call(p, 'resolve', dict(token=unknown['token'], output='The operator reverted it'))
        paused = progress(p, 'checkpoint', 1, 3)
        call(p, 'resume', dict(token=paused['token']))
        progress(p, 'complete', 2, 3)
    assert source.read_text() == 'a-b\n'
    assert 'The operator reverted it' in verify(root)


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    for case in (job, manual, cli, exhaustion, invalid, interrupted):
        with tempfile.TemporaryDirectory() as temp:
            case(Path(temp))
    print('PASS: work grants, checkpoints, scoped approval, follow-up and hard budget')
