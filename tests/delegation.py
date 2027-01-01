"""Bounded review through real stdio and the isolated Responses fixture. No quota."""
import json
import signal
import subprocess as sp
import tempfile
from pathlib import Path

from rpc import BIN, FIXTURE, call, offline, server, until

SPEC = dict(goal='Is this rate reliable?', evidence='120 visits, 96 IDs, 12 conversions', delegate={})
POLICY = dict(target='Audit repeated IDs', refs=[2], identified=True, rationale='Synthetic calibration',
              ship_cost=0, experiment_cost=5, states=[dict(probability_bp=5000, payoff=100, positive_bp=8000),
                                                     dict(probability_bp=5000, payoff=-100, positive_bp=2000)])


def priced(cost):
    return SPEC | {'delegate': {'policy': POLICY | {'experiment_cost': cost}}}


def stopped(p):
    until(lambda: not call(p, 'status')['running'])
    return call(p, 'status')


def manual(root):
    # Fractional utility must survive a journal close and replay.
    a, b = POLICY['states']
    policy = POLICY | {'states': [a | {'positive_bp': 8001}, b]}
    plan = dict(key='audit', goal=SPEC['goal'], concurrency=1, delegate={'policy': policy})
    req = dict(kind='delegate', claim=POLICY['target'], basis='Possible double counting', refs=[2], terminal=False)
    with server(root, False) as p:
        call(p, 'submit', plan)
        call(p, 'observe', dict(agent=0, text='extra'), error='shared evidence')
        initial, = call(p, 'dispatch', dict(evidence=SPEC['evidence']))['pending']
        ctx = call(p, 'context', dict(id=initial))
        assert ctx['delegate'] == {'target': POLICY['target']} and 'calibration' not in str(ctx)
        req['call_id'] = initial
        for change, reason in [({'terminal': True}, 'nonterminal'), ({'claim': 'Unpriced'}, 'target'),
                               ({'refs': [3]}, 'citation'), ({'claim': 'x' * 1025}, '1024')]:
            call(p, 'decide', req | change, error=reason)
        request = call(p, 'decide', req)
    with server(root, False) as p:
        assert call(p, 'event', dict(id=3))['event']['Review']['0']['utility']['evsi'] == 30.005
        child, = call(p, 'dispatch')['pending']
        assert call(p, 'context', dict(id=child)) == dict(call_id=child, agent=1, task=POLICY['target'], evidence=ctx['evidence'])
        call(p, 'decide', req | {'call_id': child}, error='not authorized')
        result = dict(kind='rejection', claim='Count visits, not users', basis='96 IDs', refs=[2], terminal=True)
        finding = call(p, 'decide', result | {'call_id': child})
        final, = call(p, 'dispatch')['pending']
        call(p, 'decide', req | {'call_id': final}, error='not authorized')
        result.update(call_id=final, refs=[2, finding])
        call(p, 'decide', result, error='cite all')
        result['refs'].append(request)
        call(p, 'decide', result | {'kind': 'revision'}, error='being revised')
        outcome = call(p, 'decide', result)
        assert call(p, 'dispatch') == {'outcome': outcome, 'pending': []}
        assert call(p, 'context', dict(id=initial)) == ctx
        assert [r['id'] for r in call(p, 'results')] == [finding, outcome]
        call(p, 'evaluate', POLICY | {'refs': [request]}, error='terminal')
        assert call(p, 'evaluate', POLICY | {'refs': [outcome]})['action'] == 'experiment'


