"""Offline regression for bounded coding context; use the real RPC and file reader."""
import json
from pathlib import Path
import signal
import tempfile

from coding import server, setup, start, stopped


LIMIT = 256 * 1024


def encoded_size(ctx):
    return len(json.dumps(ctx, separators=(',', ':')).encode())


def context(root):
    reads = [dict(tool='read', path='calc.py', basis=f'Check revision {i}') for i in range(19)]
    setup(root, *reads)
    source = 'x' * 14000
    (root / 'work/calc.py').write_text(source)
    with server(root) as p:
        start(p)
        assert stopped(p, 'complete')['attempts'] == 20

    calls = (root / 'calls').read_bytes().splitlines()
    assert len(calls) == 20
    history = []
    prefix = b''
    for i, raw in enumerate(calls):
        ctx = json.loads(raw)
        expected = dict(prompt='Fix addition', history=history, turns_left=20 - i)
        assert len(raw) < LIMIT, i
        tail = b'],"turns_left":%d}' % (20 - i)
        assert raw.endswith(tail), i
        if i < 19:
            assert ctx == expected, i
            assert raw.startswith(prefix), i
            prefix = raw[:-len(tail)]
            history.extend([reads[i], dict(output=source)])
        else:
            assert encoded_size(expected) >= LIMIT
            # Begin is event 1; the first Call, Proposal and Result end at 4.
            expected['history'] = [dict(omitted_through_event=4), *history[2:]]
            assert ctx == expected, i


if __name__ == '__main__':
    if not __debug__: raise RuntimeError('enable assertions')
    signal.alarm(30)
    with tempfile.TemporaryDirectory() as temp:
        context(Path(temp))
    print('PASS: bounded coding context, intact recent read pairs and explicit omission')
