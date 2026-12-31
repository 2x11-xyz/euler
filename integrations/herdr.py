#!/usr/bin/env python3
"""Run one Euler prompt from the workspace in a Herdr pane."""
import json
import os
import signal
import subprocess as sp
import sys
import termios
import time


if __package__:
    from .euler import Session
else:
    from euler import Session


def report(state=None):
    args = [os.environ['HERDR_BIN_PATH'], 'pane', 'report-agent' if state else 'release-agent',
            os.environ['HERDR_PANE_ID'], '--source', 'euler', '--agent', 'euler',
            '--seq', str(time.time_ns())]
    if state:
        args.extend(['--state', state])
    try:
        sp.run(args, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=1)
    except (OSError, sp.TimeoutExpired):
        pass  # A sidebar failure must not interrupt the run.


def safe(text):
    return ''.join(c if c.isprintable() or c == '\n' else ascii(c)[1:-1] for c in text)


def run(call, prompt):
    status = call('start', prompt=prompt)
    cursor = 0
    pending = None
    while True:
        # A whole action may have completed between status polls.
        while cursor < status['cursor']:
            cursor += 1
            event = call('event', id=cursor)['event']['Code']['0']
            if 'Proposal' in event:
                action = event['Proposal']['action']
                if action['tool'] in ('edit', 'run'):
                    pending = cursor
                    action.pop('on_success', None)
                    print(f'Action #{cursor}:', json.dumps(action, indent=2), flush=True)
            elif pending and 'Result' in event:
                print(f'Result for #{pending}:', json.dumps(event['Result']['output']), flush=True)
                pending = None
            elif 'Denied' in event:
                pending = None
        state = status['state']
        if state == 'running':
            time.sleep(0.2)
            status = call('status')
        elif state == 'approval':
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                sys.exit('Approvals require an interactive terminal.')
            if pending != cursor:
                sys.exit('Missing matching proposal.')
            report('blocked')
            termios.tcflush(sys.stdin, termios.TCIFLUSH)  # Discard typeahead from earlier prompts.
            allow = input('Approve this action? Type yes to allow, Enter to deny: ') == 'yes'
            report('working')
            status = call('approve' if allow else 'deny', token=status['token'])
        elif state == 'complete':
            print(safe(call('results')['answer']), flush=True)
            report('idle')
            return
        elif state == 'unknown':
            report('unknown')
            if status.get('stop_reason'):
                print('Stopped:', safe(status['stop_reason']), file=sys.stderr)
            if not status.get('proposal'):
                sys.exit('Model call interrupted. A retry may cost quota: euler resume JOURNAL --retry-uncertain')
            sys.exit('Action outcome unknown. Inspect the workspace before using euler resume.')
        else:
            sys.exit(safe(status.get('failure') or 'Euler stopped before completing the task.'))


def main():
    if len(sys.argv) != 2 or sys.argv[1] in ('-h', '--help') or not sys.argv[1].strip():
        sys.exit('Usage: integrations/herdr.py "one prompt"')
    if os.getenv('HERDR_ENV') != '1' or not all(os.getenv(k) for k in (
            'HERDR_BIN_PATH', 'HERDR_PANE_ID', 'HERDR_SOCKET_PATH')):
        sys.exit('Run inside a Herdr pane, or use euler directly.')
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, signal.default_int_handler)

    try:
        with Session() as session:
            print('Journal:', ascii(str(session.journal)), file=sys.stderr)
            report('working')
            run(session.call, sys.argv[1])
    except (EOFError, KeyboardInterrupt):
        sys.exit(130)
    finally:
        report()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, RuntimeError, termios.error) as error:
        sys.exit(safe(str(error)))