def gate(root, cost, force=False):
    env = offline(root)
    if force:
        (root / 'force-delegate').touch()
    with server(root) as p:
        for change, msg in [({'max_attempts': 2}, 'max_attempts'), ({'concurrency': 2}, 'concurrency'),
                            ({'tasks': ['extra']}, 'no tasks'), ({'delegate': {'policy': POLICY | {'refs': [1]}}}, 'refs'),
                            ({'delegate': {'policy': POLICY | {'target': 'Bearer fake'}}}, 'credential')]:
            call(p, 'start', SPEC | change, error=msg)
        assert call(p, 'status')['cursor'] == 0
        call(p, 'start', priced(cost))
        status = stopped(p)
        receipt = call(p, 'event', dict(id=3))['event']['Review']['0']
        assert receipt['utility']['evsi'] == 30 and receipt['action'] == ('experiment' if cost < 30 else 'hold')
        assert status['attempts'] == (3 if cost < 30 else 1), status
        if force:
            assert status['failure'] and not status['outcome'] and status['workers'] == 0
            return
        assert status['outcome'] and status['completed'] == status['workers'] == int(cost < 30), status
    journal = root / 'events'
    report = sp.check_output([BIN, 'verify', journal], env=env)
    assert b'Review gate #3' in report and b'0 without a recorded result' in report
    entries = journal.read_bytes().splitlines(keepends=True)
    for i, event, field, new in [(1, 'Share', 'evidence', 'Changed'), (2, 'Review', 'action', 'ship')]:
        changed = entries.copy()
        entry = json.loads(entries[i])
        entry['event'][event]['0'][field] = new
        changed[i] = json.dumps(entry).encode() + b'\n'
        journal.write_bytes(b''.join(changed))
        bad = sp.run([BIN, 'verify', journal], env=env, capture_output=True)
        assert bad.returncode and b'authorization' in bad.stderr, bad


def no_experiment(root, identified):
    offline(root)
    policy = dict(target=POLICY['target'], refs=[2], identified=identified, rationale='No review calibration')
    if identified:
        policy.update(ship_cost=0, states=[dict(probability_bp=10000, payoff=50)])
    with server(root) as p:
        call(p, 'start', SPEC | {'delegate': {'policy': policy}})
        done = stopped(p)
        assert done['attempts'] == 1 and done['outcome']
        assert call(p, 'event', dict(id=3))['event']['Review']['0']['action'] == ('ship' if identified else 'abstain')


def restart(root, budget, stage):
    agents = ['0', '1', '0']
    index = [0, 1, 'return'].index(stage)
    offline(root, stage)
    with server(root) as p:
        call(p, 'start', SPEC | {'max_attempts': budget})
        until(lambda: (root / 'calls').exists() and (root / 'calls').read_text().splitlines() == agents[:index + 1])
        state = call(p, 'cancel')
        assert state['workers'] == int(index > 0) and state['attempts'] == index + 1
    (root / f'block-{stage}').unlink()
    with server(root) as p:
        if budget == 3:
            assert state['exhausted'] and not state['retry_token']
            call(p, 'resume', error='not enough')
            assert call(p, 'status')['exhausted']
            return
        call(p, 'resume', error='retry')
        call(p, 'resume', dict(retry_token=state['retry_token']))
        done = stopped(p)
        assert done['outcome'] and done['attempts'] == budget
        assert (root / 'calls').read_text().splitlines() == agents[:index + 1] + agents[index:]


def direct(root):
    env = offline(root)
    (root / 'direct').touch()
    (root / 'spec').write_text(json.dumps(SPEC))
    report = sp.check_output([FIXTURE, 'run', 'spec'], cwd=root, env=env, stderr=sp.PIPE)
    assert b'Attempts: 1/4' in report and (root / 'calls').read_text().strip() == '0'


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    signal.alarm(30)
    interruptions = [(restart, budget, stage) for budget in (3, 4) for stage in (0, 1, 'return')]
    for case, *args in [(manual,), (direct,), (gate, 5), (gate, 30), (gate, 31, True),
                        (no_experiment, True), (no_experiment, False), *interruptions]:
        with tempfile.TemporaryDirectory() as tmp:
            case(Path(tmp), *args)
    print('PASS: direct, one child, evidence isolation, EVSI gate, replay, refusal, consent and exhaustion')
