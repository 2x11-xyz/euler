"""One real HTTP connection per request, synthetic Responses wire data only."""
from contextlib import contextmanager
from http.client import parse_headers
import json
from pathlib import Path
import select
import signal
import socket
import subprocess as sp
import tempfile

from durability import BIN, FIXTURE

MODEL = 'gpt-6.2-astra'
USAGE = dict(input_tokens=17, output_tokens=8, input_tokens_details=dict(cached_tokens=4))
MESSAGE = dict(type='message', id='m', role='assistant', status='in_progress', content=[])


def frame(kind, **fields):
    data = json.dumps(dict(type='response.' + kind, **fields), ensure_ascii=False)
    return f'data: {data}\n\n'.encode()


def delta(text, item_id='m'):
    return frame('output_text.delta', item_id=item_id, output_index=0, content_index=0, delta=text)


def end(text, usage=USAGE):
    item = dict(MESSAGE, status='completed', content=[dict(type='output_text', text=text)])
    reply = dict(status='completed', id='r', model=MODEL, output=[item], usage=usage)
    return frame('output_item.done', output_index=0, item=item) + frame('completed', response=reply)


START = frame('output_item.added', output_index=0, item=MESSAGE)


@contextmanager
def request(root, prompt, status=200, *, thinking=None):
    with socket.create_server(('127.0.0.1', 0)) as listener:
        listener.settimeout(4)
        port = str(listener.getsockname()[1])
        env = dict(OPENAI_API_KEY='fixture-token', HOME=str(root))
        with sp.Popen([FIXTURE, '--stream', port], cwd=root, env=env, stdin=sp.PIPE,
                      stdout=sp.PIPE, stderr=sp.PIPE) as p:
            try:
                spec = dict(input=prompt, model='openai/' + MODEL, instructions='Answer briefly.', max_output_tokens=128)
                if thinking is not None:
                    spec['thinking'] = thinking
                p.stdin.write(json.dumps(spec).encode())
                p.stdin.close()
                conn, _ = listener.accept()
                with conn, conn.makefile('rb') as wire:
                    conn.settimeout(4)
                    assert wire.readline().split()[:2] == [b'POST', b'/v1/responses']
                    headers = parse_headers(wire)
                    assert headers['Authorization'] == 'Bearer fixture-token' and 'session-id' not in headers
                    assert json.loads(wire.read(int(headers['Content-Length']))) == dict(
                        model=MODEL, input=prompt, instructions='Answer briefly.', reasoning=dict(effort=thinking or 'low'),
                        stream=True, store=False, max_output_tokens=128)
                    conn.sendall(f'HTTP/1.1 {status} Response\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n'.encode())
                    yield p, conn
                    p.wait(timeout=4)
                    assert not select.select([listener], [], [], 0)[0], 'unexpected second request'
                    err = p.stderr.read()
                    assert not any(s in err for s in (prompt.encode(), b'fixture-token', b'private-canary'))
            finally:
                if p.poll() is None:
                    p.kill()


