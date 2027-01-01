"""Linux; no quota. Exercise real CLI, RPC and tools, with only the model isolated."""
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import subprocess as sp
import sys
import tempfile
from contextlib import contextmanager

from rpc import BIN, FIXTURE, call, until

PROVIDER = '''import json, sys
from pathlib import Path
root = Path(__file__).parent
raw = sys.stdin.buffer.read()
ctx = json.loads(raw)
assert 'opaque-canary' not in str(ctx) and 'approval' not in ctx
with (root / 'calls').open('ab') as f:
    assert sys.argv[1:] == ['--live-code', {model!r}, {thinking!r}]
    f.write(raw.rstrip(b'\\n') + b'\\n')
index = 20 - ctx['turns_left'] if {per_session} else len((root / 'calls').read_text().splitlines()) - 1
action = json.loads((root / 'actions').read_text())[index]
if action == 'fail': sys.exit(1)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(action))])
trace = dict(id='r', type='reasoning', summary=[], encrypted_content='opaque-canary')
print(json.dumps(dict(type='response.completed', response=dict(id='r1', status='completed',
      model=sys.argv[2], output=[trace,msg]))))
'''
EDIT = dict(tool='edit', path='calc.py', before='a-b', after='a+b', basis='Addition subtracts')
DONE = dict(tool='finish', answer='Done.', basis='See result')


def setup(root, *actions, model='gpt-6.3-astra', thinking='high', per_session=False):
    (root / 'work').mkdir()
    (root / 'work/calc.py').write_text('def add(a,b): return a-b\n')
    (root / 'actions').write_text(json.dumps([*actions, DONE]))
    script = root / 'responses'
    script.write_text(f'#!{sys.executable}\n' + PROVIDER.format(model=model, thinking=thinking, per_session=per_session))
    script.chmod(0o700)
    return dict(PATH=str(root), HOME=str(root))


@contextmanager
def server(root, cwd=None, mode='--code', **env):
    with sp.Popen([FIXTURE, 'rpc', root / 'journal.jsonl', mode], cwd=cwd or root / 'work',
                  env=dict(PATH=str(root), HOME=str(root), **env), stdin=sp.PIPE, stdout=sp.PIPE) as p:
        try:
            yield p
        finally:
            p.stdin.close()
            p.wait(timeout=5)


def stopped(p, state):
    until(lambda: not call(p, 'status')['running'])
    result = call(p, 'status')
    assert result['state'] == state, result
    return result


def start(p):
    assert call(p, 'start', {'prompt': 'Fix addition', 'ask': True})['running']


def verify(root, *tokens):
    report = sp.check_output([BIN, 'verify', root / 'journal.jsonl'], env={'PATH': ''}, text=True)
    assert 'opaque-canary' not in report and all(token not in report for token in tokens)
    return report


def workflow(root):
    setup(root, dict(tool='search', query='add', basis='Find function'),
          dict(tool='read', path='calc.py', basis='Inspect function'), EDIT,
          dict(tool='run', argv=['python3', '-c', 'from calc import add; print(add(2,3))'], basis='Verify fix'))
    source = root / 'work/calc.py'
    with server(root) as p:
        start(p)
        edit = stopped(p, 'approval')
        assert 'a-b' in source.read_text() and edit['proposal'] == EDIT
        call(p, 'approve', {'token': 'wrong'}, error='token')
        assert call(p, 'status') == edit
    with server(root, root) as p:
        call(p, 'approve', {'token': edit['token']}, error='original working directory')
    with server(root) as p:
        assert call(p, 'status') == edit
        call(p, 'approve', {'token': edit['token']})
        cmd = stopped(p, 'approval')
        assert 'a+b' in source.read_text()
        call(p, 'approve', {'token': edit['token']}, error='token')
        call(p, 'approve', {'token': cmd['token']})
        done = stopped(p, 'complete')
        assert call(p, 'results') == DONE and done['attempts'] == 5
        assert 'opaque-canary' in str(call(p, 'event', {'id': done['cursor']}))
    history = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
    assert 'calc.py:1:' in history[1]['output'] and 'a-b' in history[3]['output']
    assert 'exit 0\n5' in history[-1]['output'], history[-1]
    journal = root / 'journal.jsonl'
    report = verify(root, edit['token'], cmd['token'])
    assert 'Prompt: "Fix addition"' in report and 'Retry' not in report
    assert 'search: "Find function"\n  Path: ""  Query: "add"' in report
    assert 'read: "Inspect function"\n  Path: "calc.py"' in report
    assert 'edit: "Addition subtracts"\n  Path: "calc.py"\n- "a-b"\n+ "a+b"' in report
    assert 'run: "Verify fix"\n  Argv: "python3" "-c" "from calc import add; print(add(2,3))"' in report
    assert report.count(' Started\n') == 2 and 'Observed: ' + json.dumps(history[-1]['output']) in report
    assert 'finish: "See result"\n  Answer: "Done."' in report
    rows = journal.read_text().splitlines()
    altered = next(i for i, line in enumerate(rows) if 'Addition subtracts' in line)
    rows[altered] = rows[altered].replace('a+b', 'a*b')
    journal.write_text('\n'.join(rows) + '\n')
    assert sp.run([BIN, 'verify', journal], capture_output=True).returncode != 0


