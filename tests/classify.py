"""Offline CLI and JSON-RPC acceptance. No external network or credentials."""
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile
from unittest.mock import patch

from rpc import BIN, FIXTURE, call, children, server, until

SPEC = json.loads((BIN.parent / 'examples/triage.json').read_text())
KEYS = {'OPENAI_API_KEY': 'openai-canary', 'OPENCODE_API_KEY': 'console-canary', 'TYPESAFE_API_KEY': 'typesafe-canary'}
# Capture only synthetic wire inputs; replay a provider reply on stdout.
TRANSPORT = '''import json, os, sys, time
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
request = json.load(sys.stdin)
expected = {'gpt-6-luna': 'fixture:OPENAI_API_KEY', 'jev-1.16.0': 'fixture:TYPESAFE_API_KEY'}.get(request['model'], 'fixture:OPENCODE_API_KEY')
assert os.environ['EULER_TOKEN'] == expected
assert not {'OPENAI_API_KEY', 'OPENCODE_API_KEY', 'TYPESAFE_API_KEY', 'HTTPS_PROXY'} & os.environ.keys()
assert 'canary' not in repr((args, request, dict(os.environ)))
assert len(args) == 3 and args[0] == '--live-classifier'
url = args[2]
with (root/'sent').open('a') as out:
    print(json.dumps([url, request]), file=out)
while (root/'block').exists(): time.sleep(.02)
sys.stdout.buffer.write((root/'reply').read_bytes())
'''


def fixture(root, reply):
    provider = root / 'responses'
    provider.write_text(f'#!{sys.executable}\n' + TRANSPORT)
    provider.chmod(0o700)
    (root / 'reply').write_bytes(reply)


def invoke(root, spec, keys=KEYS):
    (root / 'spec').write_text(json.dumps(spec))
    return sp.run([FIXTURE, 'classify', 'spec'], cwd=root, env=dict(keys, PATH=str(root)), capture_output=True, timeout=4)


def envelope(answers):
    return json.dumps(dict(answers=answers)).encode() + b'200'


PROBS = {'accept': 0.01, 'investigate': 0.94, 'discard': 0.05}
CHOICE = dict(type='choice', choice='investigate', probabilities=PROBS, confidence=0.83)
SCORE = dict(type='score', score=1.8, confidence=0.75)
OPENAI = [dict(name='risk', **SCORE), dict(name='supported', type='predicate', probability=0.02),
          dict(CHOICE, name='route', probabilities=[dict(value=k, probability=v) for k, v in PROBS.items()])]
SYSTEM_ONE = dict(route=CHOICE, supported=dict(type='noul', noul=0.02), risk=SCORE)


def check_results(results, model):
    assert results['model'] == model
    got = {answer.pop('name'): answer for answer in results['answers']}
    assert got == dict(supported=dict(type='bool', probability=0.02), route=CHOICE, risk=SCORE), got


def direct(root):
    fixture(root, json.dumps(dict(model='gpt-6-luna', answers=OPENAI)).encode() + b'200')
    proc = invoke(root, SPEC)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)
    assert 'input_tokens' not in results
    check_results(results, SPEC['model'])
    url, body = json.loads((root / 'sent').read_text())
    assert url == 'https://api.openai.com/v1/decisions' and body['model'] == 'gpt-6-luna'
    assert body['input'] == [dict(role='user', content=[dict(type='input_json', data=SPEC['state'])])]
    predicate, route, risk = body['questions']
    assert predicate['type'] == 'predicate' and predicate['name'] == 'supported'
    assert route['choices'] == [dict(value=k) for k in PROBS] and risk['levels'][2] == dict(label='high')
    journal, = root.glob('*.jsonl')
    assert journal.stat().st_mode & 0o777 == 0o600 and b'canary' not in journal.read_bytes() + proc.stderr
    assert sp.check_output([BIN, 'verify', journal], env={'PATH': ''}) == proc.stdout
    assert b'Complete' in sp.check_output([BIN, 'status', journal])
    refused = sp.run([BIN, 'resume', journal, '--retry-uncertain'], capture_output=True)
    assert refused.returncode and b'cannot resume' in refused.stderr
    lines = journal.read_bytes().splitlines(keepends=True)
    journal.write_bytes(lines[0] + lines[1].replace(b'1.8', b'9.8'))
    bad = sp.run([BIN, 'verify', journal], capture_output=True)
    assert bad.returncode and not bad.stdout and b'invalid score' in bad.stderr


def metering(root):
    for value in (0, None, -1, 2**64, '5', 1.5):
        raw = json.dumps(dict(answers=OPENAI, usage={'input_tokens': value})).encode()
        fixture(root, raw + b'200')
        result = json.loads(invoke(root, SPEC).stdout)
        if value == 0:
            assert result['input_tokens'] == 0
        else:
            assert 'input_tokens' not in result
        check_results(result, SPEC['model'])


