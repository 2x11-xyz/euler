"""Exercise durable ACP history over stdio against the offline native host."""
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import tempfile

from acp_agent import adapter, check_commands, install_catalog
from coding import setup, DONE, EDIT
from delegation import manual


@contextmanager
def client(script, work, env):
    with sp.Popen([sys.executable, script], cwd=work, env=env,
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as proc:
        def send(**fields):
            print(json.dumps(dict(jsonrpc='2.0', **fields)), file=proc.stdin, flush=True)

        def request(method, *, reject=False, permission=None, **params):
            send(id=1, method=method, params=params)
            updates = []
            while True:
                line = proc.stdout.readline()
                assert line and 'opaque-canary' not in line and '"token"' not in line, line
                msg = json.loads(line)
                assert msg['jsonrpc'] == '2.0'
                if 'method' not in msg:
                    assert msg['id'] == 1, msg
                    if reject:
                        assert 'error' in msg and not updates, msg
                        return
                    assert 'result' in msg and permission is None, msg
                    if method in ('session/new', 'session/load'):
                        sid = params.get('sessionId') or msg['result']['sessionId']
                        check_commands(json.loads(proc.stdout.readline()), sid)
                    if method in ('session/load', 'session/prompt'):
                        return msg['result'], updates
                    assert not updates
                    return msg['result']
                assert msg['params']['sessionId'] == params['sessionId']
                if msg['method'] == 'session/update':
                    assert 'id' not in msg and not reject
                    updates.append(msg['params']['update'])
                else:
                    assert msg['method'] == 'session/request_permission' and permission
                    assert 'on_success' not in msg['params']['toolCall']['rawInput']
                    send(id=msg['id'], result=dict(outcome=dict(outcome='selected', optionId=permission)))
                    permission = None

        try:
            caps = request('initialize', protocolVersion=1)['agentCapabilities']
            assert caps['loadSession'] is True and caps['sessionCapabilities']['list'] == {}
            yield request
            tail, _ = proc.communicate(timeout=5)
            assert not tail and proc.returncode == 0, tail
        finally:
            if proc.poll() is None:
                proc.kill()


def message(role, text):
    return dict(sessionUpdate=role + '_message_chunk', content=dict(type='text', text=text))


def check_cards(root):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations'))
    try:
        from acp_turn import render_event
    finally:
        sys.path.pop(0)

    updates = []

    def update(**fields):
        updates.append(fields)

    def render(number, event, pending=None):
        return render_event(number, event, root, pending, update)

    argv = ['check', 'two words', 'x' * 300]
    run = dict(tool='run', argv=argv, basis='Verify\n  the change')
    pending = render(7, dict(Proposal=dict(action=run), trace='opaque-canary'))
    assert pending['title'] == 'Run unsandboxed as your user: ' + json.dumps(argv)
    assert pending['rawInput'] == run
    why, = pending['content']
    assert why['content']['text'] == 'Why #7: Verify the change'
    pending = render(8, dict(Started=dict(token='private-token')), pending)
    assert updates[-1]['status'] == 'in_progress'
    resolution = dict(Resolved=dict(token='private-token', output='exit 0\nreported by operator'))
    assert render(9, resolution, pending) is None
    terminal = updates[-1]
    assert terminal['toolCallId'] == '7' and terminal['status'] == 'failed'
    reason, report = terminal['content']
    assert reason == why
    text = report['content']['text']
    assert 'human reported' in text and text.endswith(resolution['Resolved']['output'])
    assert 'opaque-canary' not in json.dumps(updates) and 'private-token' not in json.dumps(updates)

    search = dict(tool='search', path='src', query='calc', basis='Find definitions')
    pending = render(11, dict(Proposal=dict(action=search)))
    assert pending['title'] == 'search "calc" in "src"'
    assert render(12, dict(Result=dict(output='Read refused: inaccessible')), pending) is None
    assert updates[-1]['status'] == 'failed'
    assert updates[-1]['content'][-1]['content']['text'] == 'Result: Read refused: inaccessible'
    pending = render(14, dict(Proposal=dict(action=EDIT, base='')))
    assert not any(block['type'] == 'diff' for block in pending['content'])
    assert render(15, dict(Result=dict(output='Edit refused: stale')), pending) is None
    assert updates[-1]['status'] == 'failed'


def autonomous(root):
    final = dict(EDIT, on_success='Fixed addition.')
    run = dict(tool='run', argv=['python3', '-c', 'from calc import add; print(add(2,3))'], basis='Check sum')
    env = setup(root, final, run)
    work = root / 'work'
    script = adapter(root)
    params = dict(cwd=str(work), mcpServers=[])

    def prompt(request, text, action, output):
        result, updates = request('session/prompt', sessionId=sid, prompt=[dict(type='text', text=text)])
        assert result == dict(stopReason='end_turn')
        cards = [u for u in updates if 'toolCallId' in u]
        assert [c['status'] for c in cards] == ['pending', 'in_progress', 'completed']
        proposal, _, terminal = cards
        number = proposal['toolCallId']
        assert all(c['toolCallId'] == number for c in cards)
        assert proposal['rawInput'] == action
        assert terminal['content'][:-1] == proposal['content']
        assert terminal['content'][0]['content']['text'] == f"Why #{number}: {action['basis']}"
        assert terminal['content'][-1]['content']['text'].startswith('Result: ' + output)
        return [u for u in updates if u['sessionUpdate'] != 'config_option_update']

    with client(script, work, env) as request:
        sid = request('session/new', **params)['sessionId']
        first = prompt(request, 'Fix addition', EDIT, 'edited calc.py')
        assert final['on_success'] not in json.dumps(first[:-1])
        assert first[-1] == message('agent', f"{final['on_success']}\n\nWhy #{first[0]['toolCallId']}: {EDIT['basis']}")
    # A review-only host can display history, but must not resume automatic work.
    with client(script, work, dict(env, EULER_ASK='1')) as request:
        _, replay = request('session/load', sessionId=sid, **params)
        assert replay == [message('user', 'Fix addition'), *first]
        request('session/prompt', sessionId=sid, prompt=[dict(type='text', text='Check it')], reject=True)
    with client(script, work, env) as request:
        _, history = request('session/load', sessionId=sid, **params)
        assert history == replay
        second = prompt(request, 'Check it', run, 'exit 0\n5')
        _, history = request('session/load', sessionId=sid, **params)
        assert history == [*replay, message('user', 'Check it'), *second]
    assert len((root / 'calls').read_text().splitlines()) == 3


def exercise(root):
    check_cards(root)
    read = dict(tool='read', path='calc.py', basis='Check file')
    final = dict(EDIT, more=[dict(before='def add', after='def plus')], on_success='Changed subtraction to addition.')
    env = setup(root, EDIT, DONE, EDIT, dict(DONE, answer='Fixed.'), *[read] * 15, DONE, final, DONE, final)
    env['EULER_ASK'] = '1'
    (root / '.local/share/euler/runs').mkdir(parents=True)
    (root / '.local/share/euler/runs').chmod(0o755)
    script = adapter(root)
    install_catalog(root)
    work = root / 'work'
    other = root / 'other'
    other.mkdir()
    calls = root / 'calls'
    source = work / 'calc.py'
    params = dict(cwd=str(work), mcpServers=[])

    def prompt(request, text, permission=None, reason='end_turn'):
        result, updates = request('session/prompt', sessionId=sid, permission=permission,
                                  prompt=[dict(type='text', text=text)])
        assert result == dict(stopReason=reason), result
        return [u for u in updates if u['sessionUpdate'] != 'config_option_update']

    with client(script, work, env) as request:
        assert request('session/list') == dict(sessions=[])
        new = request('session/new', **params)
        sid = new['sessionId']
        journal = Path(new['_meta']['euler/journal'])
        assert re.fullmatch(r'acp-[0-9a-f]{32}', sid) and journal.name == sid + '.jsonl'
        assert journal.stat().st_mode & 0o777 == 0o600
        manual(work)
        audit = work / 'audit.jsonl'
        (work / 'events').rename(audit)
        report, = prompt(request, '/decisions audit.jsonl')
        text = report['content']['text']
        assert 'Parent · delegate' in text and 'Worker 1' in text and 'rejection' in text
        assert 'Why: "96 IDs"' in text and 'Evidence: [2,7,5]' in text and 'Provider' not in text
        (work / 'link.jsonl').symlink_to(audit)
        (work / 'partial.jsonl').write_bytes(audit.read_bytes().splitlines(keepends=True)[0])
        for path in ('link.jsonl', '../audit.jsonl', 'partial.jsonl'):
            request('session/prompt', sessionId=sid, reject=True,
                    prompt=[dict(type='text', text='/decisions ' + path)])
        assert not calls.exists() and not journal.stat().st_size
        first = prompt(request, 'Fix addition', 'reject_once')
        second = prompt(request, 'Try again', 'allow_once')
        assert first[-1] == message('agent', f"Done.\n\nWhy #6: {DONE['basis']}")
        assert second[-1] == message('agent', f"Fixed.\n\nWhy #13: {DONE['basis']}")
        assert [u['status'] for u in first + second if 'toolCallId' in u] == [
            'pending', 'failed', 'pending', 'in_progress', 'completed']
        for updates, number, outcome in ((first, '3', 'Denied'), (second, '9', 'Result: ')):
            proposal, terminal = updates[0], updates[-2]
            assert proposal['toolCallId'] == terminal['toolCallId'] == number
            assert proposal['rawInput'] == EDIT
            why, diff = proposal['content']
            assert why['content']['text'] == f"Why #{number}: {EDIT['basis']}"
            assert diff == dict(type='diff', path=str(source), oldText=EDIT['before'], newText=EDIT['after'])
            assert terminal['content'][:-1] == [why, diff]
            assert terminal['content'][-1]['content']['text'].startswith(outcome)
        assert 'a+b' in source.read_text()
        with client(script, work, env) as peer:
            peer('session/load', sessionId=sid, reject=True, **params)
            assert peer('session/list')['sessions'] == []

    expected = [message('user', 'Fix addition'), *first, message('user', 'Try again'), *second]
    original = journal.read_bytes()
    assert b'opaque-canary' in original
    before = calls.read_bytes()
    source.write_text('def add(a,b): return a-b\n')
    runs = journal.parent
    foreign = runs / 'other.jsonl'
    foreign.write_bytes(original)
    foreign.chmod(0o600)
    incomplete = runs / ('acp-' + '1' * 32 + '.jsonl')
    incomplete.write_bytes(original.splitlines(keepends=True)[0])
    incomplete.chmod(0o600)
    link = runs / ('acp-' + '2' * 32 + '.jsonl')
    link.symlink_to(journal)
    with client(script, work, env) as request:
        request('session/list', cwd='.', reject=True)
        assert request('session/list', cwd=str(other))['sessions'] == []
        request('session/load', sessionId=sid, cwd=str(other), mcpServers=[], reject=True)
        for bad in (None, '../' + sid, sid + '.jsonl', sid.upper(), foreign.stem,
                    incomplete.stem, link.stem, 'acp-' + '3' * 32):
            request('session/load', sessionId=bad, reject=True, **params)
        journal.chmod(0o644)
        assert not request('session/list')['sessions']
        request('session/load', sessionId=sid, reject=True, **params)
        journal.chmod(0o600)
        hard = runs / 'alias.jsonl'
        hard.hardlink_to(journal)
        assert not request('session/list')['sessions']
        request('session/load', sessionId=sid, reject=True, **params)
        hard.unlink()
        moved = work.rename(root / 'moved')
        work.mkdir()
        assert not request('session/list', cwd=str(work))['sessions']
        request('session/load', sessionId=sid, reject=True, **params)
        work.rmdir()
        moved.rename(work)
        item, = request('session/list', cwd=None)['sessions']
        assert item == dict(sessionId=sid, cwd=str(work), title='Fix addition', updatedAt=item['updatedAt'])
        assert datetime.fromisoformat(item['updatedAt']).tzinfo is not None
        result, replay = request('session/load', sessionId=sid, **params)
        assert replay == expected, replay
        fresh = request('session/new', **params)
        assert fresh['configOptions'] == new['configOptions']
        assert request('session/close', sessionId=fresh['sessionId']) == {}
        assert not Path(fresh['_meta']['euler/journal']).exists()
        options = result['configOptions']
        assert {o['id']: o['currentValue'] for o in options} == dict(model='gpt-6.3-astra', thinking='high')
        assert all([v['value'] for v in o['options']] == [o['currentValue']] for o in options)
        _, same = request('session/load', sessionId=sid, **params)
        assert same == replay
        request('session/list', cursor='bogus', reject=True)
        request('session/set_config_option', sessionId=sid, configId='thinking', value='low', reject=True)
        assert calls.read_bytes() == before and journal.read_bytes() == original
        assert source.read_text() == 'def add(a,b): return a-b\n'
        third = prompt(request, 'Check once more')
        assert third[-1] == message('agent', f"Done.\n\nWhy #61: {DONE['basis']}")
        assert len(third) == 31
        for i in range(15):
            proposal, terminal = third[2*i:2*i+2]
            number = str(16 + 3*i)
            assert proposal['toolCallId'] == terminal['toolCallId'] == number
            assert proposal['rawInput'] == read and terminal['status'] == 'completed'
            why, = proposal['content']
            assert why['content']['text'] == f'Why #{number}: Check file'
            reason, result = terminal['content']
            assert reason == why and result['content']['text'].startswith('Result: ')
            assert 'a-b' in result['content']['text']
        assert journal.parent.stat().st_mode & 0o077 == 0
        assert request('session/close', sessionId=sid) == {}
    contexts = [json.loads(line) for line in calls.read_text().splitlines()]
    assert len(contexts) == 20 and contexts[4]['turns_left'] == 20
    with client(script, work, env) as request:
        _, replay = request('session/load', sessionId=sid, **params)
        assert replay == [*expected, message('user', 'Check once more'), *third]
        denied = prompt(request, 'Keep the file unchanged', 'reject_once')
        assert source.read_text() == 'def add(a,b): return a-b\n'
        assert denied[-1]['content']['text'].startswith('Done.')
        assert final['on_success'] not in json.dumps(denied)
        applied = prompt(request, 'Now fix it', 'allow_once')
        assert applied[-2]['status'] == 'completed'
        assert final['on_success'] not in json.dumps(applied[:-1])
        for card in (applied[0], applied[-2]):
            diffs = [b for b in card['content'] if b['type'] == 'diff']
            assert [(d['oldText'], d['newText']) for d in diffs] == [('a-b', 'a+b'), ('def add', 'def plus')]
        assert applied[-1] == message('agent', f"{final['on_success']}\n\nWhy #{applied[0]['toolCallId']}: {EDIT['basis']}")
        assert 'a+b' in source.read_text()
    with client(script, work, env) as request:
        item, = request('session/list')['sessions']
        assert item['sessionId'] == sid
        _, updates = request('session/load', sessionId=sid, **params)
        assert updates == [*replay, message('user', 'Keep the file unchanged'), *denied,
                           message('user', 'Now fix it'), *applied]
    assert len(calls.read_text().splitlines()) == 23


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    with tempfile.TemporaryDirectory() as tmp:
        autonomous(Path(tmp).resolve())
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp).resolve())
    print('PASS: ACP history restart, scope, privacy, replay, continuation and budget')