def blocked(root, deny):
    setup(root, EDIT)
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        source = root / 'work/calc.py'
        source.write_text('unrelated\na-b\n')
        call(p, 'deny' if deny else 'approve', {'token': pending['token']})
        stopped(p, 'complete')
        assert source.read_text() == 'unrelated\na-b\n'
        result = json.loads((root / 'calls').read_text().splitlines()[-1])['history'][-1]
        assert result.get('denied') if deny else 'changed' in result['output']
    report = verify(root, pending['token'])
    assert (' Denied\n' in report) == deny
    assert (' Started\n' in report) != deny


def changed_target(root, replace):
    setup(root, EDIT)
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        source = root / 'work/calc.py'
        if replace:
            new = source.with_suffix('.new')
            new.write_bytes(source.read_bytes())
            new.replace(source)
        else:
            source.chmod(0o444)
        prior = source.stat()
        call(p, 'approve', {'token': pending['token']})
        stopped(p, 'complete')
        assert source.stat().st_ino == prior.st_ino and source.stat().st_mode == prior.st_mode
        assert 'a-b' in source.read_text()
        assert 'refused' in json.loads((root / 'calls').read_text().splitlines()[-1])['history'][-1]['output']


def detector_source(root):
    prefix = "Bearer "
    literal = json.dumps(prefix)
    before = 'guard = ' + literal
    after = 'scheme = ' + literal
    secret = prefix + 'fake-seeded-token'
    setup(root, dict(tool='search', basis='Locate guard', query='guard ='),
          dict(tool='read', basis='Inspect guard', path='calc.py'),
          dict(EDIT, before=before, after=after),
          dict(tool='read', basis='Inspect second guard', path='other.py'))
    source = root / 'work/calc.py'
    source.write_text(before)
    (source.parent / 'other.py').write_text(before + '\nguard = ' + json.dumps(secret))
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        call(p, 'approve', {'token': pending['token']})
        stopped(p, 'complete')
    assert source.read_text() == after
    history = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
    assert before in history[1]['output'] and 'other.py' not in history[1]['output']
    assert history[3]['output'] == before and 'refused' in history[-1]['output']
    assert secret not in (root / 'journal.jsonl').read_text() and secret not in (root / 'calls').read_text()


def edit_locks(root):
    sibling = dict(EDIT, path='sibling.py')
    create = dict(tool='edit', basis='Create sibling', path='new.py', after='a+b\n')
    setup(root, sibling, create, EDIT)
    work = root / 'work'
    locked = work / 'calc.py'
    original = locked.read_text()
    (work / 'sibling.py').write_text('a-b\n')
    with server(root) as p, locked.open() as target:
        directory = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            fcntl.flock(target, fcntl.LOCK_EX)
            start(p)
            for action in (sibling, create, EDIT):
                pending = stopped(p, 'approval')
                assert pending['proposal'] == action
                call(p, 'approve', {'token': pending['token']})
            stopped(p, 'complete')
            assert (work / 'sibling.py').read_text() == 'a+b\n'
            assert (work / 'new.py').read_text() == 'a+b\n'
            assert locked.read_text() == original
            history = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
            assert 'refused' in history[-1]['output']
        finally:
            os.close(directory)


