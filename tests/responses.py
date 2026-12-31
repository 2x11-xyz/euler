"""Deterministic Responses wire fixture. Copy as `responses` into a private PATH for process tests."""
import json
import sys
import time
from pathlib import Path

request = json.load(sys.stdin)
root = Path(__file__).parent
agent = request['agent']
with (root / 'calls').open('a') as f:
    print(agent, file=f)
stage = 'return' if agent == 0 and len(request['evidence']) > 1 else agent
while (root / f'block-{stage}').exists():
    time.sleep(0.02)
if (root / f'fail-{agent}').exists():
    sys.exit(1)
answer = dict(kind='conclusion', claim=f'Finding {agent}', basis=request['task'],
              refs=[e['id'] for e in request['evidence']])
mode, model, thinking = sys.argv[1:]
assert model.startswith('gpt-') and thinking in ('low', 'medium', 'high', 'xhigh')
with (root / 'selections').open('a') as log:
    print(model, thinking, file=log)
if 'delegate' in request and not (root / 'direct').exists():
    assert mode == '--live-delegate'
    answer.update(kind='delegate', claim=request['delegate']['target'] or 'Check duplicates', basis='ID reuse could skew the rate')
if (root / 'force-delegate').exists():
    answer.update(kind='delegate')
m = dict(id='msg_1', type='message', role='assistant', status='completed',
         content=[dict(type='output_text', text=json.dumps(answer))])
print(json.dumps(dict(type='response.completed', response=dict(
    id='resp_1', status='completed', model=model, output=[m]))))