def system_one(root, model, provider='opencode'):
    fixture(root, json.dumps(dict(model=model, answers=SYSTEM_ONE, usage={'input_tokens': 127})).encode() + b'200')
    spec = dict(SPEC, model=provider + '/' + model)
    if provider == 'typesafe':
        for key in ('', 'op://Test/TypeSafe/credential'):
            assert b'TYPESAFE_API_KEY' in invoke(root, spec, KEYS | {'TYPESAFE_API_KEY': key}).stderr
        assert not (root / 'sent').exists() and not list(root.glob('*.jsonl'))
    with server(root, False) as p:
        call(p, 'classify', spec, error='--live')
        assert call(p, 'status')['cursor'] == 0
    with patch.dict(os.environ, KEYS), server(root) as p:
        assert call(p, 'classify', spec)['running']
        until(lambda: not call(p, 'status')['running'])
        s = call(p, 'status')
        assert s['outcome'] == 2 and s['attempts'] == 1, s
        results = call(p, 'results')
        assert results['input_tokens'] == 127
        check_results(results, spec['model'])
        call(p, 'classify', spec, error='already started')
        call(p, 'resume', error='cannot resume')
    with server(root, False) as p:
        results = call(p, 'results')
        assert results['input_tokens'] == 127
        check_results(results, spec['model'])
        assert call(p, 'event', {'id': 1})['event']['Classify']['0']['state'] == spec['state']
    url, body = json.loads((root / 'sent').read_text())
    assert url == ('https://api.typesafe.ai/v1/systemone' if provider == 'typesafe'
                   else 'https://opencode.ai/inference/systemone/v1/systemone')
    assert b'canary' not in (root / 'events').read_bytes()
    assert body['model'] == model and body['state'] == spec['state']
    assert body['questions']['supported']['type'] == 'noul'
    assert body['questions']['risk']['criteria'] == ['low', 'medium', 'high']
    assert body['questions']['route']['criteria'] == {k: k for k in PROBS}


def interrupted(root):
    fixture(root, envelope(OPENAI))
    (root / 'block').touch()
    with patch.dict(os.environ, KEYS), server(root) as p:
        call(p, 'classify', SPEC)
        until(lambda: (root / 'sent').exists())
        s = call(p, 'cancel')
        assert s['exhausted'] and not s['outcome'] and not children(p)
    with server(root) as p:
        call(p, 'resume', error='cannot resume')
        call(p, 'results', error='no recorded')
        assert call(p, 'status')['failure']
    assert len((root / 'sent').read_text().splitlines()) == 1


def invalid(root):
    fixture(root, envelope(OPENAI))
    q = SPEC['questions'][0]
    for change in [dict(model='https://untrusted'), dict(state={'data': 'Bearer fake'}), dict(questions=[]),
                   dict(questions=[q, q]), dict(questions=[dict(q, type='score', options=['low'])]),
                   dict(questions=[dict(q, type='choice', options=['yes', 'yes'])])]:
        assert invoke(root, SPEC | change).returncode
    assert not list(root.glob('*.jsonl'))
    for env in ({}, {'OPENAI_API_KEY': 'bad\nkey'}):
        assert b'OPENAI_API_KEY' in invoke(root, SPEC, env).stderr
    assert not list(root.glob('*.jsonl'))
    with patch.dict(os.environ, {'OPENAI_API_KEY': ''}), server(root) as p:
        call(p, 'classify', SPEC, error='OPENAI_API_KEY')
        assert call(p, 'status')['cursor'] == 0
    for dup in [json.dumps(SPEC).replace('"claim":', r'"cl\u0061im": "other", "claim":'),
                json.dumps(SPEC).replace('"type": "bool"', '"type":"choice","type":"bool"')]:
        (root / 'spec').write_text(dup)
        bad = sp.run([FIXTURE, 'classify', 'spec'], cwd=root, env=dict(KEYS, PATH=str(root)), capture_output=True)
        assert bad.returncode and b'duplicate' in bad.stderr
    assert not (root / 'sent').exists()
    for raw in [b'private error body401', b'{}429', b'{}302', b'not-json200', b'{}{}200', b'x' * 1048580,
                envelope(OPENAI[:2]), envelope([*OPENAI[:2], OPENAI[0]]),
                json.dumps(dict(model='wrong-model', answers=OPENAI)).encode() + b'200',
                envelope(OPENAI).replace(b'"score": 1.8', b'"score": 1.8, "score": 0'),
                envelope([dict(OPENAI[0], type='refusal'), *OPENAI[1:]]),
                envelope([OPENAI[0], dict(OPENAI[1], probability=2), OPENAI[2]]),
                envelope([*OPENAI[:2], dict(OPENAI[2], choice='unknown')]),
                envelope(OPENAI).replace(b'0.94', b'0.14')]:
        (root / 'reply').write_bytes(raw)
        p = invoke(root, SPEC)
        assert p.returncode and not p.stdout and b'private error' not in p.stderr, p
    assert all(b'Classified' not in path.read_bytes() for path in root.glob('*.jsonl'))


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    signal.alarm(30)
    for case, *args in [(direct,), (metering,), (system_one, 'gemini-decision-1'), (system_one, 'gpt-6-luna-decision'),
                        (system_one, 'jev-1.14'), (system_one, 'jev-1.16.0', 'typesafe'), (interrupted,), (invalid,)]:
        with tempfile.TemporaryDirectory() as tmp:
            case(Path(tmp), *args)
    print('PASS: classifier CLI and RPC, both protocols, privacy, refusal, cancellation and replay')