def budget(root):
    setup(root, *[dict(tool='read', path='calc.py', basis='Recheck') for _ in range(19)], EDIT)
    with server(root) as p:
        start(p)
        result = stopped(p, 'failed')
        assert result['attempts'] == 20 and 'budget' in result['failure']
        call(p, 'resume', error='budget')
    assert 'a-b' in (root / 'work/calc.py').read_text() and len((root / 'calls').read_text().splitlines()) == 20


def metadata(root):
    setup(root, EDIT, dict(EDIT, path='absent.py'), dict(EDIT, before=''))
    source = root / 'work/calc.py'
    os.setxattr(source, 'user.note', b'preserve')
    with server(root) as p:
        start(p)
        pending = stopped(p, 'approval')
        call(p, 'approve', {'token': pending['token']})
        stopped(p, 'complete')
        assert os.getxattr(source, 'user.note') == b'preserve' and 'a-b' in source.read_text()
        assert not (source.parent / 'absent.py').exists()
        history = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
        assert 'extended attributes' in history[1]['output']


def uncertain(root, cancel, automatic=False):
    setup(root, dict(tool='run', argv=['python3', '-c',
          "import time;open('count','a').write('1');time.sleep(3)"], basis='Write once'))
    count = root / 'work/count'
    with server(root) as p:
        if automatic:
            call(p, 'start', dict(prompt='Write once'))
        else:
            start(p)
            proposal = stopped(p, 'approval')
            call(p, 'approve', {'token': proposal['token']})
        until(lambda: count.exists() and count.read_text() == '1')
        if cancel:
            assert call(p, 'cancel')['state'] == 'unknown'
        else:
            p.kill()
    events = [json.loads(row)['event']['Code']['0'] for row in (root / 'journal.jsonl').read_bytes().splitlines()]
    started = events[-2 if cancel else -1]['Started']
    if automatic:
        assert started['automatic'] is True
    else:
        assert started['token'] == proposal['token']
    with server(root) as p:
        s = stopped(p, 'unknown')
        assert s['proposal']['tool'] == 'run' and s['token'] != started['token']
        if cancel:
            assert s['stop_reason'] == 'cancelled'
        else:
            assert s.get('stop_reason', 'unknown') == 'unknown'
        call(p, 'resume', error='unknown tool')
        call(p, 'approve', {'token': started['token']}, error='pending')
        assert count.read_text() == '1' and call(p, 'status') == s
        note = 'File inspected.\n\u2066One write.\u2069'
        call(p, 'resolve', {'token': s['token'], 'output': note})
        stopped(p, 'complete')
        assert count.read_text() == '1'
    report = verify(root, started['token'], s['token'])
    assert 'Human resolution: ' + json.dumps(note) in report
    assert 'Observed:' not in report and '\u2066' not in report and '\u2069' not in report


def retry(root):
    setup(root, 'fail', model='gpt-6.2-sol', thinking='low')
    with server(root) as p:
        params = dict(prompt='Fix addition', model='gpt-6.2-sol', thinking='low')
        assert call(p, 'start', params)['running']
        s = stopped(p, 'unknown')
        profile = call(p, 'event', {'id': 1})['event']['Code']['0']['Begin']['profile']
        assert profile['model'] == 'openai/gpt-6.2-sol' and profile['thinking'] == 'low'
    with server(root) as p:
        call(p, 'resume', error='retry')
        for override in (dict(model='gpt-6.3-astra'), dict(thinking='high')):
            call(p, 'resume', dict(token=s['token'], **override), error='param')
        assert len((root / 'calls').read_text().splitlines()) == 1
        call(p, 'resume', {'token': s['token']})
        assert stopped(p, 'complete')['attempts'] == 2
    report = verify(root, s['token'])
    assert report.count('Retry uncertain model call') == 1


@contextmanager
def terminal(root, env, *args, binary=FIXTURE):
    master, slave = pty.openpty()
    try:
        with sp.Popen([binary, *args], cwd=root / 'work', env=env, stdin=slave, stdout=slave, stderr=slave) as p:
            try:
                yield p, master
            finally:
                if p.poll() is None:
                    p.kill()
    finally:
        os.close(master)
        os.close(slave)


