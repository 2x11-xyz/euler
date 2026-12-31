import os
import signal
import stat
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Event

from coding import EDIT, setup
from durability import FIXTURE
from rpc import until

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integrations import euler

euler.EULER = FIXTURE

RESPONSES = r'''
import fcntl, json, os, signal, sys, time
from pathlib import Path

ctx = json.load(sys.stdin)
home = Path.home()
if ctx['prompt'] == 'fail':
    with (home / 'failures').open('a') as f:
        f.write('1')
    sys.exit(1)
if ctx['prompt'] == 'wait':
    (home / 'started').write_text(str(os.getpid()))
    signal.pause()
ready = home / 'ready'

def count(delta):
    with (home / 'counts').open('a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        active, peak = map(int, (f.read() or '0 0').split())
        active += delta
        f.seek(0)
        f.truncate()
        f.write(f'{active} {max(active, peak)}')
        if active == 3:
            ready.touch()

count(1)
try:
    deadline = time.monotonic() + 10
    while not ready.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError('expected three concurrent processes')
        time.sleep(0.01)
    text = json.dumps(dict(tool='finish', answer=ctx['prompt'], basis='matched'))
    message = dict(id='m', type='message', role='assistant', status='completed',
                   content=[dict(type='output_text', text=text)])
    response = dict(id='r', status='completed', model=sys.argv[2], output=[message])
    print(json.dumps(dict(type='response.completed', response=response)))
finally:
    count(-1)
'''

if not __debug__:
    raise RuntimeError('enable assertions')
signal.alarm(30)
os.environ.pop('EULER_ASK', None)

with TemporaryDirectory() as tmp:
    home = Path(tmp)
    work = home / 'work'
    work.mkdir()
    os.environ.update(HOME=tmp, PATH=tmp)
    responses = home / 'responses'
    responses.write_text(f'#!{sys.executable}\n' + RESPONSES)
    responses.chmod(0o700)
    tasks = [str(i) for i in range(5)]
    results = euler.run(tasks=tasks, concurrency=3, cwd=work)
    assert [r['answer'] for r in results] == tasks
    journals = {r['journal'] for r in results}
    assert len(journals) == len(tasks)
    assert all(isinstance(p, Path) and stat.S_IMODE(p.stat().st_mode) == 0o600 for p in journals)
    assert (home / 'counts').read_text() == '0 3'

    runs = home / '.local/share/euler/runs'
    before = set(runs.iterdir())
    assert euler.run([], cwd=work) == []
    invalid = [('prompt', 1), (None, 1), (['ok', '  '], 1), (['ok', 2], 1)]
    invalid.extend((['ok'], n) for n in (True, 0, 5, 1.0))
    for prompts, limit in invalid:
        try:
            euler.run(prompts, concurrency=limit, cwd=work)
        except ValueError:
            pass
        else:
            raise AssertionError((prompts, limit))
    assert set(runs.iterdir()) == before
    for options in [dict(cwd=home), dict(cwd=responses), dict(cwd=home / 'missing'),
                    dict(cwd=work, approve=True)]:
        try:
            euler.run(['ok'], **options)
        except (OSError, ValueError, TypeError):
            pass
        else:
            raise AssertionError(options)
    euler.EULER = home / 'no-binary'
    failed, = euler.run(['ok'], cwd=work)
    assert failed['state'] == 'failed' and failed['journal'] is None
    assert set(runs.iterdir()) == before
    euler.EULER = FIXTURE

    failed, good = euler.run(('fail', 'ok'), concurrency=2, cwd=work)
    assert failed['state'] == 'unknown' and 'token' not in failed
    assert failed['journal'].is_file() and (home / 'failures').read_text() == '1'
    assert good['state'] == 'complete' and good['answer'] == 'ok'

    cancel = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(euler.run, ['wait', 'queued'], cwd=work, cancel=cancel)
        until(lambda: (home / 'started').exists())
        cancel.set()
        active, queued = future.result(timeout=8)
    assert active['state'] == 'unknown' and 'token' not in active
    assert active['journal'].is_file()
    assert queued == dict(state='cancelled', journal=None)
    assert not (Path('/proc') / (home / 'started').read_text()).exists()
    with euler.Session(active['journal'], cwd=work) as s:
        assert s.call('status')['state'] == active['state']

