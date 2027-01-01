"""End-to-end regression tests for low-friction headless CLI, reliability, add-on hooks, and provenance."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import signal
import subprocess as sp
import sys
import tempfile
import time

from coding import DONE, EDIT, server, setup, start, stopped, verify
from rpc import BIN, FIXTURE, call, until


def headless_cli(root):
    env = setup(root, dict(DONE, answer='First\nline'), dict(DONE, answer='Second answer'))
    work = root / 'work'
    # Auto-load a large (>10 KiB) AGENTS.md into pinned Begin.context to also
    # test multi-chunk line-1 reading in latest_journal (-c).
    agents_text = 'Run pytest for tests.\n' + ('# guideline line\n' * 650)
    (work / 'AGENTS.md').write_text(agents_text)

    # 1. Piped stdin prompt + plain text stdout by default.
    r1 = sp.run([FIXTURE], cwd=work, env=env, input='Summarize via stdin\n', text=True, capture_output=True, check=True)
    assert r1.stdout == 'First\nline\n', r1.stdout
    assert 'Journal:' in r1.stderr

    # 2. -c / --continue follows up on the latest journal in cwd without copying paths and prints Journal:.
    r2 = sp.run([FIXTURE, '-c', 'Add tests'], cwd=work, env=env, stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert r2.stdout == 'Second answer\n', r2.stdout
    assert 'Journal:' in r2.stderr
    calls = [json.loads(line) for line in (root / 'calls').read_text().splitlines()]
    assert calls[0]['prompt'] == 'Summarize via stdin'
    assert calls[0]['context'] == agents_text
    assert calls[1]['prompt'] == 'Add tests'

    # 3. --json returns JSON-encoded string; -p / -- allow dash and subcommand prompts; --journal sets path.
    (root / 'calls').unlink()
    setup_actions = root / 'actions'
    setup_actions.write_text(json.dumps([dict(DONE, answer='Dash ok'), dict(DONE, answer='Sub ok')]))
    explicit_journal = root / 'custom.jsonl'
    r3 = sp.run([FIXTURE, '--json', '--max-calls', '5', '--journal', str(explicit_journal), '--', '- bullet prompt'],
                cwd=work, env=env, stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert json.loads(r3.stdout) == 'Dash ok'
    assert explicit_journal.is_file()
    r4 = sp.run([FIXTURE, '-p', 'status'], cwd=work, env=env, stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert r4.stdout == 'Sub ok\n'
    first_call = json.loads((root / 'calls').read_text().splitlines()[0])
    assert first_call['turns_left'] == 5 and first_call['prompt'] == '- bullet prompt'

    # 4. Exact 16 KiB initial prompt via stdin AND 16 KiB follow-up with quotes succeed regardless of cwd length.
    (root / 'calls').unlink()
    setup_actions.write_text(json.dumps([dict(DONE, answer='Big1'), dict(DONE, answer='Big2')]))
    big_prompt = ('"' + 'a' * 16382 + '"')
    assert len(big_prompt.encode()) == 16384
    r5 = sp.run([FIXTURE], cwd=work, env=env, input=big_prompt, text=True, capture_output=True, check=True)
    assert r5.stdout == 'Big1\n'
    r6 = sp.run([FIXTURE, '-c', big_prompt], cwd=work, env=env, stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert r6.stdout == 'Big2\n'
    too_big = sp.run([FIXTURE], cwd=work, env=env, input=('a' * 16385), text=True, capture_output=True)
    assert too_big.returncode != 0


def active_journal_and_file_edge_cases(root):
    # 1. Active --journal inside cwd AND inactive completed Euler journals (with opaque-canary)
    #    must not be readable or searchable, while ordinary JSONL data remains readable.
    # 2. Regular file named 'build' must not be skipped by search.
    # 3. Single line > 16 KiB must be readable via read_lines_slice without returning [empty slice].
    # 4. Paging past line 1 (start_line=2) must still refuse files with secrets on line 1.
    # First produce a real completed journal containing opaque-canary.
    setup(root, DONE)
    with server(root) as p:
        start(p)
        stopped(p, 'complete')
    completed_journal = (root / 'journal.jsonl').read_bytes()
    assert b'opaque-canary' in completed_journal
    (root / 'journal.jsonl').unlink()
    (root / 'calls').unlink()

    work_journal = root / 'work/active.jsonl'
    (root / 'work/prev_run.jsonl').write_bytes(completed_journal)
    (root / 'work/records.jsonl').write_text('{"note":"NORMAL_JSONL_OK"}\n')
    (root / 'work/build').write_text('BUILD_FILE_MARKER = 1\n')
    (root / 'work/minified.js').write_text('MIN_START_' + ('a' * 20000) + '_MIN_END')
    (root / 'work/hidden_secret.txt').write_text('-----BEGIN PRIVATE KEY-----\npublic line 2\n')
    (root / 'actions').write_text(json.dumps([
        dict(tool='search', query='Check files', basis='Try reading active journal'),
        dict(tool='read', path='active.jsonl', basis='Try direct read of active journal'),
        dict(tool='search', query='canary', basis='Try searching inactive completed Euler journal'),
        dict(tool='read', path='prev_run.jsonl', basis='Try reading inactive completed Euler journal'),
        dict(tool='read', path='records.jsonl', basis='Read ordinary JSONL data'),
        dict(tool='search', query='BUILD_FILE_MARKER', basis='Search regular file named build'),
        dict(tool='read', path='minified.js', start_line=1, max_lines=5, basis='Read long single line'),
        dict(tool='read', path='hidden_secret.txt', start_line=2, max_lines=5, basis='Read past line-1 secret'),
        DONE,
    ]))
    env = dict(PATH=str(root), HOME=str(root))
    r = sp.run([FIXTURE, '--journal', str(work_journal), 'Check files'], cwd=root / 'work', env=env,
               stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert r.stdout == 'Done.\n'
    history = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
    assert 'active.jsonl' not in history[1]['output'] and 'No matches' in history[1]['output'], history[1]
    assert 'Read refused:' in history[3]['output'], history[3]
    assert 'prev_run.jsonl' not in history[5]['output'] and 'No matches' in history[5]['output'], history[5]
    assert 'Read refused:' in history[7]['output'], history[7]
    assert 'NORMAL_JSONL_OK' in history[9]['output'], history[9]
    assert 'build:1:BUILD_FILE_MARKER' in history[11]['output'], history[11]
    assert 'MIN_START_' in history[13]['output'] and 'line 1 truncated' in history[13]['output'], history[13]
    assert 'Read refused:' in history[15]['output'] and 'public line 2' not in history[15]['output'], history[15]

    # 5. Completed Euler journal or oversized (>16 KiB) AGENTS.md must NOT be loaded and must emit stderr note.
    (root / 'work/AGENTS.md').write_bytes(completed_journal)
    (root / 'calls').unlink()
    (root / 'actions').write_text(json.dumps([DONE]))
    r_agents = sp.run([FIXTURE, 'Ignore journal AGENTS'], cwd=root / 'work', env=env,
                      stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert r_agents.stdout == 'Done.\n' and 'skipped AGENTS.md' in r_agents.stderr, r_agents.stderr
    agents_call = json.loads((root / 'calls').read_text().splitlines()[0])
    assert 'context' not in agents_call, agents_call

    (root / 'work/AGENTS.md').write_text('x' * 17000)
    (root / 'calls').unlink()
    r_big = sp.run([FIXTURE, 'Ignore huge AGENTS'], cwd=root / 'work', env=env,
                   stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
    assert r_big.stdout == 'Done.\n' and 'exceeds 16 KiB' in r_big.stderr, r_big.stderr
    big_call = json.loads((root / 'calls').read_text().splitlines()[0])
    assert 'context' not in big_call, big_call

    # 6. Pre-publication edit failure (read-only parent dir -> cannot create temp file)
    #    must return a normal Edit refused Result so the agent recovers without human resolution.
    #    Probe whether chmod(0555) is actually enforced (skipped under root / CAP_DAC_OVERRIDE).
    (root / 'work/AGENTS.md').unlink()
    ro_dir = root / 'work/ro_sub'
    ro_dir.mkdir()
    (ro_dir / 'target.py').write_text('x = 1\n')
    ro_dir.chmod(0o555)
    try:
        try:
            (ro_dir / '.probe').write_text('x')
            (ro_dir / '.probe').unlink()
            enforces_ro = False
        except PermissionError:
            enforces_ro = True
        if enforces_ro:
            (root / 'calls').unlink()
            (root / 'actions').write_text(json.dumps([
                dict(tool='edit', path='ro_sub/target.py', before='x = 1', after='x = 2', basis='Try edit in read-only dir'),
                DONE,
            ]))
            r_ro = sp.run([FIXTURE, 'Edit read-only dir'], cwd=root / 'work', env=env,
                          stdin=sp.DEVNULL, text=True, capture_output=True, check=True)
            assert r_ro.stdout == 'Done.\n'
            ro_hist = json.loads((root / 'calls').read_text().splitlines()[-1])['history']
            assert 'Edit refused:' in ro_hist[1]['output'] and 'target untouched' in ro_hist[1]['output'], ro_hist[1]
            assert (ro_dir / 'target.py').read_text() == 'x = 1\n'
    finally:
        ro_dir.chmod(0o755)


def run_env_wrapper_tail_and_timeout(root):
    # Custom tool on PATH + HOME preserved + secrets scrubbed + EULER_EXEC wrapper +
    # UTF-8 boundary at 2048 + escape-heavy tail preservation + killed timeout.
    custom_bin = root / 'bin'
    custom_bin.mkdir()
    tool = custom_bin / 'mytool'
    tool.write_text('#!/usr/bin/env python3\nimport os\nprint("HOME=" + os.environ.get("HOME", ""))\nprint("SECRET=" + os.environ.get("OPENAI_API_KEY", "NONE"))\n')
    tool.chmod(0o755)

    wrapper = custom_bin / 'wrap'
    wrapper.write_text('#!/usr/bin/env python3\nimport os, sys\nprint("WRAPPED", flush=True)\nos.execvp(sys.argv[1], sys.argv[1:])\n')
    wrapper.chmod(0o755)

    # Wrapper emits 8 bytes ("WRAPPED\n"), so 2039 'a' bytes place 2-byte 'é' across 2047..2048.
    utf8_seam = "import sys; sys.stdout.buffer.write(b'a' * 2039 + 'é'.encode() + b'OK_UTF8\\n')"
    # Safe quoted marker literal straddling SCAN_OVERLAP (991 = 1024 - 32 - 1, minus 8 bytes "WRAPPED\n" = 983).
    scan_seam = "import sys; sys.stdout.write('x' * 983 + '\"Bear' + 'er \"' + 'y' * 24)"
    escape_heavy = "print('HEAD_ESC'); print('\"' * 15000); print('TAIL_ESC_SUMMARY')"
    tail_script = "print('HEAD_MARKER'); print('x' * 50000); print('TAIL_FAILURE_SUMMARY')"
    # Marker falls in the omitted middle region while credential payload would land in the retained tail.
    dropped_marker_secret = "print('p' * 3000 + 'Bear' + 'er ' + 'TOPSECRET_CRED_' + 'q' * 13800)"
    timeout_script = "import time; print('BEFORE_TIMEOUT', flush=True); time.sleep(10)"

    env = setup(
        root,
        dict(tool='run', argv=['mytool'], basis='Check PATH, HOME, secret scrub, wrapper'),
        dict(tool='run', argv=[sys.executable, '-c', utf8_seam], basis='Check UTF-8 across 2048 seam'),
        dict(tool='run', argv=[sys.executable, '-c', scan_seam], basis='Check quoted marker across SCAN_OVERLAP seam'),
        dict(tool='run', argv=[sys.executable, '-c', escape_heavy], basis='Check escape-heavy tail'),
        dict(tool='run', argv=[sys.executable, '-c', tail_script], basis='Check head+tail capture'),
        dict(tool='run', argv=[sys.executable, '-c', dropped_marker_secret], basis='Check pre-truncation secret scan'),
        dict(tool='run', argv=[sys.executable, '-c', timeout_script], basis='Check timeout returns Result'),
    )
    env['PATH'] = f"{root}:{custom_bin}:/usr/bin:/bin"
    env['OPENAI_API_KEY'] = 'sk-proj-must-never-leak-to-child'
    env['EULER_EXEC'] = 'wrap'

    # Invalid EULER_CMD_TIMEOUT must fail cleanly upfront without calling the model or stranding a journal.
    bad_env = dict(env, EULER_CMD_TIMEOUT='999')
    bad_timeout = sp.run([FIXTURE, 'Run checks'], cwd=root / 'work', env=bad_env,
                         stdin=sp.DEVNULL, text=True, capture_output=True)
    assert bad_timeout.returncode != 0 and 'EULER_CMD_TIMEOUT' in bad_timeout.stderr, bad_timeout.stderr
    assert not (root / 'calls').exists(), 'invalid EULER_CMD_TIMEOUT must fail before calling model'

    env['EULER_CMD_TIMEOUT'] = '1'

    run = sp.run([FIXTURE, 'Run checks'], cwd=root / 'work', env=env, stdin=sp.DEVNULL, text=True, capture_output=True, check=True, timeout=15)
    assert run.stdout == 'Done.\n', run.stdout
    calls = [json.loads(line) for line in (root / 'calls').read_text().splitlines()]
    history = calls[-1]['history']
    out1 = history[1]['output']
    assert 'WRAPPED' in out1 and f'HOME={root}' in out1 and 'SECRET=NONE' in out1, out1
    assert 'must-never-leak' not in out1
    out2 = history[3]['output']
    assert 'éOK_UTF8' in out2 and '\ufffd' not in out2, out2
    out3 = history[5]['output']
    assert 'withheld' not in out3 and '"Bearer "' in out3, out3
    out4 = history[7]['output']
    assert 'TAIL_ESC_SUMMARY' in out4 and '[truncated]' in out4, out4
    out5 = history[9]['output']
    assert 'HEAD_MARKER' in out5 and 'TAIL_FAILURE_SUMMARY' in out5 and '[truncated]' in out5, out5
    out6 = history[11]['output']
    assert 'withheld' in out6 and 'TOPSECRET_CRED_' not in out6, out6
    out7 = history[13]['output']
    assert 'command timed out after 1s' in out7 and 'BEFORE_TIMEOUT' in out7, out7


def final_edit_on_last_call(root):
    # Final call allows edit with on_success (1-call budget succeeds!) AND recovers
    # across a crash right after Proposal (before Started) without needing another call.
    edit = dict(EDIT, on_success='Fixed on call 1.')
    setup(root, edit)
    source = root / 'work/calc.py'
    # Hold flock during initial run so Proposal pins the untouched file digest,
    # then truncate after Proposal (before Started) and resume with 0 remaining calls.
    with source.open() as target, server(root) as p:
        fcntl.flock(target, fcntl.LOCK_EX)
        call(p, 'start', dict(prompt='Fix in one call', max_calls=1))
        stopped(p, 'failed')
    assert 'a-b' in source.read_text()
    journal = root / 'journal.jsonl'
    rows = journal.read_bytes().splitlines(keepends=True)
    journal.write_bytes(b''.join(rows[:3]))
    with server(root) as p:
        call(p, 'resume')
        done = stopped(p, 'complete')
        assert done['attempts'] == 1 and done['answer'] == 'Fixed on call 1.'
    assert 'a+b' in source.read_text()
    assert len((root / 'calls').read_text().splitlines()) == 1


def invalid_action_checkpoint(root):
    # 1. Invalid action must still honor work.checkpoint_every.
    setup(root, dict(DONE, extra='bogus'), DONE)
    with server(root) as p:
        call(p, 'start', dict(prompt='Check', work=dict(max_calls=4, checkpoint_every=1)))
        paused = stopped(p, 'checkpoint')
        assert paused['attempts'] == 1 and paused['token']
        assert len((root / 'calls').read_text().splitlines()) == 1
        call(p, 'resume', dict(token=paused['token']))
        done = stopped(p, 'complete')
        assert done['attempts'] == 2 and done['answer'] == DONE['answer']

    # 2. A valid settled response.completed with reasoning-only / empty text must recover
    #    via Invalid (preserving usage) rather than stranding in unknown/validation_error.
    (root / 'journal.jsonl').unlink()
    count_file = root / 'empty_count'
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys
sys.stdin.read()
p = pathlib.Path({str(count_file)!r})
n = int(p.read_text()) if p.exists() else 0
p.write_text(str(n + 1))
trace = dict(id='r', type='reasoning', summary=[], encrypted_content='opaque-canary')
usage = dict(input_tokens=11, output_tokens=3)
if n == 0:
    output = [trace]
else:
    output = [trace, dict(id='m', type='message', status='completed', role='assistant',
              content=[dict(type='output_text', text=json.dumps({DONE!r}))])]
print(json.dumps(dict(type='response.completed', response=dict(id=f'r{{n}}', status='completed',
      model=sys.argv[2], output=output, usage=usage))))
''')
    (root / 'responses').chmod(0o700)
    with server(root) as p:
        call(p, 'start', dict(prompt='Recover from reasoning-only reply', max_calls=3))
        done = stopped(p, 'complete')
        assert done['attempts'] == 2 and done['answer'] == DONE['answer']
    rows = (root / 'journal.jsonl').read_bytes().splitlines()
    inv = next(json.loads(r)['event']['Code']['0']['Invalid'] for r in rows if b'"Invalid"' in r)
    assert inv['usage']['input_tokens'] == 11 and inv['usage']['output_tokens'] == 3, inv
    sp.run([BIN, 'verify', root / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # 3. Settled semantic final_text() failure (duplicate final assistant messages with valid usage)
    #    must record Invalid without executing actions — recovering both in-budget AND via follow-up on max_calls=1.
    for budget_limit in (3, 1):
        (root / 'journal.jsonl').unlink()
        dup_count = root / f'dup_count_{budget_limit}'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys
sys.stdin.read()
p = pathlib.Path({str(dup_count)!r})
n = int(p.read_text()) if p.exists() else 0
p.write_text(str(n + 1))
usage = dict(input_tokens=13, output_tokens=4)
if n == 0:
    m1 = dict(id='m1', type='message', status='completed', role='assistant', content=[dict(type='output_text', text='')])
    m2 = dict(id='m2', type='message', status='completed', role='assistant', content=[dict(type='output_text', text=json.dumps({EDIT!r}))])
    output = [m1, m2]
else:
    output = [dict(id='m3', type='message', status='completed', role='assistant',
              content=[dict(type='output_text', text=json.dumps({DONE!r}))])]
print(json.dumps(dict(type='response.completed', response=dict(id=f'rd{{n}}', status='completed',
      model=sys.argv[2], output=output, usage=usage))))
''')
        (root / 'responses').chmod(0o700)
        with server(root) as p:
            call(p, 'start', dict(prompt='Handle duplicate final messages', max_calls=budget_limit))
            if budget_limit == 3:
                done = stopped(p, 'complete')
                assert done['attempts'] == 2 and done['answer'] == DONE['answer']
            else:
                exhausted = stopped(p, 'failed')
                assert 'budget' in exhausted['failure'] and 'unrecorded' not in exhausted['failure'], exhausted
                call(p, 'prompt', dict(prompt='Continue after invalid final response', cursor=exhausted['cursor']))
                done = stopped(p, 'complete')
                assert done['answer'] == DONE['answer']
        assert 'a-b' in (root / 'work/calc.py').read_text(), 'rejected duplicate message must not execute EDIT'
        sp.run([BIN, 'verify', root / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)


def budget_continuation(root):
    # 1. Settled call-budget exhaustion is continuable via a follow-up prompt (no dead-end).
    read = dict(tool='read', path='calc.py', basis='Inspect')
    setup(root, read, read, DONE)
    with server(root) as p:
        call(p, 'start', dict(prompt='Inspect', max_calls=2))
        exhausted = stopped(p, 'failed')
        assert 'budget' in exhausted['failure']
        call(p, 'prompt', dict(prompt='Continue and finish', cursor=exhausted['cursor']))
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer'] and done['turn_attempts'] == 1

    # 2. An interrupted final call (max_calls=1, killed after durable Call before response)
    #    must surface billing uncertainty and NOT look like ordinary settled budget exhaustion.
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'''#!{sys.executable}
import pathlib, sys, time
sys.stdin.read()
pathlib.Path(__file__).with_name('waiting').touch()
time.sleep(5)
''')
    with server(root) as p:
        call(p, 'start', dict(prompt='One shot', max_calls=1))
        until((root / 'waiting').exists)
        p.kill()
    with server(root) as p:
        uncertain = call(p, 'status')
        assert uncertain['state'] == 'failed' and 'unrecorded final model call' in uncertain['failure'], uncertain
        call(p, 'prompt', dict(prompt='Ignore uncertainty', cursor=uncertain['cursor']), error='finish')
        call(p, 'resume', error='unrecorded final model call')

    # 3. A deterministic authorization rejection on max_calls=1 (HTTP 401 -> exit 41)
    #    must NOT strand the journal: after fixing credentials, a follow-up prompt succeeds.
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(41)
''')
    with server(root) as p:
        call(p, 'start', dict(prompt='Try with bad key', max_calls=1))
        rejected = stopped(p, 'failed')
        assert rejected['stop_reason'] == 'authorization' and 'unrecorded' not in rejected['failure'], rejected
    # Simulate correcting credentials and sending a follow-up prompt.
    setup_script = root / 'responses'
    setup_script.write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='r2', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    setup_script.chmod(0o700)
    with server(root) as p:
        call(p, 'prompt', dict(prompt='Retry after auth fix', cursor=rejected['cursor']))
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer']

    # 3b. In-budget HTTP 401 (max_calls=2) must resume directly without --retry-uncertain once fixed.
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(41)
''')
    with server(root) as p:
        call(p, 'start', dict(prompt='Try with bad key in budget', max_calls=2))
        rejected_in_budget = stopped(p, 'failed')
        assert rejected_in_budget['stop_reason'] == 'authorization', rejected_in_budget
    setup_script.write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='r3', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    setup_script.chmod(0o700)
    with server(root) as p:
        reopened = call(p, 'status')
        assert reopened['state'] == 'ready' and reopened['stop_reason'] == 'authorization', reopened
        call(p, 'resume')
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer'] and done['attempts'] == 2
    sp.run([BIN, 'verify', root / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # 3c. HTTP 5xx server/gateway errors (exit 49 -> provider_error) on max_calls=1 must remain
    #     uncertain and block silent continuation (unlike 401 authorization).
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(49)
''')
    with server(root) as p:
        call(p, 'start', dict(prompt='Hit 500/504 on final call', max_calls=1))
        server_err = stopped(p, 'failed')
        assert server_err['stop_reason'] == 'provider_error', server_err
    with server(root) as p:
        reopened = call(p, 'status')
        assert reopened['state'] == 'failed' and 'unrecorded final model call' in reopened['failure'], reopened
        call(p, 'prompt', dict(prompt='Ignore 5xx uncertainty', cursor=reopened['cursor']), error='finish')
        call(p, 'resume', error='unrecorded final model call')

    # 3d. Legacy `Stopped { reason: "request_rejected" }` (which previously included 408/5xx)
    #     must remain uncertain for BOTH in-budget and final-call journals.
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(43)
''')
    with server(root) as p:
        call(p, 'start', dict(prompt='Legacy in-budget request_rejected', max_calls=2))
        stopped(p, 'failed')
    rows = [json.loads(line) for line in (root / 'journal.jsonl').read_bytes().splitlines()]
    rows[-1]['event']['Code']['0']['Stopped']['reason'] = 'request_rejected'
    (root / 'journal.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    with server(root) as p:
        legacy_in = call(p, 'status')
        assert legacy_in['state'] == 'unknown' and legacy_in['stop_reason'] == 'request_rejected', legacy_in
        call(p, 'resume', error='retry')

    (root / 'journal.jsonl').unlink()
    with server(root) as p:
        call(p, 'start', dict(prompt='Legacy final-call request_rejected', max_calls=1))
        stopped(p, 'failed')
    rows = [json.loads(line) for line in (root / 'journal.jsonl').read_bytes().splitlines()]
    rows[-1]['event']['Code']['0']['Stopped']['reason'] = 'request_rejected'
    (root / 'journal.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    with server(root) as p:
        legacy_fin = call(p, 'status')
        assert legacy_fin['state'] == 'failed' and 'unrecorded final model call' in legacy_fin['failure'], legacy_fin
        call(p, 'prompt', dict(prompt='Ignore legacy 5xx', cursor=legacy_fin['cursor']), error='finish')
        call(p, 'resume', error='unrecorded final model call')

    # 3e. Research CLI 401 records per-attempt Rejected, allowing ordinary resume without --retry-uncertain.
    research_dir = root / 'research'
    research_dir.mkdir()
    spec = research_dir / 'spec.json'
    spec.write_text(json.dumps(dict(goal='Compare arms', tasks=['Check arm A'], evidence='A: 9/10', max_attempts=4)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(41)
''')
    (root / 'responses').chmod(0o700)
    r_env = dict(PATH=str(root), HOME=str(root))
    first_res = sp.run([FIXTURE, 'run', spec], cwd=research_dir, env=r_env, capture_output=True, text=True)
    assert first_res.returncode != 0 and 'authorization' in first_res.stderr, first_res.stderr
    r_journal = next(research_dir.glob('euler-*.jsonl'))
    assert b'"Rejected"' in r_journal.read_bytes()
    # Fix credentials and run ordinary `resume` (no --retry-uncertain).
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Arm A leads', basis='9/10 conversions', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rr1', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    resumed_res = sp.run([FIXTURE, 'resume', r_journal], cwd=research_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Arm A leads' in resumed_res.stdout, resumed_res.stdout
    sp.run([BIN, 'verify', r_journal], env={'PATH': ''}, capture_output=True, check=True)

    # 3f. Early refusal delta (before response.completed) stays uncertain in BOTH budget positions,
    #     whereas a completed refusal with recorded usage settles consistently in BOTH positions.
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.refusal.delta')))
''')
    (root / 'responses').chmod(0o700)
    with server(root) as p:
        call(p, 'start', dict(prompt='Early refusal in budget', max_calls=2))
        stopped(p, 'unknown')
    with server(root) as p:
        assert call(p, 'status')['stop_reason'] == 'stream_error'
        call(p, 'resume', error='retry')

    (root / 'journal.jsonl').unlink()
    with server(root) as p:
        call(p, 'start', dict(prompt='Early refusal final call', max_calls=1))
        stopped(p, 'failed')
    with server(root) as p:
        st = call(p, 'status')
        assert st['stop_reason'] == 'stream_error' and 'unrecorded final model call' in st['failure'], st
        call(p, 'prompt', dict(prompt='Ignore early refusal', cursor=st['cursor']), error='finish')

    # Completed refusal stream (response.refusal.delta followed by response.completed with usage in the SAME stream)
    # settles cleanly and allows a rephrased follow-up prompt on BOTH max_calls=1 AND in-budget max_calls=20.
    refusal_msg = dict(id='m', type='message', status='completed', role='assistant',
                       content=[dict(type='refusal', refusal='policy')])
    for refusal_budget in (1, 20):
        (root / 'journal.jsonl').unlink()
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.refusal.delta')))
print(json.dumps(dict(type='response.completed', response=dict(id='rr_ref', status='completed',
      model=sys.argv[2], output=[{refusal_msg!r}], usage=dict(input_tokens=5, output_tokens=2)))))
''')
        (root / 'responses').chmod(0o700)
        with server(root) as p:
            call(p, 'start', dict(prompt='Settled refusal', max_calls=refusal_budget))
            st = stopped(p, 'failed')
            assert st['stop_reason'] == 'refused' and 'unrecorded' not in (st.get('failure') or ''), st
        setup_script.write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='r_after_ref', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
        setup_script.chmod(0o700)
        with server(root) as p:
            call(p, 'prompt', dict(prompt='Rephrased after refusal', cursor=st['cursor']))
            assert stopped(p, 'complete')['answer'] == DONE['answer']

    # 3g. Settled research answers failing finish() OR record() (invalid JSON, unseen citation, oversized finding)
    #     record Rejected(invalid_answer, usage) and automatically retry in-budget in a single headless run.
    for case_idx, bad_payload in enumerate([
        'not-valid-json',
        json.dumps(dict(kind='conclusion', claim='Bad cite', basis='Unseen ref', refs=[99])),
        json.dumps(dict(kind='conclusion', claim='x' * 600, basis='y' * 600, refs=[2])),
    ]):
        bad_ans_dir = root / f'research_bad_ans_{case_idx}'
        bad_ans_dir.mkdir()
        bad_spec = bad_ans_dir / 'spec.json'
        bad_spec.write_text(json.dumps(dict(goal='Compare arms', tasks=['Check arm A'], evidence='A: 9/10', max_attempts=4)))
        attempt_counter = bad_ans_dir / 'attempts'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys
ctx = json.loads(sys.stdin.read())
p = pathlib.Path({str(attempt_counter)!r})
n = int(p.read_text()) if p.exists() else 0
p.write_text(str(n + 1))
if n == 0:
    text = {bad_payload!r}
else:
    refs = [item['id'] for item in ctx['evidence']]
    text = json.dumps(dict(kind='conclusion', claim='Arm A leads', basis='9/10 conversions', refs=refs))
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=text)])
print(json.dumps(dict(type='response.completed', response=dict(id=f'rb{{n}}', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=5, output_tokens=2)))))
''')
        (root / 'responses').chmod(0o700)
        auto_run = sp.run([FIXTURE, 'run', bad_spec], cwd=bad_ans_dir, env=r_env, capture_output=True, text=True, check=True)
        assert 'Arm A leads' in auto_run.stdout, auto_run.stdout
        bad_journal = next(bad_ans_dir.glob('euler-*.jsonl'))
        raw_j = bad_journal.read_bytes()
        assert b'"invalid_answer"' in raw_j and b'"Decide"' in raw_j, raw_j
        rej_ev = next(json.loads(line)['event']['Rejected'] for line in raw_j.splitlines() if b'"Rejected"' in line)
        assert rej_ev['usage']['input_tokens'] == 5 and rej_ev['usage']['output_tokens'] == 2, rej_ev
        ver_out = sp.run([BIN, 'verify', bad_journal], env={'PATH': ''}, capture_output=True, text=True, check=True).stdout
        assert '1 rejected, 0 without a recorded result' in ver_out, ver_out

    # 3g-concurrent. With 2 concurrent workers and tight max_attempts=4, a malformed answer from worker 1
    # auto-retries in-budget while delayed worker 2 settles concurrently, completing in one headless run!
    conc_dir = root / 'research_conc_drain'
    conc_dir.mkdir()
    conc_spec = conc_dir / 'spec.json'
    conc_spec.write_text(json.dumps(dict(goal='Compare', tasks=['Bad first', 'Delayed ok'], evidence='Data', concurrency=2, max_attempts=4)))
    conc_flag = conc_dir / 'failed_once'
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
ctx = json.loads(sys.stdin.read())
flag = pathlib.Path({str(conc_flag)!r})
if ctx['task'] == 'Bad first' and not flag.exists():
    flag.write_text('1')
    text = 'not-json'
elif ctx['task'] == 'Delayed ok':
    time.sleep(0.15)
    refs = [item['id'] for item in ctx['evidence']]
    text = json.dumps(dict(kind='conclusion', claim='Sibling settled', basis='Valid', refs=refs))
else:
    refs = [item['id'] for item in ctx['evidence']]
    text = json.dumps(dict(kind='conclusion', claim='Recovered', basis='All cited', refs=refs))
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=text)])
print(json.dumps(dict(type='response.completed', response=dict(id='rc_d', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=6, output_tokens=2)))))
''')
    (root / 'responses').chmod(0o700)
    conc_ok = sp.run([FIXTURE, 'run', conc_spec], cwd=conc_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Recovered' in conc_ok.stdout, conc_ok.stdout
    conc_journal = next(conc_dir.glob('euler-*.jsonl'))
    conc_raw = conc_journal.read_bytes()
    assert b'"Rejected"' in conc_raw and b'Sibling settled' in conc_raw, conc_raw
    sp.run([BIN, 'verify', conc_journal], env={'PATH': ''}, capture_output=True, check=True)

    # 3g-refusal. Completed refusal in research (including refusal.done + empty final message)
    # records Rejected("refused", usage) and stops after exactly 1 attempt (no retry loop).
    for r_idx, ref_output in enumerate([
        [dict(id='m', type='message', status='completed', role='assistant',
              content=[dict(type='refusal', refusal='cannot answer')])],
        [dict(id='m', type='message', status='completed', role='assistant',
              content=[dict(type='output_text', text='')])],
    ]):
        ref_dir = root / f'research_refusal_{r_idx}'
        ref_dir.mkdir()
        ref_spec = ref_dir / 'spec.json'
        ref_spec.write_text(json.dumps(dict(goal='Check', tasks=['Refused task'], evidence='Data', max_attempts=6)))
        ref_count = ref_dir / 'ref_calls'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys
sys.stdin.read()
p = pathlib.Path({str(ref_count)!r})
p.write_text(str((int(p.read_text()) if p.exists() else 0) + 1))
print(json.dumps(dict(type='response.refusal.done')))
print(json.dumps(dict(type='response.completed', response=dict(id='rr_ref2', status='completed',
      model=sys.argv[2], output={ref_output!r}, usage=dict(input_tokens=7, output_tokens=3)))))
''')
        (root / 'responses').chmod(0o700)
        ref_run = sp.run([FIXTURE, 'run', ref_spec], cwd=ref_dir, env=r_env, capture_output=True, text=True)
        assert ref_run.returncode != 0 and 'refused' in ref_run.stderr, ref_run
        assert int(ref_count.read_text()) == 1, 'research refusal must not auto-retry'
        ref_journal = next(ref_dir.glob('euler-*.jsonl'))
        ref_rej = next(json.loads(line)['event']['Rejected'] for line in ref_journal.read_bytes().splitlines() if b'"Rejected"' in line)
        assert ref_rej['reason'] == 'refused' and ref_rej['usage']['input_tokens'] == 7, ref_rej

    # 3g-5xx-drain. Concurrent 2-worker run (max_attempts=4) where worker 1 hits HTTP 5xx (exit 49)
    # must drain delayed healthy sibling before failing so `resume --retry-uncertain` succeeds in budget!
    c5_dir = root / 'research_5xx_drain'
    c5_dir.mkdir()
    c5_spec = c5_dir / 'spec.json'
    c5_spec.write_text(json.dumps(dict(goal='Compare', tasks=['Fail 5xx', 'Delayed sibling'], evidence='Data', concurrency=2, max_attempts=4)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys, time
ctx = json.loads(sys.stdin.read())
if ctx['task'] == 'Fail 5xx':
    sys.exit(49)
time.sleep(0.15)
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Healthy sibling saved', basis='Valid', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='r5ok', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    c5_first = sp.run([FIXTURE, 'run', c5_spec], cwd=c5_dir, env=r_env, capture_output=True, text=True)
    assert c5_first.returncode != 0
    c5_journal = next(c5_dir.glob('euler-*.jsonl'))
    c5_raw = c5_journal.read_bytes()
    assert b'Healthy sibling saved' in c5_raw and b'"Rejected"' not in c5_raw, c5_raw
    # Ordinary resume must still demand --retry-uncertain because worker 1's 5xx is uncertain.
    c5_no_retry = sp.run([FIXTURE, 'resume', c5_journal], cwd=c5_dir, env=r_env, capture_output=True, text=True)
    assert c5_no_retry.returncode != 0 and '--retry-uncertain' in c5_no_retry.stderr, c5_no_retry
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Finished after 5xx', basis='All cited', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='r5fin', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    c5_resumed = sp.run([FIXTURE, 'resume', c5_journal, '--retry-uncertain'], cwd=c5_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Finished after 5xx' in c5_resumed.stdout, c5_resumed.stdout
    sp.run([BIN, 'verify', c5_journal], env={'PATH': ''}, capture_output=True, check=True)

    # 3g-stream-usage. Research response.completed with usage followed by trailing malformed JSON
    # must preserve known billing usage in Rejected("stream_error", usage) while keeping --retry-uncertain.
    su_dir = root / 'research_stream_usage'
    su_dir.mkdir()
    su_spec = su_dir / 'spec.json'
    su_spec.write_text(json.dumps(dict(goal='Check', tasks=['Stream fail'], evidence='Data', max_attempts=4)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text='{{"kind":"conclusion","claim":"c","basis":"b","refs":[2]}}')])
print(json.dumps(dict(type='response.completed', response=dict(id='rsu', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=19, output_tokens=6)))))
print('{{}}')
''')
    (root / 'responses').chmod(0o700)
    su_first = sp.run([FIXTURE, 'run', su_spec], cwd=su_dir, env=r_env, capture_output=True, text=True)
    assert su_first.returncode != 0
    su_journal = next(su_dir.glob('euler-*.jsonl'))
    su_rej = next(json.loads(line)['event']['Rejected'] for line in su_journal.read_bytes().splitlines() if b'"Rejected"' in line)
    assert su_rej['reason'] == 'stream_error' and su_rej['usage']['input_tokens'] == 19 and su_rej['usage']['output_tokens'] == 6, su_rej
    # Must still demand --retry-uncertain on resume.
    su_no_retry = sp.run([FIXTURE, 'resume', su_journal], cwd=su_dir, env=r_env, capture_output=True, text=True)
    assert su_no_retry.returncode != 0 and '--retry-uncertain' in su_no_retry.stderr, su_no_retry
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Recovered stream', basis='Valid', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rsu2', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    su_ok = sp.run([FIXTURE, 'resume', su_journal, '--retry-uncertain'], cwd=su_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Recovered stream' in su_ok.stdout
    su_ver = sp.run([BIN, 'verify', su_journal], env={'PATH': ''}, capture_output=True, text=True, check=True).stdout
    assert '1 rejected, 0 without a recorded result' in su_ver, su_ver

    # 3g-crash-usage. Worker emitting response.completed with usage and then exiting 1 must preserve
    # known billing usage in Rejected("stream_error", usage), abort blocked siblings fail-fast, and require --retry-uncertain.
    cu_dir = root / 'research_crash_usage'
    cu_dir.mkdir()
    cu_spec = cu_dir / 'spec.json'
    cu_spec.write_text(json.dumps(dict(goal='Check', tasks=['Crash', 'Slow'], evidence='Data', concurrency=2, max_attempts=6)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys, time
ctx = json.loads(sys.stdin.read())
if ctx['task'] == 'Slow':
    time.sleep(30)
    sys.exit(0)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text='{{"kind":"conclusion","claim":"c","basis":"b","refs":[2]}}')])
print(json.dumps(dict(type='response.completed', response=dict(id='rcu', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=23, output_tokens=7)))), flush=True)
sys.exit(1)
''')
    (root / 'responses').chmod(0o700)
    cu_first = sp.run([FIXTURE, 'run', cu_spec], cwd=cu_dir, env=r_env, capture_output=True, text=True, timeout=10)
    assert cu_first.returncode != 0
    cu_journal = next(cu_dir.glob('euler-*.jsonl'))
    cu_rej = next(json.loads(line)['event']['Rejected'] for line in cu_journal.read_bytes().splitlines() if b'"Rejected"' in line)
    assert cu_rej['reason'] == 'stream_error' and cu_rej['usage']['input_tokens'] == 23 and cu_rej['usage']['output_tokens'] == 7, cu_rej
    cu_no_retry = sp.run([FIXTURE, 'resume', cu_journal], cwd=cu_dir, env=r_env, capture_output=True, text=True)
    assert cu_no_retry.returncode != 0 and '--retry-uncertain' in cu_no_retry.stderr, cu_no_retry
    # Replay must reject both a second Rejected and a Decide referencing the same failed attempt.
    cu_lines = cu_journal.read_bytes().splitlines()
    bad_rej = cu_dir / 'bad_rej.jsonl'
    bad_rej.write_bytes(b'\n'.join(cu_lines) + b'\n' + json.dumps(dict(
        id=len(cu_lines) + 1, event=dict(Rejected=dict(call_id=cu_rej['call_id'], attempt=cu_rej['attempt'], reason='authorization'))
    )).encode() + b'\n')
    assert sp.run([BIN, 'verify', bad_rej], env={'PATH': ''}, capture_output=True).returncode != 0
    bad_dec = cu_dir / 'bad_dec.jsonl'
    bad_dec.write_bytes(b'\n'.join(cu_lines) + b'\n' + json.dumps(dict(
        id=len(cu_lines) + 1,
        event=dict(Decide={'0': dict(call_id=cu_rej['call_id'], kind='conclusion', claim='c', basis='b', refs=[2], terminal=True)}),
        trace=dict(attempt=cu_rej['attempt']),
    )).encode() + b'\n')
    assert sp.run([BIN, 'verify', bad_dec], env={'PATH': ''}, capture_output=True).returncode != 0

    # 3g-sibling-usage. Concurrency=2: Worker A flushes response.completed with usage and sleeps,
    # while Worker B exits 1 -> Worker A's settled usage survives sibling abort, shutdown is prompt,
    # and resume still requires --retry-uncertain.
    sib_dir = root / 'research_sibling_usage'
    sib_dir.mkdir()
    sib_spec = sib_dir / 'spec.json'
    sib_spec.write_text(json.dumps(dict(goal='Check', tasks=['SettledSlow', 'Crash'], evidence='Data', concurrency=2, max_attempts=6)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys, time
ctx = json.loads(sys.stdin.read())
if ctx['task'] == 'SettledSlow':
    msg = dict(id='m', type='message', status='completed', role='assistant',
               content=[dict(type='output_text', text='{{"kind":"conclusion","claim":"c","basis":"b","refs":[2]}}')])
    print(json.dumps(dict(type='response.completed', response=dict(id='rsib', status='completed',
          model=sys.argv[2], output=[msg], usage=dict(input_tokens=31, output_tokens=9)))), flush=True)
    time.sleep(30)
    sys.exit(0)
time.sleep(0.25)
sys.exit(1)
''')
    (root / 'responses').chmod(0o700)
    sib_first = sp.run([FIXTURE, 'run', sib_spec], cwd=sib_dir, env=r_env, capture_output=True, text=True, timeout=10)
    assert sib_first.returncode != 0
    sib_journal = next(sib_dir.glob('euler-*.jsonl'))
    sib_rejs = [json.loads(line)['event']['Rejected'] for line in sib_journal.read_bytes().splitlines() if b'"Rejected"' in line]
    assert any(r['reason'] == 'stream_error' and r['usage']['input_tokens'] == 31 and r['usage']['output_tokens'] == 9 for r in sib_rejs), sib_rejs
    sib_no_retry = sp.run([FIXTURE, 'resume', sib_journal], cwd=sib_dir, env=r_env, capture_output=True, text=True)
    assert sib_no_retry.returncode != 0 and '--retry-uncertain' in sib_no_retry.stderr, sib_no_retry

    # Also check research RPC cancel preserves settled usage AND returns up-to-date cursor/retry_token.
    rpc_journal = sib_dir / 'rpc_cancel.jsonl'
    rpc_proc = sp.Popen([FIXTURE, 'rpc', rpc_journal, '--live'], cwd=sib_dir, env=r_env,
                        stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, text=True)
    try:
        def rcall(rid, method, params=None):
            req = dict(jsonrpc='2.0', id=rid, method=method)
            if params is not None:
                req['params'] = params
            rpc_proc.stdin.write(json.dumps(req) + '\n')
            rpc_proc.stdin.flush()
            return json.loads(rpc_proc.stdout.readline())['result']
        rcall(1, 'start', dict(goal='Cancel check', tasks=['SettledSlow'], evidence='Data', max_attempts=4))
        time.sleep(0.25)
        cancelled = rcall(2, 'cancel')
        assert cancelled['retry_token'], cancelled
        cancel_rejs = [json.loads(line)['event']['Rejected'] for line in rpc_journal.read_bytes().splitlines() if b'"Rejected"' in line]
        assert any(r['reason'] == 'stream_error' and r['usage']['input_tokens'] == 31 and r['usage']['output_tokens'] == 9 for r in cancel_rejs), cancel_rejs
        assert cancelled['cursor'] == len(rpc_journal.read_bytes().splitlines()), cancelled
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Done after cancel', basis='Checked', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rcan', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
        (root / 'responses').chmod(0o700)
        rcall(3, 'resume', dict(retry_token=cancelled['retry_token']))
        for _ in range(100):
            st = rcall(4, 'status')
            if not st['running']:
                break
            time.sleep(0.05)
        assert st['outcome'] is not None, st
    finally:
        rpc_proc.stdin.close()
        rpc_proc.wait(timeout=5)

    # 3g-preflight. Definitive preflight failures (exit 48 and spawn failure) allow ordinary resume
    # when budget remains and follow-up prompt on max_calls=1 without uncertain-charge consent,
    # while legacy validation_error / worker_exit remain uncertain.
    for mode_name, make_fail in (
        ('exit48', lambda p: (p.write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.exit(48)\n'), p.chmod(0o700))),
        ('spawn', lambda p: (p.write_text('not-exec\n'), p.chmod(0o600))),
    ):
        for budget_limit in (3, 1):
            (root / 'journal.jsonl').unlink()
            make_fail(root / 'responses')
            with server(root) as p:
                call(p, 'start', dict(prompt=f'Preflight {mode_name} {budget_limit}', max_calls=budget_limit))
                st = stopped(p, 'failed')
                assert st['stop_reason'] == 'preflight_error', (mode_name, budget_limit, st)
            (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rpf', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
            (root / 'responses').chmod(0o700)
            with server(root) as p:
                if budget_limit > 1:
                    call(p, 'resume')
                else:
                    st = call(p, 'status')
                    call(p, 'prompt', dict(prompt='Continue after preflight', cursor=st['cursor']))
                done = stopped(p, 'complete')
                assert done['answer'] == DONE['answer']
    # Research preflight exit 48 recovers via ordinary resume (no --retry-uncertain).
    pf_dir = root / 'research_preflight'
    pf_dir.mkdir()
    pf_spec = pf_dir / 'spec.json'
    pf_spec.write_text(json.dumps(dict(goal='Preflight', tasks=['A'], evidence='Data', max_attempts=4)))
    (root / 'responses').write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.exit(48)\n')
    (root / 'responses').chmod(0o700)
    pf_first = sp.run([FIXTURE, 'run', pf_spec], cwd=pf_dir, env=r_env, capture_output=True, text=True)
    assert pf_first.returncode != 0
    pf_journal = next(pf_dir.glob('euler-*.jsonl'))
    pf_rej = next(json.loads(line)['event']['Rejected'] for line in pf_journal.read_bytes().splitlines() if b'"Rejected"' in line)
    assert pf_rej['reason'] == 'preflight_error' and pf_rej.get('usage') is None, pf_rej
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Preflight ok', basis='Checked', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rpf2', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    pf_ok = sp.run([FIXTURE, 'resume', pf_journal], cwd=pf_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Preflight ok' in pf_ok.stdout

    # 3g-cancel-persist-fault. If persisting settled usage fails during research RPC cancel (EFBIG via RLIMIT_FSIZE),
    # the RPC server must terminate non-zero without acknowledging cancel or continuing with divergent state.
    fault_journal = sib_dir / 'rpc_cancel_fault.jsonl'
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text='{{"kind":"conclusion","claim":"c","basis":"b","refs":[2]}}')])
print(json.dumps(dict(type='response.completed', response=dict(id='rflt', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=31, output_tokens=9)))), flush=True)
pathlib.Path({str(sib_dir / 'fault_flushed')!r}).write_text('1')
time.sleep(30)
''')
    (root / 'responses').chmod(0o700)
    fault_proc = sp.Popen(
        [FIXTURE, 'rpc', fault_journal, '--live'], cwd=sib_dir, env=r_env,
        stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, text=True,
        preexec_fn=lambda: signal.signal(signal.SIGXFSZ, signal.SIG_IGN),
    )
    try:
        fault_proc.stdin.write(json.dumps(dict(jsonrpc='2.0', id=1, method='start',
            params=dict(goal='Fault check', tasks=['A'], evidence='Data', max_attempts=4))) + '\n')
        fault_proc.stdin.flush()
        assert 'result' in json.loads(fault_proc.stdout.readline())
        until(lambda: (sib_dir / 'fault_flushed').exists())
        cur_size = fault_journal.stat().st_size
        resource.prlimit(fault_proc.pid, resource.RLIMIT_FSIZE, (cur_size + 5, cur_size + 5))
        fault_proc.stdin.write(json.dumps(dict(jsonrpc='2.0', id=2, method='cancel')) + '\n')
        fault_proc.stdin.flush()
        reply_line = fault_proc.stdout.readline()
        assert reply_line == '', f'must not acknowledge cancel on persist failure: {reply_line!r}'
        rc = fault_proc.wait(timeout=5)
        assert rc != 0, f'expected non-zero exit on persist failure, got {rc}'
    finally:
        if fault_proc.poll() is None:
            fault_proc.kill()
            fault_proc.wait(timeout=5)

    # 3g-concurrent-preflight. At concurrency=2 with max_attempts=4, if worker 1 spawns cleanly and worker 2
    # fails to spawn (EMFILE via RLIMIT_NOFILE), worker 1 must drain and complete instead of being stranded,
    # worker 2 must record Rejected(preflight_error), and ordinary resume must finish within max_attempts=4.
    cp_dir = root / 'research_conc_preflight'
    cp_dir.mkdir()
    cp_spec = cp_dir / 'spec.json'
    cp_spec.write_text(json.dumps(dict(goal='Two tasks', tasks=['First', 'Second'], evidence='Data', concurrency=2, max_attempts=4)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim=f"Done {{ctx['task']}}", basis='Checked', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rcp', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    cp_journal = None
    for nofile in range(8, 22):
        for old in cp_dir.glob('euler-*.jsonl'):
            old.unlink()
        res = sp.run(
            [FIXTURE, 'run', cp_spec], cwd=cp_dir, env=r_env, capture_output=True, text=True,
            preexec_fn=lambda n=nofile: resource.setrlimit(resource.RLIMIT_NOFILE, (n, n)),
        )
        journals = list(cp_dir.glob('euler-*.jsonl'))
        if res.returncode != 0 and 'cannot start provider worker' in res.stderr and journals:
            rows = [json.loads(line) for line in journals[0].read_bytes().splitlines()]
            decides = [r for r in rows if 'Decide' in r['event']]
            rejs = [r['event']['Rejected'] for r in rows if 'Rejected' in r['event']]
            if len(decides) == 1 and any(r['reason'] == 'preflight_error' for r in rejs):
                cp_journal = journals[0]
                break
    assert cp_journal is not None, 'expected worker 1 to drain while worker 2 fails spawn with preflight_error'
    # Ordinary resume (no --retry-uncertain) must finish worker 2 + synthesis within max_attempts=4!
    cp_ok = sp.run([FIXTURE, 'resume', cp_journal], cwd=cp_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Done' in cp_ok.stdout
    sp.run([BIN, 'verify', cp_journal], env={'PATH': ''}, capture_output=True, check=True)

    # 3g-coding-buffered-cancel. Coding RPC cancel arriving while response.completed (with usage and an edit
    # proposal) is buffered in the worker pipe and NOT yet consumed must drain and persist usage in
    # Stopped(cancelled, usage), keep state=unknown, never execute the edit, and require retry consent.
    (root / 'journal.jsonl').unlink()
    (root / 'work' / 'calc.py').write_text('def add(a, b):\n    return a-b\n')
    started_flag = root / 'code_buf_started'
    emit_flag = root / 'code_buf_emit'
    flushed_flag = root / 'code_buf_flushed'
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
sys.stdin.read()
pathlib.Path({str(started_flag)!r}).write_text('1')
while not pathlib.Path({str(emit_flag)!r}).exists():
    time.sleep(0.02)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({EDIT!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rcbuf', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=41, output_tokens=13)))), flush=True)
pathlib.Path({str(flushed_flag)!r}).write_text('1')
time.sleep(30)
''')
    (root / 'responses').chmod(0o700)
    with server(root) as p:
        call(p, 'start', dict(prompt='Buffered cancel test', max_calls=3))
        until(lambda: started_flag.exists())
        # Pause the supervisor process so the completion frame is guaranteed buffered and unread when cancel arrives.
        p.send_signal(signal.SIGSTOP)
        try:
            emit_flag.write_text('1')
            until(lambda: flushed_flag.exists())
            p.stdin.write((json.dumps(dict(jsonrpc='2.0', id=99, method='cancel')) + '\n').encode())
            p.stdin.flush()
        finally:
            p.send_signal(signal.SIGCONT)
        cancelled = json.loads(p.stdout.readline())['result']
        assert cancelled['state'] == 'unknown' and cancelled['stop_reason'] == 'cancelled', cancelled
    assert (root / 'work' / 'calc.py').read_text() == 'def add(a, b):\n    return a-b\n'
    last_ev = json.loads((root / 'journal.jsonl').read_bytes().splitlines()[-1])['event']['Code']['0']['Stopped']
    assert last_ev['reason'] == 'cancelled' and last_ev['usage']['input_tokens'] == 41 and last_ev['usage']['output_tokens'] == 13, last_ev
    with server(root) as p:
        call(p, 'resume', error='retry')

    # 3g-coding-status-poll-validation. Polling `status` while response.completed (with an edit proposal)
    # AND an invalid trailing frame are buffered in the worker pipe must NOT swallow the stream error
    # or allow the edit to execute.
    (root / 'journal.jsonl').unlink()
    (root / 'work' / 'calc.py').write_text('def add(a, b):\n    return a-b\n')
    st_started = root / 'code_st_started'
    st_emit = root / 'code_st_emit'
    st_flushed = root / 'code_st_flushed'
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
sys.stdin.read()
pathlib.Path({str(st_started)!r}).write_text('1')
while not pathlib.Path({str(st_emit)!r}).exists():
    time.sleep(0.02)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({EDIT!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rcst', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=15, output_tokens=4)))), flush=True)
print(json.dumps(dict(type='keepalive', item_id='m', output_index=0)), flush=True)
pathlib.Path({str(st_flushed)!r}).write_text('1')
''')
    (root / 'responses').chmod(0o700)
    with server(root) as p:
        call(p, 'start', dict(prompt='Status poll must not bypass validation', max_calls=3))
        until(lambda: st_started.exists())
        p.send_signal(signal.SIGSTOP)
        try:
            st_emit.write_text('1')
            until(lambda: st_flushed.exists())
            p.stdin.write((json.dumps(dict(jsonrpc='2.0', id=101, method='status')) + '\n').encode())
            p.stdin.flush()
        finally:
            p.send_signal(signal.SIGCONT)
        poll_reply = json.loads(p.stdout.readline())['result']
        assert poll_reply['state'] in ('running', 'unknown'), poll_reply
        bad = stopped(p, 'unknown')
        assert bad['stop_reason'] == 'validation_error', bad
    assert (root / 'work' / 'calc.py').read_text() == 'def add(a, b):\n    return a-b\n'
    last_bad = json.loads((root / 'journal.jsonl').read_bytes().splitlines()[-1])['event']['Code']['0']['Stopped']
    assert last_bad['reason'] == 'validation_error' and last_bad['usage']['input_tokens'] == 15, last_bad

    # 3g-pipelined-cancel-resume. Research RPC: when worker 1 has failed (setting `deferred`) while
    # worker 2 is still draining, pipelining `cancel` and `resume` in a single stdin write must clear
    # `deferred` and finish cleanly instead of wedging.
    pipe_journal = sib_dir / 'rpc_pipelined_cancel_resume.jsonl'
    w1_failed = sib_dir / 'pipe_w1_failed'
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
ctx = json.loads(sys.stdin.read())
if ctx['task'] == 'FailOne':
    pathlib.Path({str(w1_failed)!r}).write_text('1')
    sys.exit(41)
time.sleep(30)
''')
    (root / 'responses').chmod(0o700)
    pipe_proc = sp.Popen([FIXTURE, 'rpc', pipe_journal, '--live'], cwd=sib_dir, env=r_env,
                         stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        pipe_proc.stdin.write((json.dumps(dict(jsonrpc='2.0', id=1, method='start',
            params=dict(goal='Pipelined cancel+resume', tasks=['FailOne', 'SlowTwo'], evidence='Data', concurrency=2, max_attempts=6))) + '\n').encode())
        pipe_proc.stdin.flush()
        assert 'result' in json.loads(pipe_proc.stdout.readline())
        # Wait until worker 1's Rejected(authorization) is persisted (meaning `deferred` is now set while worker 2 runs).
        until(lambda: b'"Rejected"' in pipe_journal.read_bytes())
        rows = [json.loads(line) for line in pipe_journal.read_bytes().splitlines()]
        run_key = rows[0]['event']['Submit']['0']['key']
        token = f'{run_key}:{len(rows)}'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim=f"Recovered {{ctx['task']}}", basis='Checked', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rpipe', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
        (root / 'responses').chmod(0o700)
        # Pipeline cancel + resume in a single OS write so both are processed in one stdin chunk.
        payload = (
            json.dumps(dict(jsonrpc='2.0', id=2, method='cancel')) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=3, method='resume', params=dict(retry_token=token))) + '\n'
        ).encode()
        os.write(pipe_proc.stdin.fileno(), payload)
        r_cancel = json.loads(pipe_proc.stdout.readline())['result']
        r_resume = json.loads(pipe_proc.stdout.readline())['result']
        assert not r_cancel['running'] and r_resume['running'], (r_cancel, r_resume)
        for _ in range(100):
            pipe_proc.stdin.write((json.dumps(dict(jsonrpc='2.0', id=4, method='status')) + '\n').encode())
            pipe_proc.stdin.flush()
            st = json.loads(pipe_proc.stdout.readline())['result']
            if not st['running']:
                break
            time.sleep(0.05)
        assert st['outcome'] is not None, st
    finally:
        pipe_proc.stdin.close()
        pipe_proc.wait(timeout=5)

    # 3g-transport-failure-usage. RPC stdout EPIPE and framing (>1 MiB) errors must preserve
    # already-buffered settled usage for BOTH coding and research workers before aborting children.
    for transport_kind in ('epipe', 'oversized'):
        # Coding worker settled + sleeping -> transport error preserves Stopped(interrupted, usage).
        (root / 'journal.jsonl').unlink()
        tf_flushed = root / f'tf_code_{transport_kind}'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rtf1', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=51, output_tokens=17)))), flush=True)
pathlib.Path({str(tf_flushed)!r}).write_text('1')
time.sleep(30)
''')
        (root / 'responses').chmod(0o700)
        p = sp.Popen([FIXTURE, 'rpc', root / 'journal.jsonl', '--code'], cwd=root / 'work',
                     env=dict(PATH=str(root), HOME=str(root)), stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        try:
            p.stdin.write((json.dumps(dict(jsonrpc='2.0', id=1, method='start', params=dict(prompt='Transport check', max_calls=3))) + '\n').encode())
            p.stdin.flush()
            assert 'result' in json.loads(p.stdout.readline())
            until(lambda: tf_flushed.exists())
            if transport_kind == 'epipe':
                p.stdout.close()
                p.stdin.write((json.dumps(dict(jsonrpc='2.0', id=2, method='status')) + '\n').encode())
                p.stdin.flush()
            else:
                p.stdin.write(b'x' * (1024 * 1024 + 5) + b'\n')
                p.stdin.flush()
            assert p.wait(timeout=5) != 0
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
        tf_ev = json.loads((root / 'journal.jsonl').read_bytes().splitlines()[-1])['event']['Code']['0']['Stopped']
        assert tf_ev['reason'] == 'interrupted' and tf_ev['usage']['input_tokens'] == 51 and tf_ev['usage']['output_tokens'] == 17, (transport_kind, tf_ev)

        # Research worker settled + sleeping -> transport error preserves Rejected(stream_error, usage).
        tf_rjournal = sib_dir / f'tf_res_{transport_kind}.jsonl'
        tf_rflushed = sib_dir / f'tf_res_flag_{transport_kind}'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text='{{"kind":"conclusion","claim":"c","basis":"b","refs":[2]}}')])
print(json.dumps(dict(type='response.completed', response=dict(id='rtf2', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=51, output_tokens=17)))), flush=True)
pathlib.Path({str(tf_rflushed)!r}).write_text('1')
time.sleep(30)
''')
        (root / 'responses').chmod(0o700)
        rp = sp.Popen([FIXTURE, 'rpc', tf_rjournal, '--live'], cwd=sib_dir, env=r_env,
                      stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        try:
            rp.stdin.write((json.dumps(dict(jsonrpc='2.0', id=1, method='start',
                params=dict(goal='Transport research', tasks=['A'], evidence='Data', max_attempts=4))) + '\n').encode())
            rp.stdin.flush()
            assert 'result' in json.loads(rp.stdout.readline())
            until(lambda: tf_rflushed.exists())
            if transport_kind == 'epipe':
                rp.stdout.close()
                rp.stdin.write((json.dumps(dict(jsonrpc='2.0', id=2, method='status')) + '\n').encode())
                rp.stdin.flush()
            else:
                rp.stdin.write(b'x' * (1024 * 1024 + 5) + b'\n')
                rp.stdin.flush()
            assert rp.wait(timeout=5) != 0
        finally:
            if rp.poll() is None:
                rp.kill()
                rp.wait(timeout=5)
        tf_rej = next(json.loads(line)['event']['Rejected'] for line in tf_rjournal.read_bytes().splitlines() if b'"Rejected"' in line)
        assert tf_rej['reason'] == 'stream_error' and tf_rej['usage']['input_tokens'] == 51 and tf_rej['usage']['output_tokens'] == 17, (transport_kind, tf_rej)

    # 3g-prelaunch-cancel. Pipelining `resume`+`cancel` (at final call) or `approve`+`cancel` in one stdin
    # chunk before launch must record `cancelled_before_launch` instead of stranding the journal or demanding
    # human workspace resolution.
    # (a) resume + cancel on max_calls=2 after definitive authorization rejection -> follow-up prompt succeeds.
    (root / 'journal.jsonl').unlink()
    (root / 'responses').write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.exit(41)\n')
    (root / 'responses').chmod(0o700)
    with server(root) as p:
        call(p, 'start', dict(prompt='Prelaunch resume+cancel', max_calls=2))
        st = stopped(p, 'failed')
        assert st['stop_reason'] == 'authorization'
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rplc', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
        (root / 'responses').chmod(0o700)
        piped = (
            json.dumps(dict(jsonrpc='2.0', id=11, method='resume')) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=12, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped)
        _ = json.loads(p.stdout.readline())
        c_st = json.loads(p.stdout.readline())['result']
        assert c_st['stop_reason'] == 'cancelled_before_launch' and c_st['state'] == 'failed', c_st
        assert c_st['failure'] == 'coding call budget exhausted', c_st
        call(p, 'prompt', dict(prompt='Follow up cleanly', cursor=c_st['cursor']))
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer']

    # (b) approve + cancel pipelined in one stdin chunk -> no workspace resolution needed, edit untouched, resume succeeds.
    #     Also verify replay and live RPC both reject `Resolved` after `Started -> Stopped(cancelled_before_launch)`,
    #     and ACP render_event closes the tool call cleanly on history replay.
    sub_b = root / 'prelaunch_ap'
    sub_b.mkdir()
    setup(sub_b, EDIT, DONE)
    with server(sub_b) as p:
        call(p, 'start', dict(prompt='Prelaunch approve+cancel', ask=True, max_calls=3))
        ap = stopped(p, 'approval')
        piped = (
            json.dumps(dict(jsonrpc='2.0', id=21, method='approve', params=dict(token=ap['token']))) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=22, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped)
        _ = json.loads(p.stdout.readline())
        c_ap = json.loads(p.stdout.readline())['result']
        assert c_ap['state'] == 'ready' and c_ap['stop_reason'] == 'cancelled_before_launch', c_ap
        assert (sub_b / 'work' / 'calc.py').read_text() == 'def add(a,b): return a-b\n'
        # Live resolve and replayed status must both reject Resolved even with the exact derived SHA-256 token.
        rows_b = [json.loads(line) for line in (sub_b / 'journal.jsonl').read_bytes().splitlines()]
        begin_b = rows_b[0]['event']['Code']['0']['Begin']
        last_b = rows_b[-1]['event']['Code']['0']
        real_tok = hashlib.sha256(
            f"{begin_b['key']}\n{begin_b['root']}\n{len(rows_b)}\n{json.dumps(last_b, separators=(',', ':'))}".encode()
        ).hexdigest()
        call(p, 'resolve', dict(token=real_tok, output='Should be rejected'), error='no matching uncertain action')
        tampered_b = sub_b / 'tampered_resolved.jsonl'
        tampered_b.write_text(''.join(json.dumps(r) + '\n' for r in rows_b) + json.dumps(dict(
            id=len(rows_b) + 1,
            event=dict(Code={'0': dict(Resolved=dict(token=real_tok, output='Forged resolution'))}),
        )) + '\n')
        bad_st = sp.run([BIN, 'status', tampered_b], env={'PATH': ''}, capture_output=True, text=True)
        assert bad_st.returncode != 0 and 'no matching uncertain action' in bad_st.stderr, bad_st
        call(p, 'resume')
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_b / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)
    # ACP render_event closes Proposal -> Started -> Stopped(cancelled_before_launch) cleanly on replay.
    sys.path.insert(0, str(BIN.parent / 'integrations'))
    try:
        import acp_turn as acp_turn_replay
    finally:
        sys.path.pop(0)
    replay_updates = []
    pend = None
    for row in rows_b:
        pend = acp_turn_replay.render_event(row['id'], row['event']['Code']['0'], sub_b / 'work', pend,
                                            lambda **kw: replay_updates.append(kw))
    assert pend is None and any(u.get('sessionUpdate') == 'tool_call_update' and u.get('status') == 'failed' for u in replay_updates), replay_updates

    # (c) start + cancel (zero-call Begin) and prompt + cancel (zero-call Turn) record cancelled_before_launch,
    #     reject resume, accept replacement prompt after reopen, and never transfer Begin's work grant to replacement Turn.
    sub_c = root / 'prelaunch_start_cancel'
    sub_c.mkdir()
    setup(sub_c, EDIT, DONE)
    with server(sub_c) as p:
        piped = (
            json.dumps(dict(jsonrpc='2.0', id=31, method='start',
                            params=dict(prompt='Cancelled first task', work=dict(max_calls=3, checkpoint_every=1, edit_paths=['calc.py'])))) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=32, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped)
        _ = json.loads(p.stdout.readline())
        c_start = json.loads(p.stdout.readline())['result']
        assert c_start['state'] == 'ready' and c_start['stop_reason'] == 'cancelled_before_launch', c_start
    with server(sub_c) as p:
        call(p, 'resume', error='cancelled before launch')
        st_c = call(p, 'status')
        call(p, 'prompt', dict(prompt='Replacement task', cursor=st_c['cursor']))
        # Because Begin's scoped work grant must NOT transfer to the replacement Turn, EDIT must pause for approval!
        ap_c = stopped(p, 'approval')
        assert ap_c['proposal']['tool'] == 'edit', ap_c
        call(p, 'deny', dict(token=ap_c['token']))
        done_c = stopped(p, 'complete')
        assert done_c['answer'] == DONE['answer']
        # Also verify pipelined prompt + cancel on a completed session records cancelled_before_launch and accepts replacement.
        piped2 = (
            json.dumps(dict(jsonrpc='2.0', id=33, method='prompt', params=dict(prompt='Cancelled follow-up', cursor=done_c['cursor']))) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=34, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped2)
        _ = json.loads(p.stdout.readline())
        c_turn = json.loads(p.stdout.readline())['result']
        assert c_turn['state'] == 'ready' and c_turn['stop_reason'] == 'cancelled_before_launch', c_turn
        call(p, 'resume', error='cancelled before launch')
        call(p, 'prompt', dict(prompt='Second replacement', cursor=c_turn['cursor']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    # Verify neither zero-call cancelled prompt was ever sent to the provider in replacement requests!
    sent_calls = (sub_c / 'calls').read_text()
    assert 'Cancelled first task' not in sent_calls, sent_calls
    assert 'Cancelled follow-up' not in sent_calls, sent_calls
    sp.run([BIN, 'verify', sub_c / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (d) approve + cancel with work.checkpoint_every=1 must enforce checkpoint token before continuing.
    sub_d = root / 'prelaunch_checkpoint'
    sub_d.mkdir()
    setup(sub_d, EDIT, DONE)
    with server(sub_d) as p:
        call(p, 'start', dict(prompt='Checkpoint prelaunch cancel', work=dict(max_calls=3, checkpoint_every=1, edit_paths=[])))
        ap_d = stopped(p, 'approval')
        piped_d = (
            json.dumps(dict(jsonrpc='2.0', id=41, method='approve', params=dict(token=ap_d['token']))) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=42, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped_d)
        _ = json.loads(p.stdout.readline())
        c_chk = json.loads(p.stdout.readline())['result']
        assert c_chk['state'] == 'checkpoint' and c_chk['stop_reason'] == 'cancelled_before_launch' and c_chk['token'], c_chk
        call(p, 'resume', error='checkpoint token')
        call(p, 'resume', dict(token=c_chk['token']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_d / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (e) Settled billable refusal with work.max_calls=3, checkpoint_every=1 must enforce checkpoint token
    #     for same-turn resume, while still allowing a replacement prompt (relinquishing work grant).
    sub_e = root / 'refusal_checkpoint'
    sub_e.mkdir()
    setup(sub_e, DONE)
    ref_msg = dict(id='m', type='message', status='completed', role='assistant',
                   content=[dict(type='refusal', refusal='policy')])
    (sub_e / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.completed', response=dict(id='rrefchk', status='completed',
      model=sys.argv[2], output=[{ref_msg!r}], usage=dict(input_tokens=6, output_tokens=2)))))
''')
    (sub_e / 'responses').chmod(0o700)
    with server(sub_e) as p:
        call(p, 'start', dict(prompt='Refusal at checkpoint', work=dict(max_calls=3, checkpoint_every=1, edit_paths=['calc.py'])))
        rc_st = stopped(p, 'checkpoint')
        assert rc_st['stop_reason'] == 'refused' and rc_st['token'], rc_st
        call(p, 'resume', error='checkpoint token')
        (sub_e / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rrefok', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
        (sub_e / 'responses').chmod(0o700)
        call(p, 'resume', dict(token=rc_st['token']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_e / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (f) Inter-step cancellation: deny+cancel and synchronous read Result+cancel must persist
    #     cancelled_before_launch and allow replacement prompts (native RPC and ACP).
    sub_f = root / 'interstep_cancel'
    sub_f.mkdir()
    setup(sub_f, EDIT, DONE)
    with server(sub_f) as p:
        call(p, 'start', dict(prompt='Deny then cancel', ask=True, max_calls=3))
        ap_f = stopped(p, 'approval')
        piped_f = (
            json.dumps(dict(jsonrpc='2.0', id=51, method='deny', params=dict(token=ap_f['token']))) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=52, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped_f)
        _ = json.loads(p.stdout.readline())
        c_deny = json.loads(p.stdout.readline())['result']
        assert c_deny['state'] == 'ready' and c_deny['stop_reason'] == 'cancelled_before_launch', c_deny
        call(p, 'prompt', dict(prompt='New prompt after deny+cancel', cursor=c_deny['cursor']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_f / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # Synchronous read Result + cancel (simulated by pausing right after Result is written to journal).
    sub_f2 = root / 'read_result_cancel'
    sub_f2.mkdir()
    READ_CALC = dict(tool='read', path='calc.py', basis='Inspect calc')
    setup(sub_f2, READ_CALC, DONE)
    # Slow down the second model call so cancel hits either right after Result or before launch.
    read_flag = sub_f2 / 'read_done'
    (sub_f2 / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys, time
body = sys.stdin.read()
if not pathlib.Path({str(read_flag)!r}).exists():
    pathlib.Path({str(read_flag)!r}).write_text('1')
    act = {READ_CALC!r}
else:
    time.sleep(30)
    act = {DONE!r}
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(act))])
print(json.dumps(dict(type='response.completed', response=dict(id='rrc', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (sub_f2 / 'responses').chmod(0o700)
    with server(sub_f2) as p:
        call(p, 'start', dict(prompt='Read then cancel', max_calls=4))
        until(lambda: b'"Result"' in (sub_f2 / 'journal.jsonl').read_bytes())
        # Wait until the journal has Result; even if cancel lands on Result or pre-launch Call, it must remain usable.
        c_res = call(p, 'cancel')
        assert c_res['stop_reason'] in ('cancelled_before_launch', 'cancelled'), c_res

    # (g) Approval-reply EPIPE before launch must record cancelled_before_launch, leave workspace untouched,
    #     and NOT require human workspace resolution on reopen.
    sub_g = root / 'approve_epipe'
    sub_g.mkdir()
    setup(sub_g, EDIT, DONE)
    gp = sp.Popen([FIXTURE, 'rpc', sub_g / 'journal.jsonl', '--code'], cwd=sub_g / 'work',
                  env=dict(PATH=str(sub_g), HOME=str(sub_g)), stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        gp.stdin.write((json.dumps(dict(jsonrpc='2.0', id=1, method='start',
            params=dict(prompt='Approve EPIPE', ask=True, max_calls=3))) + '\n').encode())
        gp.stdin.flush()
        assert 'result' in json.loads(gp.stdout.readline())
        ap_g = None
        for _ in range(100):
            gp.stdin.write((json.dumps(dict(jsonrpc='2.0', id=2, method='status')) + '\n').encode())
            gp.stdin.flush()
            st_g = json.loads(gp.stdout.readline())['result']
            if st_g['state'] == 'approval':
                ap_g = st_g
                break
            time.sleep(0.05)
        assert ap_g is not None
        # Close stdout BEFORE sending approve so live_reply() hits EPIPE right after Started is persisted!
        gp.stdout.close()
        gp.stdin.write((json.dumps(dict(jsonrpc='2.0', id=3, method='approve', params=dict(token=ap_g['token']))) + '\n').encode())
        gp.stdin.flush()
        assert gp.wait(timeout=5) != 0
    finally:
        if gp.poll() is None:
            gp.kill()
            gp.wait(timeout=5)
    assert (sub_g / 'work' / 'calc.py').read_text() == 'def add(a,b): return a-b\n'
    with server(sub_g) as p:
        reopened = call(p, 'status')
        assert reopened['state'] == 'ready' and reopened['stop_reason'] == 'cancelled_before_launch', reopened
        call(p, 'resume')
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_g / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (h) Definitive HTTP 401 rejection at a work checkpoint boundary (max_calls=4, checkpoint_every=2):
    #     call 1 runs a granted edit, call 2 gets 401 -> state=checkpoint, tokenless resume rejected,
    #     checkpoint-token resume allows call 3 granted edit to complete.
    sub_h = root / 'auth_checkpoint'
    sub_h.mkdir()
    EDIT2 = dict(tool='edit', path='calc.py', before='a+b', after='a+b+0', basis='Second granted edit')
    setup(sub_h, EDIT, EDIT2, DONE)
    h_count = sub_h / 'h_count'
    (sub_h / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys
sys.stdin.read()
n = int(pathlib.Path({str(h_count)!r}).read_text()) if pathlib.Path({str(h_count)!r}).exists() else 0
pathlib.Path({str(h_count)!r}).write_text(str(n + 1))
if n == 1:
    sys.exit(41)
act = [{EDIT!r}, None, {EDIT2!r}, {DONE!r}][n]
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(act))])
print(json.dumps(dict(type='response.completed', response=dict(id=f'rh{{n}}', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (sub_h / 'responses').chmod(0o700)
    with server(sub_h) as p:
        call(p, 'start', dict(prompt='Two edits with 401 at checkpoint',
                              work=dict(max_calls=4, checkpoint_every=2, edit_paths=['calc.py'])))
        chk_h = stopped(p, 'checkpoint')
        assert chk_h['stop_reason'] == 'authorization' and chk_h['attempts'] == 2 and chk_h['token'], chk_h
        call(p, 'resume', error='checkpoint token')
        call(p, 'resume', dict(token=chk_h['token']))
        done_h = stopped(p, 'complete')
        assert done_h['answer'] == DONE['answer']
    assert 'a+b+0' in (sub_h / 'work' / 'calc.py').read_text()
    sp.run([BIN, 'verify', sub_h / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (i) Pipelined deny + cancel at work.checkpoint_every=1 must persist cancelled_before_launch,
    #     still require checkpoint token for same-turn resume, and allow replacement prompt.
    sub_i = root / 'deny_cancel_checkpoint'
    sub_i.mkdir()
    setup(sub_i, EDIT, DONE)
    with server(sub_i) as p:
        call(p, 'start', dict(prompt='Deny+cancel at checkpoint',
                              work=dict(max_calls=3, checkpoint_every=1, edit_paths=[])))
        ap_i = stopped(p, 'approval')
        piped_i = (
            json.dumps(dict(jsonrpc='2.0', id=61, method='deny', params=dict(token=ap_i['token']))) + '\n' +
            json.dumps(dict(jsonrpc='2.0', id=62, method='cancel')) + '\n'
        ).encode()
        os.write(p.stdin.fileno(), piped_i)
        _ = json.loads(p.stdout.readline())
        c_i = json.loads(p.stdout.readline())['result']
        assert c_i['state'] == 'checkpoint' and c_i['stop_reason'] == 'cancelled_before_launch' and c_i['token'], c_i
        call(p, 'resume', error='checkpoint token')
        call(p, 'prompt', dict(prompt='Replacement after checkpoint deny+cancel', cursor=c_i['cursor']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_i / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (j) Completed response with an empty final message followed by a refusal message (no refusal deltas)
    #     must stop as `refused` after exactly 1 paid attempt in BOTH coding AND research modes.
    sub_j = root / 'empty_then_refusal'
    sub_j.mkdir()
    setup(sub_j, DONE)
    empty_m = dict(id='m1', type='message', status='completed', role='assistant',
                   content=[dict(type='output_text', text='')])
    ref_m = dict(id='m2', type='message', status='completed', role='assistant',
                 content=[dict(type='refusal', refusal='policy')])
    (sub_j / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.completed', response=dict(id='rer', status='completed',
      model=sys.argv[2], output=[{empty_m!r}, {ref_m!r}], usage=dict(input_tokens=8, output_tokens=3)))))
''')
    (sub_j / 'responses').chmod(0o700)
    with server(sub_j) as p:
        call(p, 'start', dict(prompt='Coding empty+refusal', max_calls=3))
        st_j = stopped(p, 'failed')
        assert st_j['stop_reason'] == 'refused' and st_j['attempts'] == 1, st_j
    j_spec = sub_j / 'spec.json'
    j_spec.write_text(json.dumps(dict(goal='Research empty+refusal', tasks=['A'], evidence='Data', max_attempts=4)))
    j_res = sp.run([FIXTURE, 'run', j_spec], cwd=sub_j, env=dict(PATH=str(sub_j), HOME=str(sub_j)),
                   capture_output=True, text=True)
    assert j_res.returncode != 0
    j_journal = next(sub_j.glob('euler-*.jsonl'))
    j_rows = [json.loads(line) for line in j_journal.read_bytes().splitlines()]
    j_attempts = [r for r in j_rows if 'Attempt' in r['event']]
    j_rejs = [r['event']['Rejected'] for r in j_rows if 'Rejected' in r['event']]
    assert len(j_attempts) == 1 and len(j_rejs) == 1 and j_rejs[0]['reason'] == 'refused', (j_attempts, j_rejs)

    # (k) Completed refusal WITHOUT optional `usage` on max_calls=1 must still be recognized as settled:
    #     reopening reports budget exhaustion (not unrecorded final call) and allows a replacement prompt!
    sub_k = root / 'refusal_no_usage'
    sub_k.mkdir()
    setup(sub_k, DONE)
    ref_only = dict(id='m', type='message', status='completed', role='assistant',
                    content=[dict(type='refusal', refusal='policy')])
    (sub_k / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.completed', response=dict(id='rnu1', status='completed',
      model=sys.argv[2], output=[{ref_only!r}]))))
''')
    (sub_k / 'responses').chmod(0o700)
    with server(sub_k) as p:
        call(p, 'start', dict(prompt='Refused without usage', max_calls=1))
        st_k = stopped(p, 'failed')
        assert st_k['stop_reason'] == 'refused', st_k
    (sub_k / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rnu2', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (sub_k / 'responses').chmod(0o700)
    with server(sub_k) as p:
        reopened_k = call(p, 'status')
        assert reopened_k['state'] == 'failed' and reopened_k['failure'] == 'coding call budget exhausted', reopened_k
        call(p, 'prompt', dict(prompt='Rephrased after no-usage refusal', cursor=reopened_k['cursor']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_k / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (l) At a rejection checkpoint (HTTP 401 at checkpoint_every=2), same-turn resume requires checkpoint
    #     token while replacement prompt (even after reopening with EULER_ASK=1!) relinquishes the scoped work grant.
    sub_l = root / 'auth_checkpoint_replace'
    sub_l.mkdir()
    setup(sub_l, EDIT, EDIT2, DONE)
    l_count = sub_l / 'l_count'
    (sub_l / 'responses').write_text(f'''#!{sys.executable}
import json, pathlib, sys
sys.stdin.read()
n = int(pathlib.Path({str(l_count)!r}).read_text()) if pathlib.Path({str(l_count)!r}).exists() else 0
pathlib.Path({str(l_count)!r}).write_text(str(n + 1))
if n == 1:
    sys.exit(41)
act = [{EDIT!r}, None, {EDIT2!r}, {DONE!r}][n]
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(act))])
print(json.dumps(dict(type='response.completed', response=dict(id=f'rl{{n}}', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (sub_l / 'responses').chmod(0o700)
    with server(sub_l) as p:
        call(p, 'start', dict(prompt='Reject at checkpoint then replace',
                              work=dict(max_calls=4, checkpoint_every=2, edit_paths=['calc.py'])))
        chk_l = stopped(p, 'checkpoint')
        assert chk_l['stop_reason'] == 'authorization' and chk_l['token'], chk_l
        call(p, 'resume', error='checkpoint token')
    # Reopen with EULER_ASK=1: same-turn resume must stay blocked, while replacement prompt succeeds!
    with server(sub_l, EULER_ASK='1') as p:
        call(p, 'resume', dict(token=chk_l['token']), error='automatic actions')
        call(p, 'prompt', dict(prompt='New turn relinquishing work grant under EULER_ASK=1', cursor=chk_l['cursor']))
        # Because the work grant was relinquished, EDIT2 must now pause for manual approval!
        ap_l = stopped(p, 'approval')
        assert ap_l['proposal']['tool'] == 'edit', ap_l
        call(p, 'deny', dict(token=ap_l['token']))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    sp.run([BIN, 'verify', sub_l / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # (m) Local authentication I/O failures on the REAL `euler` binary:
    #     (1) unreadable mode 000 session.json -> definitive `preflight_error` with actionable credential diagnostic
    #         (never stranding max_calls=1 or reporting "invalid Responses worker input");
    #     (2) inaccessible mode 000 chatgpt directory WITH OPENAI_API_KEY set -> refuses to silently switch billing
    #         accounts and reports the actionable credential-permissions error!
    sub_m = root / 'auth_io_preflight'
    sub_m.mkdir()
    setup(sub_m, DONE)
    sess_dir = sub_m / '.local/share/euler/chatgpt'
    sess_dir.mkdir(parents=True)
    sess_dir.chmod(0o700)
    sess_file = sess_dir / 'session.json'
    valid_session_json = json.dumps(dict(
        ext_agent_host_id='host', client_id='issued', subject='acct', saved_at=123,
        tokens=dict(token_type='Bearer', access_token='tok', expires_in=3600,
                    refresh_token='ref', scope='resource.invoke chatgpt.tokens.use.direct', id_token='idt'),
    )) + '\n'
    sess_file.write_text(valid_session_json)
    sess_file.chmod(0o000)
    unreadable = False
    try:
        sess_file.read_text()
    except PermissionError:
        unreadable = True
    try:
        # Malformed or unusable mode-0600 session.json (truncated JSON, empty access_token, non-Bearer
        # token_type, or missing plan scope) must fail supervisor preflight BEFORE creating a journal or
        # spending any attempt, even on tight-budget max_attempts=2 research runs!
        sess_file.chmod(0o600)
        m_spec_bad = sub_m / 'tight_malformed_spec.json'
        m_spec_bad.write_text(json.dumps(dict(goal='Tight malformed', tasks=['A'], evidence='Data', max_attempts=2)))
        base_tok = dict(token_type='Bearer', access_token='tok', expires_in=3600,
                        refresh_token='ref', scope='resource.invoke chatgpt.tokens.use.direct', id_token='idt')
        bad_payloads = [
            '{"ext_agent_host_id":"host","tokens":',
            json.dumps(dict(ext_agent_host_id='host', client_id='issued', subject='acct', saved_at=123,
                            tokens=dict(base_tok, access_token=''))) + '\n',
            json.dumps(dict(ext_agent_host_id='host', client_id='issued', subject='acct', saved_at=123,
                            tokens=dict(base_tok, token_type='Basic'))) + '\n',
            json.dumps(dict(ext_agent_host_id='host', client_id='issued', subject='acct', saved_at=123,
                            tokens=dict(base_tok, scope='openid'))) + '\n',
            json.dumps(dict(ext_agent_host_id='host', client_id='issued', subject='acct', saved_at=123,
                            tokens=dict(base_tok, refresh_token=''))) + '\n',
            json.dumps(dict(ext_agent_host_id='host', client_id='issued', subject='acct', saved_at=123,
                            tokens={k: v for k, v in base_tok.items() if k != 'refresh_token'})) + '\n',
        ]
        for bad_body in bad_payloads:
            sess_file.write_text(bad_body)
            m_bad_res = sp.run([BIN, 'run', m_spec_bad], cwd=sub_m,
                               env=dict(PATH=str(sub_m), HOME=str(sub_m), OPENAI_API_KEY='sk-dummy-test-key'),
                               capture_output=True, text=True)
            assert m_bad_res.returncode != 0 and 'credentials' in m_bad_res.stderr, (bad_body, m_bad_res.stderr)
            assert not list(sub_m.glob('euler-*.jsonl')), list(sub_m.glob('euler-*.jsonl'))
            mp_bad = sp.Popen([BIN, 'rpc', sub_m / 'journal.jsonl', '--code'], cwd=sub_m / 'work',
                              env=dict(PATH=str(sub_m), HOME=str(sub_m)), stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
            try:
                call(mp_bad, 'start', dict(prompt='Malformed session preflight', max_calls=1), error='credentials')
            finally:
                mp_bad.stdin.close()
                mp_bad.wait(timeout=5)
            assert (sub_m / 'journal.jsonl').stat().st_size == 0
        sess_file.write_text(valid_session_json)

        if unreadable:
            # (1) Mode-000 session.json must be rejected BEFORE committing Begin/Call/Attempt (zero journal mutations!)
            sess_file.chmod(0o000)
            mp = sp.Popen([BIN, 'rpc', sub_m / 'journal.jsonl', '--code'], cwd=sub_m / 'work',
                          env=dict(PATH=str(sub_m), HOME=str(sub_m)), stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
            try:
                call(mp, 'start', dict(prompt='Auth I/O preflight', max_calls=1), error='0700')
            finally:
                mp.stdin.close()
                mp.wait(timeout=5)
            assert (sub_m / 'journal.jsonl').stat().st_size == 0

            # Tight-budget research run (1 task, max_attempts=2) with mode-000 session.json must fail BEFORE
            # creating a journal or consuming any attempt, leaving budget intact once permissions are restored.
            m_spec = sub_m / 'tight_spec.json'
            m_spec.write_text(json.dumps(dict(goal='Tight', tasks=['A'], evidence='Data', max_attempts=2)))
            m_res = sp.run([BIN, 'run', m_spec], cwd=sub_m, env=dict(PATH=str(sub_m), HOME=str(sub_m)),
                           capture_output=True, text=True)
            assert m_res.returncode != 0 and 'credentials' in m_res.stderr and '0700' in m_res.stderr, m_res.stderr
            assert not list(sub_m.glob('euler-*.jsonl')), list(sub_m.glob('euler-*.jsonl'))

            # (2) Inaccessible parent directory (mode 000), non-private directory (mode 0755), unreadable file (mode 000),
            #     and hardlinked session.json (nlink > 1) WITH OPENAI_API_KEY set must ALL fail preflight with the
            #     actionable credential-permissions error (never falling back to API billing or misleading login errors).
            sess_file.chmod(0o600)
            for bad_case in ('file000', 'dir000', 'dir755', 'hardlink'):
                extra_link = sess_dir / 'session_link.json'
                try:
                    if bad_case == 'file000':
                        sess_file.chmod(0o000)
                    elif bad_case == 'dir000':
                        sess_dir.chmod(0o000)
                    elif bad_case == 'dir755':
                        sess_dir.chmod(0o755)
                    else:
                        os.link(sess_file, extra_link)
                    m_cli = sp.run([BIN, f'Bad chat creds {bad_case}'], cwd=sub_m / 'work',
                                   env=dict(PATH=str(sub_m), HOME=str(sub_m), OPENAI_API_KEY='sk-dummy-test-key'),
                                   capture_output=True, text=True)
                    assert m_cli.returncode != 0
                    assert 'credentials' in m_cli.stderr and '0700' in m_cli.stderr, (bad_case, m_cli.stderr)
                finally:
                    sess_dir.chmod(0o700)
                    sess_file.chmod(0o600)
                    if extra_link.exists():
                        extra_link.unlink()

            # (3) Resume (with 1 remaining call after 401) and Approve on the REAL `euler` binary when chatgpt/
            #     OR session.json becomes mode 000 must reject BEFORE committing Call or Started (zero mutations!).
            sub_m2 = root / 'auth_resume_approve'
            sub_m2.mkdir()
            setup(sub_m2, EDIT, DONE)
            (sub_m2 / 'responses').write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.exit(41)\n')
            (sub_m2 / 'responses').chmod(0o700)
            with server(sub_m2) as p:
                call(p, 'start', dict(prompt='Resume preflight check', max_calls=2))
                assert stopped(p, 'failed')['stop_reason'] == 'authorization'
            before_resume_bytes = (sub_m2 / 'journal.jsonl').read_bytes()
            for lock_target in ('dir000', 'file000'):
                try:
                    if lock_target == 'dir000':
                        sess_dir.chmod(0o000)
                    else:
                        sess_file.chmod(0o000)
                    mp2 = sp.Popen([BIN, 'rpc', sub_m2 / 'journal.jsonl', '--code'], cwd=sub_m2 / 'work',
                                   env=dict(PATH=str(sub_m2), HOME=str(sub_m), OPENAI_API_KEY='sk-dummy-test-key'),
                                   stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
                    try:
                        call(mp2, 'resume', error='0700')
                    finally:
                        mp2.stdin.close()
                        mp2.wait(timeout=5)
                    assert (sub_m2 / 'journal.jsonl').read_bytes() == before_resume_bytes, lock_target
                finally:
                    sess_dir.chmod(0o700)
                    sess_file.chmod(0o600)

            sub_m3 = root / 'auth_approve_check'
            sub_m3.mkdir()
            setup(sub_m3, EDIT, DONE)
            with server(sub_m3) as p:
                call(p, 'start', dict(prompt='Approve preflight check', ask=True, max_calls=3))
                ap_m3 = stopped(p, 'approval')
            before_ap_bytes = (sub_m3 / 'journal.jsonl').read_bytes()
            for lock_target in ('dir000', 'file000'):
                try:
                    if lock_target == 'dir000':
                        sess_dir.chmod(0o000)
                    else:
                        sess_file.chmod(0o000)
                    mp3 = sp.Popen([BIN, 'rpc', sub_m3 / 'journal.jsonl', '--code'], cwd=sub_m3 / 'work',
                                   env=dict(PATH=str(sub_m3), HOME=str(sub_m), OPENAI_API_KEY='sk-dummy-test-key'),
                                   stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
                    try:
                        call(mp3, 'approve', dict(token=ap_m3['token']), error='0700')
                    finally:
                        mp3.stdin.close()
                        mp3.wait(timeout=5)
                    assert (sub_m3 / 'journal.jsonl').read_bytes() == before_ap_bytes, lock_target
                finally:
                    sess_dir.chmod(0o700)
                    sess_file.chmod(0o600)
    finally:
        sess_dir.chmod(0o700)
        sess_file.chmod(0o600)

    # (n) PATH resolution must skip files not executable by the effective user (e.g. mode 0001 owned by user)
    #     and resolve the usable executable in a later PATH directory (both for run target and EULER_EXEC).
    sub_n = root / 'path_eaccess'
    sub_n.mkdir()
    dir_bad = sub_n / 'bin_bad'
    dir_good = sub_n / 'bin_good'
    dir_bad.mkdir()
    dir_good.mkdir()
    bad_tool = dir_bad / 'mytool'
    good_tool = dir_good / 'mytool'
    bad_tool.write_text('#!/bin/sh\necho BAD\n')
    bad_tool.chmod(0o001)
    good_tool.write_text('#!/bin/sh\necho GOOD_TOOL_OK\n')
    good_tool.chmod(0o700)
    bad_wrap = dir_bad / 'mywrap'
    good_wrap = dir_good / 'mywrap'
    bad_wrap.write_text('#!/bin/sh\necho BADWRAP\n')
    bad_wrap.chmod(0o001)
    good_wrap.write_text('#!/bin/sh\necho GOOD_WRAP\nexec "$@"\n')
    good_wrap.chmod(0o700)
    if not os.access(bad_tool, os.X_OK):
        setup(sub_n, dict(tool='run', argv=['mytool'], basis='Run shadowed tool'), DONE)
        path_val = f'{dir_bad}:{dir_good}:{sub_n}:/usr/bin:/bin'
        with sp.Popen([FIXTURE, 'rpc', sub_n / 'journal.jsonl', '--code'], cwd=sub_n / 'work',
                      env=dict(PATH=path_val, HOME=str(sub_n), EULER_EXEC='mywrap'),
                      stdin=sp.PIPE, stdout=sp.PIPE) as p:
            try:
                call(p, 'start', dict(prompt='Check eaccess PATH resolution', max_calls=3))
                assert stopped(p, 'complete')['answer'] == DONE['answer']
            finally:
                p.stdin.close()
                p.wait(timeout=5)
        hist_n = json.loads((sub_n / 'calls').read_text().splitlines()[-1])['history']
        assert 'GOOD_WRAP' in hist_n[1]['output'] and 'GOOD_TOOL_OK' in hist_n[1]['output'], hist_n[1]

    # (o) Offline test fixture (`target/test-host`) must NEVER receive OPENAI_API_KEY from caller env.
    sub_o = root / 'offline_no_apikey'
    sub_o.mkdir()
    setup(sub_o, DONE)
    seen_env_file = sub_o / 'seen_api_key'
    (sub_o / 'responses').write_text(f'''#!{sys.executable}
import json, os, pathlib, sys
sys.stdin.read()
pathlib.Path({str(seen_env_file)!r}).write_text(os.environ.get('OPENAI_API_KEY', 'ABSENT'))
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='roff', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (sub_o / 'responses').chmod(0o700)
    with server(sub_o, OPENAI_API_KEY='sk-synthetic-offline-canary') as p:
        call(p, 'start', dict(prompt='Verify offline fixture never sees API key', max_calls=2))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    assert seen_env_file.read_text() == 'ABSENT', seen_env_file.read_text()

    # (p) Idle RPC session captures AGENTS.md at initial `start`, not at process startup,
    #     and keeps the journal-pinned snapshot across follow-up turns.
    sub_p1 = root / 'rpc_agents_added'
    sub_p1.mkdir()
    setup(sub_p1, DONE, DONE)
    with server(sub_p1) as p:
        assert call(p, 'status')['cursor'] == 0
        (sub_p1 / 'work/AGENTS.md').write_text('ADDED_BEFORE_START_RULE\n')
        call(p, 'start', dict(prompt='Turn 1', max_calls=2))
        s1 = stopped(p, 'complete')
        assert s1['answer'] == DONE['answer']
        (sub_p1 / 'work/AGENTS.md').write_text('MUTATED_AFTER_START_RULE\n')
        call(p, 'prompt', dict(cursor=s1['cursor'], prompt='Turn 2'))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    p1_calls = [json.loads(l) for l in (sub_p1 / 'calls').read_text().splitlines()]
    assert len(p1_calls) == 2
    assert 'ADDED_BEFORE_START_RULE' in p1_calls[0]['context']
    assert 'ADDED_BEFORE_START_RULE' in p1_calls[1]['context']
    assert 'MUTATED_AFTER_START_RULE' not in p1_calls[1]['context']

    sub_p2 = root / 'rpc_agents_removed'
    sub_p2.mkdir()
    setup(sub_p2, DONE)
    (sub_p2 / 'work/AGENTS.md').write_text('REMOVED_BEFORE_START_RULE\n')
    with server(sub_p2) as p:
        assert call(p, 'status')['cursor'] == 0
        (sub_p2 / 'work/AGENTS.md').unlink()
        call(p, 'start', dict(prompt='Turn 1 after removal', max_calls=2))
        assert stopped(p, 'complete')['answer'] == DONE['answer']
    p2_call = json.loads((sub_p2 / 'calls').read_text().splitlines()[0])
    assert 'context' not in p2_call, p2_call

    # 3g-manual-submit-version. Offline manual RPC `submit` must reject caller-supplied `version`
    # (including credential-like values).
    man_journal = sib_dir / 'manual_version.jsonl'
    secret_v = 'sk-' + 'proj-manual123'
    for bad_v in ('0.1.0-forged', secret_v):
        req = json.dumps(dict(jsonrpc='2.0', id=1, method='submit', params=dict(
            key='k', goal='g', tasks=['t'], concurrency=1, version=bad_v))) + '\n'
        r = sp.run([BIN, 'rpc', man_journal], input=req, capture_output=True, text=True, check=True)
        resp = json.loads(r.stdout.strip())
        assert 'error' in resp and 'version' in resp['error']['message'], resp
        assert not man_journal.exists() or man_journal.stat().st_size == 0

    # 3g-keepalive. Trailing keepalive after response.completed must not strand in-budget OR final-call coding runs.
    for budget_limit in (2, 1):
        (root / 'journal.jsonl').unlink()
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='rk', status='completed',
      model=sys.argv[2], output=[msg], usage=dict(input_tokens=4, output_tokens=2)))))
print(json.dumps(dict(type='keepalive')))
''')
        (root / 'responses').chmod(0o700)
        with server(root) as p:
            call(p, 'start', dict(prompt='Trailing keepalive ok', max_calls=budget_limit))
            done = stopped(p, 'complete')
            assert done['answer'] == DONE['answer'] and done['attempts'] == 1

    # 3h. Research journal capacity guard:
    #     (a) 1-worker at 8187 refuses before appending an unrecordable Attempt;
    #     (b) concurrency=2 at 8184 succeeds cleanly at 8191 without aborting worker 1;
    #     (c) delegating parent at 8184 refuses before launching parent (reserves child + return).
    cap_journal = research_dir / 'cap.jsonl'
    cap_rows = [json.loads(line) for line in r_journal.read_bytes().splitlines()[:3]]
    cap_rows[0]['event']['Submit']['0']['provider']['max_attempts'] = 8185
    next_id = 4
    while len(cap_rows) < 8187:
        cap_rows.append(dict(id=next_id, event=dict(Attempt=dict(call_id=3))))
        cap_rows.append(dict(id=next_id + 1, event=dict(Rejected=dict(call_id=3, attempt=next_id, reason='authorization'))))
        next_id += 2
    cap_journal.write_text(''.join(json.dumps(r) + '\n' for r in cap_rows))
    cap_journal.chmod(0o600)
    before_len = len(cap_rows)
    cap_res = sp.run([FIXTURE, 'resume', cap_journal], cwd=research_dir, env=r_env, capture_output=True, text=True)
    assert cap_res.returncode != 0 and 'capacity' in cap_res.stderr, cap_res
    assert len(cap_journal.read_bytes().splitlines()) == before_len

    # (b) concurrency=2 boundary at 8184 entries completes cleanly at 8191.
    c2_dir = root / 'research_c2'
    c2_dir.mkdir()
    c2_spec = c2_dir / 'spec.json'
    c2_spec.write_text(json.dumps(dict(goal='Compare', tasks=['A', 'B'], evidence='Data', concurrency=2, max_attempts=8180)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(41)
''')
    (root / 'responses').chmod(0o700)
    sp.run([FIXTURE, 'run', c2_spec], cwd=c2_dir, env=r_env, capture_output=True, text=True)
    c2_journal = next(c2_dir.glob('euler-*.jsonl'))
    c2_rows = [json.loads(line) for line in c2_journal.read_bytes().splitlines()[:4]]
    next_id = 5
    while len(c2_rows) < 8184:
        c2_rows.append(dict(id=next_id, event=dict(Attempt=dict(call_id=3))))
        c2_rows.append(dict(id=next_id + 1, event=dict(Rejected=dict(call_id=3, attempt=next_id, reason='authorization'))))
        next_id += 2
    c2_journal.write_text(''.join(json.dumps(r) + '\n' for r in c2_rows))
    c2_journal.chmod(0o600)
    (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
ctx = json.loads(sys.stdin.read())
refs = [item['id'] for item in ctx['evidence']]
ans = dict(kind='conclusion', claim='Done', basis='Checked', refs=refs)
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps(ans))])
print(json.dumps(dict(type='response.completed', response=dict(id='rc2', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    (root / 'responses').chmod(0o700)
    c2_ok = sp.run([FIXTURE, 'resume', c2_journal], cwd=c2_dir, env=r_env, capture_output=True, text=True, check=True)
    assert 'Done' in c2_ok.stdout
    assert len(c2_journal.read_bytes().splitlines()) == 8191

    # (c) delegating journal at 8184 refuses before launching parent (needs 9 entries: 8184 + 9 > 8192).
    del_dir = root / 'research_del'
    del_dir.mkdir()
    del_spec = del_dir / 'spec.json'
    del_spec.write_text(json.dumps(dict(goal='Decide', evidence='Signal', delegate={}, max_attempts=8180)))
    (root / 'responses').write_text(f'''#!{sys.executable}
import sys
sys.stdin.read()
sys.exit(41)
''')
    (root / 'responses').chmod(0o700)
    sp.run([FIXTURE, 'run', del_spec], cwd=del_dir, env=r_env, capture_output=True, text=True)
    del_journal = next(del_dir.glob('euler-*.jsonl'))
    del_rows = [json.loads(line) for line in del_journal.read_bytes().splitlines()[:3]]
    next_id = 4
    while len(del_rows) < 8185:
        del_rows.append(dict(id=next_id, event=dict(Attempt=dict(call_id=3))))
        del_rows.append(dict(id=next_id + 1, event=dict(Rejected=dict(call_id=3, attempt=next_id, reason='authorization'))))
        next_id += 2
    del_journal.write_text(''.join(json.dumps(r) + '\n' for r in del_rows))
    del_journal.chmod(0o600)
    del_before = len(del_rows)
    del_res = sp.run([FIXTURE, 'resume', del_journal], cwd=del_dir, env=r_env, capture_output=True, text=True)
    assert del_res.returncode != 0 and 'capacity' in del_res.stderr, del_res
    assert len(del_journal.read_bytes().splitlines()) == del_before

    # 4. Current-format (versioned) journals must reject prohibited work.edit_paths on replay too,
    #    while legacy unversioned Begin journals with previously-admitted grants (e.g. oauth.json) remain verifiable.
    (root / 'journal.jsonl').unlink()
    setup_script.write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='r4', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
    setup_script.chmod(0o700)
    with server(root) as p:
        for bad_grant in ('oauth.json', 'kubeconfig.yaml', 'kubeconfig.prod', 'prod.kubeconfig', 'database.password', 'registry.credentials', 'github.token', 'secrets.sh', 'registration.json', 'credentials.csv', 'credentials.local', 'application_default_credentials.json', 'production.secrets', 'database.secret', 'secrets.tfvars', 'secrets/production.json', 'credentials/database.txt', 'prod-secrets/database.json', 'aws-credentials/production.txt', 'api_keys/production.txt', 'apikeys/provider.json', 'tokens/production.json', 'token/prod.yaml'):
            call(p, 'start', dict(prompt=f'Reject new {bad_grant} grant',
                                  work=dict(max_calls=1, checkpoint_every=1, edit_paths=[bad_grant])), error='work path')
        call(p, 'start', dict(prompt='Historical run',
                              work=dict(max_calls=1, checkpoint_every=1, edit_paths=['src/password.py', 'calc.py'])))
        stopped(p, 'complete')
    rows = [json.loads(line) for line in (root / 'journal.jsonl').read_bytes().splitlines()]
    rows[0]['event']['Code']['0']['Begin']['work']['edit_paths'] = ['oauth.json']
    (root / 'journal.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    bad_ver = sp.run([BIN, 'verify', root / 'journal.jsonl'], env={'PATH': ''}, capture_output=True)
    assert bad_ver.returncode != 0, 'versioned journal with prohibited grant must fail replay'
    del rows[0]['event']['Code']['0']['Begin']['version']
    rows[0]['event']['Code']['0']['Begin']['work']['edit_paths'] = ['oauth.json', 'src/passwd.py']
    (root / 'journal.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    sp.run([BIN, 'verify', root / 'journal.jsonl'], env={'PATH': ''}, capture_output=True, check=True)

    # 5. Research resume --json must be rejected cleanly before printing or executing pending work.
    completed_research = root / 'visits_done.jsonl'
    sample = (BIN.parent / 'examples/visits.jsonl').read_bytes()
    completed_research.write_bytes(sample)
    completed_research.chmod(0o600)
    bad_done = sp.run([FIXTURE, 'resume', completed_research, '--json'], capture_output=True, text=True)
    assert bad_done.returncode != 0 and '--json' in bad_done.stderr and not bad_done.stdout, bad_done

    pending_research = root / 'visits_pending.jsonl'
    pending_rows = sample.splitlines(keepends=True)[:2]
    pending_research.write_bytes(b''.join(pending_rows))
    pending_research.chmod(0o600)
    marker_file = root / 'research_ran'
    (root / 'responses').write_text(f'''#!{sys.executable}
import pathlib
pathlib.Path({str(marker_file)!r}).write_text('ran')
''')
    (root / 'responses').chmod(0o700)
    bad_pending = sp.run([FIXTURE, 'resume', pending_research, '--json'],
                         env=dict(PATH=str(root), HOME=str(root)), capture_output=True, text=True)
    assert bad_pending.returncode != 0 and '--json' in bad_pending.stderr and not bad_pending.stdout, bad_pending
    assert not marker_file.exists(), 'research resume --json must fail before executing pending work'


def euler_py_poison_and_stderr(root):
    sys.path.insert(0, str(BIN.parent / 'integrations'))
    try:
        import euler
    finally:
        sys.path.pop(0)
    old_home, old_bin = os.environ.get('HOME'), euler.EULER
    work = root / 'work'
    work.mkdir()
    try:
        os.environ['HOME'] = str(root)
        stub = root / 'failing_euler'
        # Write >4 KiB of noise before the final diagnostic to verify EOF-relative tail reading.
        stub.write_text('#!/usr/bin/env python3\nimport sys\nsys.stderr.write("x" * 6000 + "\\nboom-tail-detail\\n"); sys.stderr.flush()\nsys.exit(1)\n')
        stub.chmod(0o755)
        euler.EULER = stub
        with euler.Session(cwd=work) as s:
            try:
                s.call('status')
                raise AssertionError('expected RuntimeError')
            except RuntimeError as exc:
                assert 'boom-tail-detail' in str(exc), exc
            try:
                s.call('status')
                raise AssertionError('expected poisoned session error')
            except RuntimeError as exc:
                assert 'reopen journal' in str(exc), exc
        # Malformed JSON reply must also poison the session.
        bad_json = root / 'bad_json_euler'
        bad_json.write_text('#!/usr/bin/env python3\nimport sys\nsys.stdin.readline()\nprint("not-json", flush=True)\nsys.stdin.read()\n')
        bad_json.chmod(0o755)
        euler.EULER = bad_json
        with euler.Session(cwd=work) as s:
            try:
                s.call('status')
                raise AssertionError('expected malformed JSON error')
            except RuntimeError as exc:
                assert 'Malformed JSON' in str(exc), exc
            try:
                s.call('status')
                raise AssertionError('expected poisoned session after malformed JSON')
            except RuntimeError as exc:
                assert 'reopen journal' in str(exc), exc
    finally:
        euler.EULER = old_bin
        if old_home is None:
            os.environ.pop('HOME', None)
        else:
            os.environ['HOME'] = old_home


def provenance_hardening(root):
    # 1. verify rejects injected unknown fields on journal entries.
    sample = BIN.parent / 'examples/visits.jsonl'
    copy = root / 'visits.jsonl'
    rows = [json.loads(line) for line in sample.read_bytes().splitlines()]
    rows[4]['event']['Decide']['0']['injected'] = 'forged'
    copy.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    bad = sp.run([BIN, 'verify', copy], capture_output=True)
    assert bad.returncode != 0, 'verify must reject unknown fields'

    # 2. verify prints accurate citation visibility summary and Trace keeps response_id & model.
    ok = sp.run([BIN, 'verify', sample], capture_output=True, text=True, check=True)
    assert 'citation visibility' in ok.stdout
    setup(root, DONE)
    with server(root) as p:
        start(p)
        stopped(p, 'complete')
    entries = [json.loads(line) for line in (root / 'journal.jsonl').read_bytes().splitlines()]
    proposal = next(e for e in entries if 'Proposal' in e['event']['Code']['0'])
    assert proposal['trace']['response_id'] == 'r1' and proposal['trace']['model'] == 'gpt-6.3-astra'
    assert entries[0]['event']['Code']['0']['Begin']['version'] == '0.1.0-alpha.3'

    # 3. Replay rejects impossible usage (cached_tokens > input_tokens) AND mismatched Trace.model.
    proposal['trace']['usage'] = dict(input_tokens=5, output_tokens=2, input_tokens_details=dict(cached_tokens=9))
    (root / 'journal.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in entries))
    bad_usage = sp.run([BIN, 'verify', root / 'journal.jsonl'], capture_output=True)
    assert bad_usage.returncode != 0

    del proposal['trace']['usage']
    proposal['trace']['model'] = 'gpt-other-model'
    (root / 'journal.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in entries))
    bad_model = sp.run([BIN, 'verify', root / 'journal.jsonl'], capture_output=True)
    assert bad_model.returncode != 0


def acp_cancel_and_umask(root):
    # Cancel during approval must verify workspace and not wedge the session (both prompt AND resume must succeed);
    # 0775 user-private-group ancestor dirs must work while shared groups and POSIX ACLs are rejected.
    # Mock account/group/xattr lookups so the test is independent of host account configuration.
    sys.path.insert(0, str(BIN.parent / 'integrations'))
    try:
        import acp_history
        from acp_history import _private_group, _runs
    finally:
        sys.path.pop(0)

    uid, gid = os.getuid(), os.getgid()
    Pw = lambda name, g: type('Pw', (), dict(pw_name=name, pw_gid=g))()
    Gr = lambda name, mem: type('Gr', (), dict(gr_name=name, gr_mem=mem))()
    orig_pwuid = acp_history.pwd.getpwuid
    orig_pwall = acp_history.pwd.getpwall
    orig_grgid = acp_history.grp.getgrgid
    orig_listxattr = acp_history.os.listxattr
    old_home = os.environ.get('HOME')
    try:
        os.environ['HOME'] = str(root)
        share = root / '.local/share'
        share.mkdir(parents=True)
        share.chmod(0o775)
        acp_history.pwd.getpwuid = lambda u: Pw('alice', gid)
        acp_history.pwd.getpwall = lambda: [Pw('alice', gid)]
        acp_history.grp.getgrgid = lambda g: Gr('alice', [])
        acp_history.os.listxattr = lambda p, follow_symlinks=False: []

        # Positive: true user-private group with no extended ACL succeeds.
        assert _private_group(gid)
        assert not _private_group(gid + 1)
        acp_dir = _runs()
        assert acp_dir.is_dir() and (acp_dir.stat().st_mode & 0o077) == 0

        # Negative 1: another user shares the primary group GID.
        acp_history.pwd.getpwall = lambda: [Pw('alice', gid), Pw('bob', gid)]
        assert not _private_group(gid)
        try:
            _runs()
            raise AssertionError('expected shared primary group rejection')
        except ValueError:
            pass
        acp_history.pwd.getpwall = lambda: [Pw('alice', gid)]

        # Negative 2: group name does not match user (e.g. shared "users" group).
        acp_history.grp.getgrgid = lambda g: Gr('users', [])
        assert not _private_group(gid)
        acp_history.grp.getgrgid = lambda g: Gr('alice', [])

        # Negative 3: extended POSIX ACL on group-writable ancestor is rejected.
        acp_history.os.listxattr = lambda p, follow_symlinks=False: ['system.posix_acl_access']
        try:
            _runs()
            raise AssertionError('expected extended POSIX ACL rejection')
        except ValueError:
            pass
    finally:
        acp_history.pwd.getpwuid = orig_pwuid
        acp_history.pwd.getpwall = orig_pwall
        acp_history.grp.getgrgid = orig_grgid
        acp_history.os.listxattr = orig_listxattr
        if old_home is None:
            os.environ.pop('HOME', None)
        else:
            os.environ['HOME'] = old_home

    # Native cancel at approval must reject wrong workspace directory before mutating journal.
    setup(root, EDIT, DONE)
    other_cwd = root / 'other_work'
    other_cwd.mkdir()
    with server(root) as p:
        start(p)
        stopped(p, 'approval')
    with server(root, cwd=other_cwd) as p:
        call(p, 'cancel', error='original working directory')

    # Native cancel at approval from the original workspace transitions cleanly so BOTH resume AND prompt succeed.
    with server(root) as p:
        after_cancel = call(p, 'cancel')
        assert after_cancel['state'] == 'ready' and after_cancel['stop_reason'] == 'cancelled'
        call(p, 'resume')
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer']

    (root / 'journal.jsonl').unlink()
    (root / 'calls').unlink()
    with server(root) as p:
        start(p)
        stopped(p, 'approval')
        after_cancel = call(p, 'cancel')
        assert after_cancel['state'] == 'ready' and after_cancel['stop_reason'] == 'cancelled'
        call(p, 'prompt', dict(prompt='Do something else', cursor=after_cancel['cursor']))
        done = stopped(p, 'complete')
        assert done['answer'] == DONE['answer']

    # ACP run_turn must allow a rephrased follow-up after an in-budget settled refusal,
    # while keeping uncertain early refusals blocked.
    import asyncio
    sys.path.insert(0, str(BIN.parent / 'integrations'))
    try:
        import acp_turn
        import euler as euler_mod
    finally:
        sys.path.pop(0)
    old_bin, old_path = euler_mod.EULER, os.environ.get('PATH')
    try:
        euler_mod.EULER = FIXTURE
        os.environ['PATH'] = str(root)
        # 1. Settled refusal with usage -> follow-up prompt succeeds in same ACP session.
        (root / 'journal.jsonl').write_text('')
        ref_msg = dict(id='m', type='message', status='completed', role='assistant',
                       content=[dict(type='refusal', refusal='policy')])
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.completed', response=dict(id='ra1', status='completed',
      model=sys.argv[2], output=[{ref_msg!r}], usage=dict(input_tokens=5, output_tokens=2)))))
''')
        (root / 'responses').chmod(0o700)
        opts = dict(model='gpt-6.3-astra', thinking='high')
        with euler_mod.Session(root / 'journal.jsonl', cwd=root / 'work') as sess:
            async def run_acp_refusal():
                updates = []
                async def ask(_): return True
                try:
                    await acp_turn.run_turn(sess, 'First prompt', lambda **kw: updates.append(kw), ask, opts, lambda: None)
                    raise AssertionError('expected refusal error')
                except RuntimeError as exc:
                    assert 'did not complete' in str(exc), exc
                assert any('Stopped: refused' in u.get('content', {}).get('text', '') for u in updates), updates
                (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
msg = dict(id='m', type='message', status='completed', role='assistant',
           content=[dict(type='output_text', text=json.dumps({DONE!r}))])
print(json.dumps(dict(type='response.completed', response=dict(id='ra2', status='completed',
      model=sys.argv[2], output=[msg]))))
''')
                (root / 'responses').chmod(0o700)
                stop_reason = await acp_turn.run_turn(sess, 'Rephrased prompt', lambda **kw: updates.append(kw), ask, opts, lambda: None)
                assert stop_reason == 'end_turn', stop_reason
            asyncio.run(run_acp_refusal())

        # 2. Uncertain early refusal (no usage -> state=unknown) -> ACP must keep follow-up blocked.
        (root / 'journal.jsonl').write_text('')
        (root / 'responses').write_text(f'''#!{sys.executable}
import json, sys
sys.stdin.read()
print(json.dumps(dict(type='response.refusal.delta')))
''')
        (root / 'responses').chmod(0o700)
        with euler_mod.Session(root / 'journal.jsonl', cwd=root / 'work') as sess:
            async def run_acp_uncertain():
                async def ask(_): return True
                try:
                    await acp_turn.run_turn(sess, 'Uncertain refusal', lambda **kw: None, ask, opts, lambda: None)
                    raise AssertionError('expected stream error')
                except RuntimeError:
                    pass
                try:
                    await acp_turn.run_turn(sess, 'Should stay blocked', lambda **kw: None, ask, opts, lambda: None)
                    raise AssertionError('expected blocked follow-up after uncertain refusal')
                except RuntimeError as exc:
                    assert 'not ready' in str(exc), exc
            asyncio.run(run_acp_uncertain())
    finally:
        euler_mod.EULER = old_bin
        if old_path is None:
            os.environ.pop('PATH', None)
        else:
            os.environ['PATH'] = old_path


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    signal.alarm(60)
    for case in (headless_cli, active_journal_and_file_edge_cases, run_env_wrapper_tail_and_timeout,
                 final_edit_on_last_call, invalid_action_checkpoint, budget_continuation,
                 provenance_hardening, acp_cancel_and_umask, euler_py_poison_and_stderr):
        with tempfile.TemporaryDirectory() as tmp:
            case(Path(tmp).resolve())
    print('PASS: low-friction headless CLI, EULER_EXEC, head+tail, timeouts, budget continuation, provenance, ACP recovery')