def read_until(master, marker):
    data = b''
    while marker not in data:
        assert select.select([master], [], [], 3)[0], data
        data += os.read(master, 8192)
    return data


def conversation(root):
    first = dict(EDIT, on_success='Fixed "add".\nNo tests run.')
    unsafe = dict(DONE, answer='Never print \x1b[2J or \u202e literally.')
    env = setup(root, first, unsafe)
    env['EULER_ASK'] = '1'
    with terminal(root, env) as (p, fd):
        read_until(fd, b'> ')
        os.write(fd, b'Fix addition\nnot consent\n')
        preview = read_until(fd, b'Enter to deny:')
        assert b'a-b' in preview and b'a+b' in preview
        token = re.search(rb'Type (\w+) to approve', preview)[1]
        os.write(fd, token + b'\nnot a follow-up\n')
        answer = read_until(fd, b'> ')
        assert b'Fixed "add".\r\nNo tests run.\r\n' in answer
        os.write(fd, b'Explain the fix\nignored paste\n')
        answer = read_until(fd, b'> ')
        assert b'\x1b' not in answer and b'\\u001b' in answer and b'\\u202e' in answer
        os.write(fd, b'\x04')
        assert p.wait(timeout=3) == 0
    assert 'a+b' in (root / 'work/calc.py').read_text()
    calls = [json.loads(line) for line in (root / 'calls').read_bytes().splitlines()]
    assert [c['prompt'] for c in calls] == ['Fix addition', 'Explain the fix']
    assert calls[1]['history'][0] == {'prompt': 'Fix addition'}
    journal, = root.glob('.local/share/euler/runs/*.jsonl')
    report = sp.check_output([BIN, 'verify', journal], env=env)
    assert report.count(b'Follow-up:') == 1 and b'ignored paste' not in report
    replay = sp.check_output([FIXTURE, 'resume', journal], env=env, cwd=root / 'work')
    assert replay.decode() == unsafe['answer'] + '\n' and len((root / 'calls').read_bytes().splitlines()) == 2
    replay_json = sp.check_output([FIXTURE, 'resume', journal, '--json'], env=env, cwd=root / 'work')
    assert json.loads(replay_json) == unsafe['answer']


def no_task(root):
    env = setup(root)
    with terminal(root, dict(env, EULER_ASK='typo')) as (p, fd):
        assert b'Enter a task' not in read_until(fd, b'EULER_ASK')
        assert p.wait(timeout=3) == 1
    with terminal(root, env, binary=BIN) as (p, fd):
        assert b'euler login' in read_until(fd, b'--help')
        assert p.wait(timeout=3) == 0
    guide = sp.check_output([FIXTURE], env=env, cwd=root / 'work', stdin=sp.DEVNULL, timeout=3)
    assert b'verify examples/visits.jsonl' in guide
    for data, code in [(b'  \n', 0), (b'\x04', 0), (b'x' * 4100 + b'\n', 1)]:
        with terminal(root, env) as (p, fd):
            read_until(fd, b'> ')
            os.write(fd, data)
            assert p.wait(timeout=3) == code
    assert not (root / 'calls').exists() and not (root / '.local/share/euler/runs').exists()


def pause(root):
    env = setup(root, EDIT)
    env['EULER_ASK'] = '1'
    with terminal(root, env) as (p, fd):
        read_until(fd, b'> ')
        os.write(fd, b'Fix addition\n')
        read_until(fd, b'Enter to deny:')
        os.write(fd, b'\x04')
        assert b'resume' in read_until(fd, b'JOURNAL')
        assert p.wait(timeout=3) == 1
    journal, = root.glob('.local/share/euler/runs/*.jsonl')
    assert b'approval' in sp.check_output([BIN, 'status', journal], env=env)
    assert 'a-b' in (root / 'work/calc.py').read_text()


