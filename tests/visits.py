"""Reconstruct the shipped experiment from its journal alone, without a provider."""
import csv
from fractions import Fraction
import json
from pathlib import Path
import signal
import subprocess as sp
import tempfile
from unittest import TestCase

from rpc import BIN, call, server


# This oracle knows the experiment, not Euler's ledger or provider implementation.
def reconstruct(evidence):
    rows = list(csv.DictReader(evidence.splitlines()))
    assert len(rows) == len({int(row['id']) for row in rows}) == 200
    assert all(row['arm'] in ('A', 'B') and row['time'] in ('morning', 'evening')
               and row['converted'] in ('0', '1') for row in rows)

    def rate(arm, time=None):
        visits = [int(r['converted']) for r in rows if r['arm'] == arm and (not time or r['time'] == time)]
        return Fraction(100 * sum(visits), len(visits)), len(visits)

    (a, na), (b, nb) = rate('A'), rate('B')
    (am, ma), (bm, mb) = rate('A', 'morning'), rate('B', 'morning')
    (ae, _), (be, _) = rate('A', 'evening'), rate('B', 'evening')
    assert na == nb == 100 and b > a and am > bm and ae > be
    assert mb > ma and am > ae and bm > be
    return {
        1: ('conclusion', f'B leads {b}% to {a}% overall', f'{b} vs {a} conversions, each from {na} visits'),
        2: ('conclusion', 'A leads in both strata',
            f"Morning {am}% vs {bm}%, evening {ae}% vs {be}%; {mb} of B's {nb} visits were in the morning versus {ma} for A"),
        3: ('rejection', 'Duplicate visits ruled out', f'All {len(rows)} IDs are distinct'),
        4: ('conclusion', f'Equal weighting favors A, {(am + ae) / 2}% to {(bm + be) / 2}%',
            f'Average the two rates for each arm: ({am}+{ae})/2 and ({bm}+{be})/2'),
        0: ('conclusion', 'Different traffic mixes explain the reversal',
            'B has more morning visits, when both groups convert better. A leads in both strata and under equal weights. '
            'No duplicate IDs; these comparisons do not establish causality.'),
    }


def verify(path, valid=True):
    p = sp.run([BIN, 'verify', path], capture_output=True, text=True, env={'PATH': ''}, timeout=5)
    if valid:
        assert p.returncode == 0, p.stderr
    else:
        assert p.returncode == 1 and p.stderr and not p.stdout, (p.returncode, p.stderr, p.stdout)
    return p.stdout


def audit(path):
    report = verify(path)
    entries = [json.loads(line) for line in path.read_bytes().splitlines()]
    plan = entries[0]['event']['Submit']['0']
    shared = entries[1]
    expected = reconstruct(shared['event']['Share']['0']['evidence'])
    assert len(plan['tasks']) == 4
    calls, decisions = {}, {}
    for entry in entries[2:]:
        event = entry['event']
        if 'Snapshot' in event:
            calls[entry['id']] = event['Snapshot']['0']
            continue
        d = event['Decide']['0']
        snapshot = calls.pop(d['call_id'])
        agent = snapshot['agent']
        assert agent not in decisions and d['terminal']
        refs = [shared['id']] if agent else [decisions[i]['id'] for i in range(1, 5)]
        assert sorted(d['refs']) == sorted(snapshot['visible']) == sorted(refs)
        if (d['kind'], d['claim'], d['basis']) != expected[agent]:
            raise ValueError(f'Finding #{entry["id"]} disagrees with the recorded visits: {d}')
        links = json.dumps(d['refs'], separators=(',', ':'))
        assert d['claim'] in report and d['basis'] in report and f'Evidence: {links}' in report
        decisions[agent] = entry
    assert not calls and set(decisions) == set(range(5))
    return plan, shared, decisions


def dispatch(root, plan, shared, decisions):
    # Disconnect after dispatch. The same submission and dispatch must return the same open calls.
    evidence = shared['event']['Share']['0']
    with server(root, live=False) as p:
        first = call(p, 'submit', plan)
        opened = call(p, 'dispatch', evidence)
    with server(root, live=False) as p:
        assert call(p, 'submit', plan) == first
        work = call(p, 'dispatch', evidence)
        assert work == opened and len(work['pending']) == plan['concurrency']
        workers = {}
        while work['pending']:
            # Settle out of order so the parent cannot rely on the order of completion.
            cid = work['pending'][-1]
            ctx = call(p, 'context', {'id': cid})
            agent = ctx['agent']
            if agent:
                assert ctx['task'] == plan['tasks'][agent - 1] and ctx['evidence'] == [shared]
            else:
                assert ctx['task'] == plan['goal'] and ctx['evidence'] == [workers[i] for i in range(1, 5)]
            refs = [e['id'] for e in ctx['evidence']]
            answer = dict(decisions[agent]['event']['Decide']['0'], call_id=cid, refs=refs)
            result = call(p, 'decide', answer)
            workers[agent] = {'id': result, 'event': {'Decide': {'0': answer}}}
            work = call(p, 'dispatch')
        assert work['outcome'] == workers[0]['id']
    audit(root / 'events')


def tamper(path, sample, decisions):
    lines = sample.read_bytes().splitlines(keepends=True)

    def substitute(i, entry):
        path.write_bytes(b''.join(lines[:i] + [json.dumps(entry).encode() + b'\n'] + lines[i + 1:]))

    path.write_bytes(b''.join(lines)[:-1])
    verify(path, valid=False)

    # Change a conversion, not the links. Only the independent count should catch it.
    changed = json.loads(lines[1])
    share = changed['event']['Share']['0']
    share['evidence'] = share['evidence'].replace('10,A,morning,0\n', '10,A,morning,1\n', 1)
    substitute(1, changed)
    with TestCase().assertRaisesRegex(ValueError, 'disagrees with the recorded visits'):
        audit(path)

    for agent, refs in [(1, [decisions[2]['id']]), (2, [decisions[1]['id']]), (0, [decisions[1]['id']])]:
        # A future result, an existing but unseen sibling result, and an incomplete synthesis.
        i = decisions[agent]['id'] - 1
        entry = json.loads(lines[i])
        entry['event']['Decide']['0']['refs'] = refs
        substitute(i, entry)
        verify(path, valid=False)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    signal.alarm(20)
    sample = BIN.parent / 'examples/visits.jsonl'
    plan, shared, decisions = audit(sample)
    with tempfile.TemporaryDirectory() as tmp:
        tamper(Path(tmp) / 'bad', sample, decisions)
        for slots in (1, 2):
            root = Path(tmp) / str(slots)
            root.mkdir()
            dispatch(root, dict(plan, concurrency=slots), shared, decisions)
    print('PASS: reconstructed visits, rejection, synthesis, tampering, RPC isolation and reconnect with 1 and 2 slots')
