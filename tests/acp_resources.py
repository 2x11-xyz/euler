"""Offline ACP resource boundary test. Run with the optional mcp dependency."""
import json
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile

from acp_agent import adapter
from coding import DONE, setup
from rpc import until


def serve():
    # An MCP server can return more than one content item, including other URIs.
    second = '--second' in sys.argv
    Path('second' if second else 'launched').touch()
    data = {'mixed': 'requested', 'private': 'not linked', 'large': 'x' * 1_048_577, 'pause': 'paused',
            'one': 'a' * 9000, 'two': 'b' * 9000, 'escaped': '\n' * 9000, 'ok': 'cedar'}
    for line in sys.stdin:
        req = json.loads(line)
        if 'id' not in req:
            continue
        if req['method'] == 'initialize':
            result = dict(protocolVersion=req['params']['protocolVersion'], capabilities={'resources': {}},
                          serverInfo=dict(name='catalog', version='1'))
        elif req['method'] == 'resources/list':
            result = dict(resources=[] if second else [dict(uri='memo://project/' + k, name=k) for k in data])
        else:
            assert req['method'] == 'resources/read'
            name = req['params']['uri'].split('/')[-1]
            if name == 'pause':
                Path('reading').touch()
                sys.stdin.read()
                return
            names = [name, 'private'] if name == 'mixed' else [name]
            result = dict(contents=[dict(uri='memo://project/' + k, text=data[k]) for k in names])
        print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)


def exercise(root):
    env = setup(root, DONE)
    server = dict(name='catalog', command=sys.executable, args=[str(Path(__file__).resolve()), '--serve'], env=[])
    with sp.Popen([sys.executable, adapter(root), '--allow-mcp'], env=env,
                  stdin=sp.PIPE, stdout=sp.PIPE, text=True) as p:
        def call(i, method, **params):
            print(json.dumps(dict(jsonrpc='2.0', id=i, method=method, params=params)), file=p.stdin, flush=True)
            while True:
                msg = json.loads(p.stdout.readline())
                if msg.get('id') == i:
                    return msg
                assert msg['method'] == 'session/update'

        call(1, 'initialize', protocolVersion=1)
        second = dict(server, name='second', args=[*server['args'], '--second'])
        chat = call(2, 'session/new', cwd=str(root / 'work'), mcpServers=[server, second])['result']
        sid = chat['sessionId']
        pause = dict(sessionId=sid, prompt=[dict(type='resource_link', name='pause', uri='memo://project/pause')])
        print(json.dumps(dict(jsonrpc='2.0', id='wait', method='session/prompt', params=pause)), file=p.stdin, flush=True)
        until(lambda: (root / 'work/reading').exists())
        print(json.dumps(dict(jsonrpc='2.0', method='session/cancel', params=dict(sessionId=sid))), file=p.stdin, flush=True)
        while True:
            msg = json.loads(p.stdout.readline())
            if msg.get('id') == 'wait':
                assert msg['result']['stopReason'] == 'cancelled'
                break
        assert not (root / 'calls').exists() and not (root / 'work/second').exists()
        for i, names in enumerate([['mixed'], ['large'], ['one', 'two'], ['escaped'], ['ok']], 3):
            blocks = [dict(type='resource_link', name=k, uri='memo://project/' + k) for k in names]
            reply = call(i, 'session/prompt', sessionId=chat['sessionId'], prompt=blocks)
            if names != ['ok']:
                assert reply['error']['code'] == -32602 and not (root / 'calls').exists(), reply
                assert not Path(chat['_meta']['euler/journal']).read_bytes()
            else:
                assert reply['result']['stopReason'] == 'end_turn'
                assert 'cedar' in json.loads((root / 'calls').read_text())['prompt']
        assert (root / 'work/second').exists()
        (root / 'work/launched').unlink()
        plain = call(10, 'session/prompt', sessionId=sid, prompt=[dict(type='text', text='No links')])
        assert plain['result']['stopReason'] == 'end_turn' and not (root / 'work/launched').exists()
        p.stdin.close()
        assert p.wait(timeout=5) == 0


if __name__ == '__main__':
    if '--serve' in sys.argv:
        serve()
    else:
        signal.alarm(30)
        with tempfile.TemporaryDirectory() as tmp:
            exercise(Path(tmp))
        print('PASS: mixed URI, oversized, cumulative and escaped resources refused before inference; session reusable')
