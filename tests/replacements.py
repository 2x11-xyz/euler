"""Atomic exact edits across approvals, journal replay, stale versions and failure."""
import fcntl
import json
from pathlib import Path
import signal
import subprocess as sp
import tempfile

from coding import DONE, EDIT, server, setup, start, stopped, verify
from rpc import BIN, call


BATCH = dict(EDIT, more=[dict(before='def add', after='def plus')], on_success='Applied both edits.')


def applied(root):
    setup(root, BATCH)
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        assert pending['proposal'] == BATCH
    with server(root) as p:
        assert call(p, 'status') == pending
        call(p, 'approve', dict(token=pending['token']))
        done = stopped(p, 'complete')
        assert done['attempts'] == 1 and done['answer'] == BATCH['on_success']
    assert (root / 'work/calc.py').read_text() == 'def plus(a,b): return a+b\n'
    report = verify(root, pending['token'])
    assert '- "a-b"\n+ "a+b"\n- "def add"\n+ "def plus"' in report
    journal = root / 'journal.jsonl'
    journal.write_text(journal.read_text().replace('def plus', 'def other'))
    assert sp.run([BIN, 'verify', journal], capture_output=True).returncode != 0


def interrupted_proposal(root, stale):
    setup(root, BATCH, DONE)
    source = root / 'work/calc.py'
    original = source.read_text()
    # Hold the file lock so generating a native proposal doesn't replace its target.
    with source.open() as target, server(root) as p:
        fcntl.flock(target, fcntl.LOCK_EX)
        call(p, 'start', dict(prompt='Fix addition'))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    journal = root / 'journal.jsonl'
    rows = journal.read_bytes().splitlines(keepends=True)
    assert json.loads(rows[2])['event']['Code']['0']['Proposal']['action'] == BATCH
    journal.write_bytes(b''.join(rows[:3]))  # Lost power before Started.
    if stale:
        source.write_text('# changed\n' + original)
    expected = source.read_text()
    with server(root) as p:
        ready = stopped(p, 'ready')
        assert ready['proposal'] == BATCH and 'token' not in ready and source.read_text() == expected
        offline = sp.run([BIN, 'status', journal], capture_output=True, check=True)
        assert b'Not started' in offline.stdout and b'def plus' in offline.stderr
        call(p, 'resume')
        done = stopped(p, 'complete')
        if stale:
            assert done['answer'] == DONE['answer'] and source.read_text() == expected
        else:
            assert done['attempts'] == 1 and done['answer'] == BATCH['on_success']
            assert source.read_text() == 'def plus(a,b): return a+b\n'
        assert call(p, 'resume') == done
    assert verify(root).count('Started automatically') == 1


def refused(root, before, mode):
    action = dict(BATCH, more=[dict(before=before, after='different')])
    if mode == 'noop':
        action = dict(BATCH, after='a-b\n', more=[dict(before=before)])
    setup(root, action)
    source = root / 'work/calc.py'
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        if mode == 'stale':
            source.write_text('# changed\n' + source.read_text())
        expected = source.read_bytes()
        inode = source.stat().st_ino
        call(p, 'deny' if mode == 'deny' else 'approve', dict(token=pending['token']))
        assert stopped(p, 'complete')['attempts'] == 2 and call(p, 'results') == DONE
        assert source.read_bytes() == expected and source.stat().st_ino == inode
    assert BATCH['on_success'] not in verify(root)


def budget(root):
    parts = [dict(before=f'[{i}]', after=str(i)) for i in range(16)]
    exact = dict(BATCH, **parts[0], more=parts[1:])
    setup(root, exact)
    source = root / 'work/calc.py'
    source.write_text(' '.join(p['before'] for p in parts))
    with server(root) as p:
        call(p, 'start', dict(prompt='Change markers', work=dict(max_calls=2, checkpoint_every=1,
                                                                 edit_paths=['calc.py'])))
        assert stopped(p, 'complete')['attempts'] == 1
    assert source.read_text() == ' '.join(map(str, range(16)))
    assert verify(root).count('Started automatically') == 1


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(20)
    for case in (applied, budget, lambda r: interrupted_proposal(r, False), lambda r: interrupted_proposal(r, True)):
        with tempfile.TemporaryDirectory() as tmp:
            case(Path(tmp))
    for text, mode in [('a-b', 'approve'), ('return a', 'approve'), ('a', 'approve'), ('missing', 'approve'),
                       ('def add', 'deny'), ('def add', 'stale'), ('\n', 'noop')]:
        with tempfile.TemporaryDirectory() as tmp:
            refused(Path(tmp), text, mode)
    print('PASS: atomic same-file edits, grant limit, refusal, stale consent and replay binding')