def automatic_cli(root):
    command = dict(tool='run', argv=['python3', '-c', 'from calc import add; print(add(2,3))'], basis='Verify fix')
    env = setup(root, EDIT, command)
    run = sp.run([FIXTURE, 'Fix addition'], cwd=root / 'work', env=env, stdin=sp.DEVNULL,
                 capture_output=True, check=True, timeout=5)
    assert run.stdout.decode() == DONE['answer'] + '\n'
    assert run.stderr.index(b'edit: "Addition subtracts"') < run.stderr.index(b'run: "Verify fix"')
    assert b'approve' not in run.stderr and b'approval' not in run.stderr
    assert 'a+b' in (root / 'work/calc.py').read_text()
    history = json.loads((root / 'calls').read_bytes().splitlines()[-1])['history']
    assert history[-2] == command and 'exit 0\n5' in history[-1]['output']


def failed_actions(root):
    command = dict(tool='run', argv=['python3', '-c', 'print(chr(27)); exit(9)'], basis='Verify')
    env = setup(root, dict(EDIT, before='missing'), command)
    run = sp.run([FIXTURE, 'Check'], cwd=root / 'work', env=env, stdin=sp.DEVNULL,
                 capture_output=True, check=True, timeout=5)
    assert b'Result: "Edit refused:' in run.stderr and b'Result: "exit 9"' in run.stderr
    assert b'\x1b' not in run.stderr and 'a-b' in (root / 'work/calc.py').read_text()


def cli(root, reverse=False):
    batch = dict(EDIT, more=[dict(before='def add', after='def plus')])
    env = setup(root, batch, model='gpt-6.2-sol', thinking='low')
    flags = (['--thinking', 'low', '--model', 'openai/gpt-6.2-sol'] if reverse else
             ['--model', 'gpt-6.2-sol', '--thinking', 'low'])
    run = sp.run([FIXTURE, *flags, 'Fix addition'], cwd=root / 'work', env=dict(env, EULER_ASK='1'),
                 capture_output=True, input=b'yes\n')
    assert run.returncode == 1 and b'approval' in run.stderr and b'a-b' in (root / 'work/calc.py').read_bytes(), run
    journal, = root.glob('.local/share/euler/runs/*.jsonl')
    assert journal.stat().st_mode & 0o777 == 0o600
    assert journal.parent.stat().st_mode & 0o777 == 0o700
    with terminal(root, env, 'resume', journal) as (p, fd):
        data = read_until(fd, b'Enter to deny:')
        assert b'def add' in data and b'def plus' in data
        os.write(fd, re.search(rb'Type (\w+) to approve', data)[1] + b'\n')
        assert p.wait(timeout=4) == 0
        data += read_until(fd, b'Done.\r\n')
        assert b'\r\nDone.\r\n' in data and 'def plus(a,b): return a+b' in (root / 'work/calc.py').read_text()


def invalid_selection(root):
    env = setup(root)
    invalid = [('model', 'other/gpt-6.2-sol'), ('model', 'gpt-BAD'), ('thinking', 'extreme')]
    flags = [('--model', 'gpt-6.2-sol', '--model', 'gpt-6.3-astra'),
             ('--thinking', 'low', '--thinking', 'high')]
    flags.extend(('--' + key, value) for key, value in invalid)
    for args in flags:
        run = sp.run([FIXTURE, *args, 'Fix addition'], cwd=root / 'work', env=env, capture_output=True)
        assert run.returncode != 0, args
    with server(root) as p:
        for key, value in invalid:
            call(p, 'start', {'prompt': 'Fix addition', key: value}, error=key)
    assert not (root / 'calls').exists()


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    for case in (workflow, retry, automatic_cli, failed_actions, cli, lambda r: cli(r, True), no_task, pause, conversation,
                 invalid_selection, metadata, edit_locks, detector_source, budget,
                 lambda r: blocked(r, False), lambda r: blocked(r, True),
                 lambda r: changed_target(r, True), lambda r: changed_target(r, False),
                 lambda r: uncertain(r, True), lambda r: uncertain(r, False),
                 lambda r: uncertain(r, False, automatic=True)):
        with tempfile.TemporaryDirectory() as temp:
            case(Path(temp))
    print('PASS: code CLI/RPC, scope, evidence, stale permissions, denial, cancel, SIGKILL, retry and manual resolution')