with TemporaryDirectory() as tmp:
    home = Path(tmp)
    os.environ.update(setup(home, EDIT, per_session=True))
    work = home / 'work'
    source = work / 'calc.py'
    original = source.read_text()
    automatic, = euler.run(['Fix addition'], cwd=work)
    assert automatic['state'] == 'complete' and 'token' not in automatic
    assert source.read_text() == original.replace('a-b', 'a+b')
    source.write_text(original)

    os.environ['EULER_ASK'] = '1'
    paused, = euler.run(['Fix addition'], cwd=work)
    del os.environ['EULER_ASK']
    assert paused['state'] == 'approval' and paused['proposal'] == EDIT
    assert 'token' not in paused and 'a-b' in source.read_text()
    with euler.Session(paused['journal'], cwd=work) as s:
        pending = s.call('status')
        assert pending['state'] == 'approval' and pending['proposal'] == EDIT
        s.call('deny', token=pending['token'])
        until(lambda: not s.call('status')['running'])
        assert s.call('status')['state'] == 'complete'
    assert 'a-b' in source.read_text()

    decisions = [None, False, True]
    seen = []

    def approve(index, proposal):
        assert proposal == EDIT
        seen.append(index)
        if index == 2:
            assert 'a-b' in source.read_text()
        return decisions[index]

    paused, denied, allowed = euler.run(['Fix addition'] * 3, cwd=work, approve=approve)
    assert seen == [0, 1, 2]
    assert paused['state'] == 'approval' and 'token' not in paused
    assert denied['state'] == allowed['state'] == 'complete'
    assert 'a+b' in source.read_text()

    def interrupt(index, proposal):
        raise KeyboardInterrupt

    source.write_text('a-b')
    previous = set((home / '.local/share/euler/runs').iterdir())
    try:
        euler.run(['Fix addition'], cwd=work, approve=interrupt)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError('interrupt swallowed')
    interrupted, = set((home / '.local/share/euler/runs').iterdir()) - previous
    with euler.Session(interrupted, cwd=work) as s:
        assert s.call('status')['state'] == 'approval' and source.read_text() == 'a-b'

# Damage replies only, after forwarding each request to the real host.
with TemporaryDirectory() as tmp:
    home = Path(tmp)
    os.environ.update(setup(home, EDIT, per_session=True))
    work = home / 'work'
    relay = home / 'relay'
    relay.write_text(f'#!{sys.executable}\nhost = {str(FIXTURE)!r}\n' + r'''
import json, subprocess, sys

with subprocess.Popen([host, *sys.argv[1:]], stdin=subprocess.PIPE,
                      stdout=subprocess.PIPE, text=True) as native:
    for line in sys.stdin:
        request = json.loads(line)
        native.stdin.write(line)
        native.stdin.flush()
        reply = native.stdout.readline()
        if request['method'] == 'start':
            prompt = request['params']['prompt']
            if prompt == 'bad envelope':
                reply = '[]'
            if prompt == 'bad status':
                reply = '{"jsonrpc":"2.0","id":1,"result":{"state":"approval","running":false}}'
        if request['method'] == 'approve':
            # Lose the acknowledgement after the edit has landed.
            while json.loads(reply)['result']['running']:
                native.stdin.write('{"jsonrpc":"2.0","id":99,"method":"status"}\n')
                native.stdin.flush()
                reply = native.stdout.readline()
            break
        print(reply.strip(), flush=True)
''')
    relay.chmod(0o700)
    euler.EULER = relay

    def allow_last(i, proposal):
        assert proposal == EDIT
        return True if i == 3 else None

    good, bad, malformed, lost = euler.run(
        ['good', 'bad envelope', 'bad status', 'edit'], cwd=work,
        approve=allow_last)
    assert all(r['state'] == 'unknown' and r['failure'] and r['journal'].is_file()
               for r in (lost, bad, malformed))
    assert good['state'] == 'approval'
    assert 'a+b' in (work / 'calc.py').read_text()
    euler.EULER = FIXTURE
    with euler.Session(lost['journal'], cwd=work) as s:
        assert s.call('status')['state'] == 'complete'

print('PASS: bounded fan-out, ordered journals, validation, approval, failure, cancellation and reconnect')
