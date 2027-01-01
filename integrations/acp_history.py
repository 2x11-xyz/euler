"""Private ACP journals. Only native, locked events are used for history."""
from contextlib import ExitStack
from datetime import datetime, timezone
import errno
import fcntl
import grp
import json
import os
import pwd
from pathlib import Path
import re
import secrets
import stat

from acp_turn import render_event
from euler import Session, _workspace


_ID = re.compile(r'acp-[0-9a-f]{32}')


def _has_extended_acl(path):
    try:
        attrs = os.listxattr(path, follow_symlinks=False)
    except OSError as exc:
        return exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP)
    return 'system.posix_acl_access' in attrs or 'system.posix_acl_default' in attrs


def _private_group(gid):
    if gid != os.getgid():
        return False
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
        group = grp.getgrgid(gid)
    except KeyError:
        return False
    return (group.gr_name == user and
            all(member == user for member in group.gr_mem) and
            all(pw.pw_name == user for pw in pwd.getpwall() if pw.pw_gid == gid))


def _runs():
    # Older installations or Linux umask 0002 user-private-group setups can have
    # 0755/0775 ancestor directories. Keep the ACP directory itself 0700 and reject
    # world-writable, shared-group-writable, or POSIX-ACL-bearing ancestors.
    path = Path.home()
    for name in ('', '.local', 'share', 'euler', 'runs', 'acp'):
        path = path / name
        if name:
            path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('Unsafe Euler history directory')
        if name == 'acp':
            if (info.st_mode & 0o077) or _has_extended_acl(path):
                raise ValueError('Unsafe Euler history directory')
        else:
            if info.st_mode & 0o002:
                raise ValueError('Unsafe Euler history directory')
            if (info.st_mode & 0o020) and (_has_extended_acl(path) or not _private_group(info.st_gid)):
                raise ValueError('Unsafe Euler history directory')
    return path


def new_session(cwd):
    cwd = _workspace(cwd)
    sid = 'acp-' + secrets.token_hex(16)
    journal = _runs() / (sid + '.jsonl')
    with open(journal, 'xb', opener=lambda p, flags: os.open(p, flags, 0o600)) as created:
        with ExitStack() as stack:
            session = stack.enter_context(Session(journal, cwd=cwd))
            if session.call('status')['cursor'] or not os.path.samestat(os.fstat(created.fileno()), journal.lstat()):
                raise ValueError
            stack.pop_all()
            return sid, session


def _private(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
            info.st_mode & 0o077 or info.st_nlink != 1 or not info.st_size):
        raise ValueError
    return info


def _event(session, cursor):
    return session.call('event', id=cursor)['event']['Code']['0']


def list_sessions(cwd):
    # Metadata only: don't spawn a provider host, sync, or take an exclusive
    # lock for every chat. The native reader validates the full log on load.
    cwd = _workspace(cwd)
    root = cwd.stat()
    identity = f'{root.st_dev}:{root.st_ino}:{cwd}'
    sessions = []
    for journal in _runs().glob('acp-*.jsonl'):
        if not _ID.fullmatch(journal.stem):
            continue
        try:
            before = _private(journal.lstat())
            with open(journal, 'rb', opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                info = _private(os.fstat(stream.fileno()))
                if not os.path.samestat(before, info):
                    continue
                begin = json.loads(stream.readline(1 << 20))['event']['Code']['0']['Begin']
                if begin['root'] != identity:
                    continue
                stream.seek(max(0, info.st_size - (1 << 20) - 1))
                tail = stream.read((1 << 20) + 1)
                if not tail.endswith(b'\n'):
                    continue
                last = json.loads(tail[:-1].rsplit(b'\n', 1)[-1])['event']['Code']['0']
                if 'Result' in last and isinstance(last['Result'], dict):
                    answer = last['Result'].get('answer')
                    if not isinstance(answer, str) or not answer:
                        continue
                elif last['Proposal']['action']['tool'] != 'finish':
                    continue
                if not isinstance(begin['prompt'], str):
                    continue
                title = ' '.join(begin['prompt'].split())[:100]
                updated = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
                sessions.append(dict(sessionId=journal.stem, cwd=str(cwd), title=title, updatedAt=updated))
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            continue
    return sorted(sessions, key=lambda item: item['updatedAt'], reverse=True)


def load_session(sid, cwd, current=None):
    if not _ID.fullmatch(sid):
        raise FileNotFoundError
    cwd = _workspace(cwd)
    journal = _runs() / (sid + '.jsonl')
    updates = []

    def update(**fields):
        updates.append(fields)

    def message(role, text):
        update(sessionUpdate=role + '_message_chunk', content=dict(type='text', text=text))

    with ExitStack() as stack:
        if current is not None:
            session = current
            if session._cwd != cwd:
                raise ValueError
            if not session.call('status')['cursor']:
                return session, None, updates
            before = _private(journal.lstat())
        else:
            before = _private(journal.lstat())
            session = stack.enter_context(Session(journal, cwd=cwd))
        status = session.call('status')
        if status['state'] != 'complete':
            raise ValueError
        cursor = status['cursor']
        begin = _event(session, 1)['Begin']
        root = cwd.stat()
        if (not os.path.samestat(before, _private(journal.lstat())) or session._cwd != cwd or
                begin['root'] != f'{root.st_dev}:{root.st_ino}:{cwd}'):
            raise ValueError
        profile = begin['profile']
        options = dict(model=profile['model'].removeprefix('openai/'), thinking=profile['thinking'])
        message('user', begin['prompt'])
        pending = None
        for index in range(2, cursor + 1):
            event = _event(session, index)
            if 'Turn' in event:
                message('user', event['Turn']['prompt'])
            else:
                pending = render_event(index, event, session._cwd, pending, update)
        # Transfer the live native lock to the caller only after successful replay.
        stack.pop_all()
        return session, options, updates