def exercise(root):
    malformed = sp.run([BIN, '--stream'], input=b'{', env={'EULER_MODEL': 'ollama/local'},
                       cwd=root, capture_output=True, timeout=3)
    assert malformed.returncode and b'JSON text request' in malformed.stderr and b'API_KEY' not in malformed.stderr
    for key in ('', 'op://vault/key', 'invalid key'):
        result = sp.run([BIN, '--stream'], input=b'{"input":"hi","model":"openai/gpt-5"}',
                        env={'OPENAI_API_KEY': key, 'HOME': str(root)},
                        cwd=root, capture_output=True, timeout=3)
        assert result.returncode and not result.stdout and b'OPENAI_API_KEY' in result.stderr
    for raw in (b'{', b'{"input":"x"}{}', b'{"input":" "}', b'{"input":"x","tools":[]}',
                b'{"input":"x","max_output_tokens":16385}', b'{"input":"x","thinking":"auto"}',
                b'{"input":"x","model":"invalid"}', b'x' * (1024 * 1024 + 1)):
        result = sp.run([FIXTURE, '--stream', '0'], input=raw, env={'OPENAI_API_KEY': 'fixture-token'},
                        cwd=root, capture_output=True, timeout=3)
        assert result.returncode and not result.stdout and b'connection' not in result.stderr, result

    for payload in (b'', START + delta('partial')):
        with request(root, 'first author') as (p, conn):
            if payload:
                conn.sendall(payload)
                assert json.loads(p.stdout.readline()) == {'delta': 'partial'}
            p.terminate()
            assert p.wait(timeout=3) == -signal.SIGTERM and not p.stdout.read()
            try:
                assert not conn.recv(1)
            except ConnectionResetError:
                pass

    with request(root, 'second author\n"quoted"', thinking='none') as (p, conn):
        wire = START + delta('café\n')
        cut = wire.index('é'.encode()) + 1
        conn.sendall(wire[:cut])
        conn.sendall(wire[cut:])
        # The first line must arrive before the server sends the answer or closes.
        assert json.loads(p.stdout.readline()) == {'delta': 'café\n'}
        conn.sendall(delta('two') + end('café\ntwo') + b'data: [DONE]\n\n')
        conn.shutdown(socket.SHUT_WR)
        assert list(map(json.loads, p.stdout)) == [{'delta': 'two'}, {'usage': USAGE}]
        assert p.wait(timeout=3) == 0

    # Responses may end at completed, with no [DONE]. Only the final answer is public.
    with request(root, 'third author') as (p, conn):
        reasoning = dict(type='reasoning', id='r1', summary=[])
        note = dict(MESSAGE, id='comment', phase='commentary')
        final = dict(MESSAGE, phase='final_answer')
        items = [reasoning]
        frames = [frame('reasoning_text.delta', sequence_number=0, delta='private-canary'),
                  frame('output_item.done', sequence_number=1, output_index=0, item=reasoning)]
        for i, (item, text) in enumerate(((note, 'private-canary'), (final, 'Answer')), 1):
            frames.append(frame('output_item.added', sequence_number=len(frames), output_index=i, item=item))
            frames.append(frame('output_text.delta', sequence_number=len(frames), output_index=i,
                                item_id=item['id'], content_index=0, delta=text))
            items.append(dict(item, status='completed', content=[dict(type='output_text', text=text)]))
            frames.append(frame('output_item.done', sequence_number=len(frames), output_index=i, item=items[-1]))
        reply = dict(status='completed', id='r', model=MODEL, output=items, usage=USAGE)
        frames.append(frame('completed', sequence_number=len(frames), response=reply))
        conn.sendall(b''.join(frames))
        conn.shutdown(socket.SHUT_WR)
        assert list(map(json.loads, p.stdout)) == [{'delta': 'Answer'}, {'usage': USAGE}]
        assert p.wait(timeout=3) == 0

    for payload in (b'', b'data: {bad}\n\n', START + delta('private-canary', 'other'),
                    frame('refusal.delta', delta='private-canary'), frame('incomplete'),
                    START + delta('x'), START + delta('x') + end('y'), START + delta('x') + end('x', None),
                    START + delta('x') + end('x', dict(USAGE, input_tokens=1)),
                    START + delta('x') + end('x') + frame('metadata')):
        with request(root, 'sensitive input') as (p, conn):
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            assert list(map(json.loads, p.stdout)) in ([], [{'delta': 'x'}])
            assert p.wait(timeout=3) != 0
    for status in (302, 401, 429, 500):
        with request(root, 'no retry', status) as (p, conn):
            assert p.wait(timeout=3) != 0 and not p.stdout.read()
    # Trailing exact keepalive after response.completed succeeds; payload-bearing keepalive fails.
    with request(root, 'trailing keepalive') as (p, conn):
        conn.sendall(START + delta('ok') + end('ok') + b'data: {"type":"keepalive"}\n\n')
        conn.shutdown(socket.SHUT_WR)
        assert list(map(json.loads, p.stdout)) == [{'delta': 'ok'}, {'usage': USAGE}]
        assert p.wait(timeout=3) == 0
    with request(root, 'bad trailing keepalive') as (p, conn):
        conn.sendall(START + delta('ok') + end('ok') + b'data: {"type":"keepalive","item_id":"m","output_index":0}\n\n')
        conn.shutdown(socket.SHUT_WR)
        assert p.wait(timeout=3) != 0
    assert not list(root.iterdir()), 'stateless runs must not create journals or workspace files'


if __name__ == '__main__':
    signal.alarm(20)
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp))
    print('PASS: one-request text streaming, cancellation, isolation, accounting and fail-closed errors')
