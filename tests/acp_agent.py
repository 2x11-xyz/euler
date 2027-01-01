"""Exercise ACP v1 over real stdio with the offline coding provider."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import tempfile

from unittest.mock import patch

from coding import DONE, EDIT, FIXTURE, setup
from rpc import until


def adapter(root):
    integrations = root / 'integrations'
    integrations.mkdir()
    for path in (Path(__file__).resolve().parents[1] / 'integrations').glob('*.py'):
        shutil.copy(path, integrations)
    (root / 'euler').symlink_to(FIXTURE)
    return integrations / 'acp_agent.py'


def install_catalog(root):
    # The offline test host has no network catalog. Keep RPC on the real host.
    binary = root / 'euler'
    binary.unlink()
    binary.write_text(f'''#!{sys.executable}
import os, sys
if sys.argv[1:] == ['models', 'openai']:
    print('openai/gpt-6.2-sol')
else:
    os.execv({str(FIXTURE)!r}, sys.argv)
''')
    binary.chmod(0o700)


def check_commands(msg, sid):
    assert msg['method'] == 'session/update' and msg['params']['sessionId'] == sid
    update = msg['params']['update']
    assert update['sessionUpdate'] == 'available_commands_update'
    assert any(c['name'] == 'decisions' and c['input']['hint'] for c in update['availableCommands'])


def exercise(root, cancel):
    selection = {} if cancel else dict(model='gpt-6.2-sol', thinking='low')
    # Cancellation must also be safe for create-only edits and snippet deletions.
    edit = {'session': dict(tool='edit', path='new.py', after='x = 1\n', basis='Create'),
            'permission': dict(tool='edit', path='calc.py', before='a-b', basis='Remove')}.get(cancel, EDIT)
    env = setup(root, edit, DONE, EDIT, **selection)
    env['EULER_ASK'] = '1'
    work = root / 'work'
    source = work / 'calc.py'
    original = source.read_text()
    script = adapter(root)
    if selection:
        env['EULER_MODEL'] = 'openai/gpt-6.3-astra'
        install_catalog(root)
    with sp.Popen([sys.executable, script], cwd=work, env=env,
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as p:
        def send(**fields):
            print(json.dumps(dict(jsonrpc='2.0', **fields)), file=p.stdin, flush=True)

        def receive():
            line = p.stdout.readline()
            assert line and 'opaque-canary' not in line and '"token"' not in line, line
            message = json.loads(line)
            assert message['jsonrpc'] == '2.0' and 'error' not in message, message
            return message

        def request(i, method, **params):
            send(id=i, method=method, params=params)
            reply = receive()
            assert reply['id'] == i, reply
            if method == 'session/new':
                check_commands(receive(), reply['result']['sessionId'])
            return reply['result']

        def reject_setting(key, value, code=-32602):
            send(id=90, method='session/set_config_option', params=dict(
                sessionId=sid, configId=key, value=value))
            reply = json.loads(p.stdout.readline())
            assert reply['id'] == 90 and reply['error']['code'] == code, reply

        def prompt(i, text, kind):
            send(id=i, method='session/prompt', params=dict(
                sessionId=sid, prompt=[dict(type='text', text=text)]))
            chunks = []
            permission = None
            tool = None
            states = []
            locked = False
            while True:
                msg = receive()
                if 'method' not in msg:
                    assert msg['id'] == i and permission is not None, msg
                    assert locked == (i == 3), 'lock once, on native start only'
                    reason = msg['result']['stopReason']
                    if cancel:
                        assert reason == 'cancelled', msg
                        send(**permission)  # Late acceptance must be inert.
                    else:
                        assert reason == 'end_turn' and 'Done.' in ''.join(chunks), msg
                        assert states == (['pending', 'failed'] if kind == 'reject_once' else
                                          ['pending', 'in_progress', 'completed']), states
                    return
                params = msg['params']
                assert params['sessionId'] == sid, msg
                if msg['method'] == 'session/update':
                    assert 'id' not in msg
                    update = params['update']
                    if update['sessionUpdate'] == 'config_option_update':
                        assert not locked
                        locked = True
                        assert {o['id'] for o in update['configOptions']} == {'model', 'thinking'}
                        for option in update['configOptions']:
                            assert [v['value'] for v in option['options']] == [option['currentValue']]
                    if update['sessionUpdate'] == 'tool_call':
                        assert update['rawInput'] == edit
                        tool = update['toolCallId']
                    if 'toolCallId' in update:
                        assert update['toolCallId'] == tool
                        states.append(update['status'])
                        if 'content' in update:
                            diff, = [b for b in update['content'] if b['type'] == 'diff']
                            assert diff == dict(type='diff', path=str(work / edit['path']),
                                                oldText=edit.get('before'), newText=edit.get('after', ''))
                    if update['sessionUpdate'] == 'agent_message_chunk':
                        chunks.append(update['content']['text'])
                    continue
                assert msg['method'] == 'session/request_permission' and permission is None, msg
                assert source.read_text() == original
                assert params['toolCall']['toolCallId'] == tool and params['toolCall']['rawInput'] == edit
                preview, = [b for b in params['toolCall']['content'] if b['type'] == 'diff']
                assert preview == diff
                assert {o['kind'] for o in params['options']} == {'allow_once', 'reject_once'}
                reject_setting('thinking', 'medium', 1001)
                option, = [o['optionId'] for o in params['options'] if o['kind'] == kind]
                permission = dict(id=msg['id'], result=dict(outcome=dict(
                    outcome='selected', optionId=option)))
                if not cancel and kind == 'reject_once':
                    send(id=50, method='session/prompt', params=dict(
                        sessionId=other, prompt=[dict(type='text', text='x' * 1_100_000)]))
                    invalid = json.loads(p.stdout.readline())
                    assert invalid['id'] is None and invalid['error']['code'] == -32600
                if cancel == 'permission':
                    send(id=msg['id'], result=dict(outcome=dict(outcome='cancelled')))
                elif cancel:
                    send(method='session/cancel', params=dict(sessionId=sid))
                else:
                    send(**permission)

        try:
            init = request(1, 'initialize', protocolVersion=1, clientCapabilities={})
            assert init['protocolVersion'] == 1
            sid = request(2, 'session/new', cwd=str(work), mcpServers=[])['sessionId']
            assert isinstance(sid, str) and sid
            other = request('other', 'session/new', cwd=str(work), mcpServers=[])['sessionId']
            assert other != sid
            if cancel:
                prompt(3, 'Fix addition', 'allow_once')
            else:
                reject_setting('model', 'gpt-unlisted')
                reject_setting('thinking', True)
                reject_setting('nonexistent', 'default')
                for key, value in selection.items():
                    result = request(key, 'session/set_config_option', sessionId=sid,
                                     configId=key, value=value)
                assert {o['id']: o['currentValue'] for o in result['configOptions']} == selection
                isolated = request(6, 'session/set_config_option', sessionId=other,
                                   configId='thinking', value='medium')
                assert {o['id']: o['currentValue'] for o in isolated['configOptions']} == dict(
                    model='default', thinking='medium')
                prompt(3, 'Fix addition', 'reject_once')
                reject_setting('thinking', 'medium')
                reject_setting('model', 'default')
                assert source.read_text() == original
                prompt(4, 'Try again', 'allow_once')
                assert source.read_text() == original.replace('a-b', 'a+b')
            assert request('close', 'session/close', sessionId=other) == {}
            assert request('closed', 'session/close', sessionId=sid) == {}
            tail, _ = p.communicate(timeout=5)
            assert not tail and p.returncode == 0, tail
        finally:
            if p.poll() is None:
                p.kill()
    if cancel:
        assert source.read_text() == original
        assert not (work / 'new.py').exists()
        assert len((root / 'calls').read_text().splitlines()) == 1


def cancel_after_write(root, running):
    command = dict(tool='run', basis='Write once', argv=[sys.executable, '-c',
                   "import time; open('count','a').write('1'); time.sleep(10)"])
    env = setup(root, command if running else dict(EDIT, on_success='Changed addition.'))
    env['EULER_ASK'] = '0'
    sys.path.insert(0, str(FIXTURE.parents[1] / 'integrations'))
    try:
        from acp_turn import run_turn
        import euler
    finally:
        sys.path.pop(0)
    updates = []

    count = root / 'work/count'
    with patch.dict(os.environ, env), patch.object(euler, 'EULER', FIXTURE), euler.Session(cwd=root / 'work') as session:
        def cancel_before_poll():
            # The native worker progresses independently of the editor loop.
            if running:
                until(lambda: count.exists() and count.read_text() == '1')
            else:
                until(lambda: session.call('status')['state'] == 'complete')
            asyncio.current_task().cancel()

        try:
            asyncio.run(run_turn(session, 'Fix addition', lambda **u: updates.append(u),
                                 None, {}, cancel_before_poll))
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError('cancellation was lost')
    cards = [u for u in updates if 'toolCallId' in u]
    assert [u['status'] for u in cards] == ['pending', 'in_progress', 'failed' if running else 'completed']
    result = cards[-1]['content'][-1]['content']['text']
    if running:
        assert 'Outcome unknown' in result and count.read_text() == '1'
    else:
        assert 'a+b' in (root / 'work/calc.py').read_text() and result == 'Result: edited calc.py'


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    for running in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            cancel_after_write(Path(tmp).resolve(), running)
    for cancel in (False, 'session', 'permission'):
        with tempfile.TemporaryDirectory() as tmp:
            exercise(Path(tmp).resolve(), cancel)
    print('PASS: ACP v1 selectors, edit previews, permissions, follow-up and cancellation')
