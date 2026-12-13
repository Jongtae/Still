"""STEWARD-WORKSPACE-01 (#1833): an entrusted line's research workspace and its background code jobs.

Secretary Agency Contract, *Entrusted stewardship*, As built (#1833).  C16: nothing here knows what a line
is about.  The owner's AI writes the code; Still only removes the blocker that a run of a line could keep
nothing between runs and could not run longer than ``code_run.MAX_SECONDS``.

- **Workspace.** Each line has one directory in Still's own data area (``<store root>/line-workspaces/<line>/files``).
  Only a ``code_run`` of that line's own Work may read and write it (the sandbox's ``allowRead``/``allowWrite``);
  the parent directory, and so every other line's workspace, stays read-denied.  It is bounded: ``MAX_BYTES``
  and ``MAX_ENTRIES`` (extended attributes count), checked when a run starts, every ``POLL_SECONDS`` while it goes
  and after it, plus a per-file size limit (``RLIMIT_FSIZE``) on the run's process.  A run that would grow a full
  workspace is stopped with a clear refusal; a run may always shrink it; what a run created or grew past its budget
  is taken back when it ends, so an overshoot never stays.
- **The directory itself stays Still's.** A run can change the directory's contents, never the directory: the
  sandbox protects it from removal, rename and replacement (``PIN``), and every granted directory is checked by
  device and inode right before a sandbox starts.  A Still-owned directory that is not a real one is replaced and
  the line's next run is told once.
- **Host reads never follow a link.** Still walks, scans and removes the directory through file descriptors
  opened with ``O_NOFOLLOW``; it never writes into it.
- **Secrets stay where the set allows them (C17 case 1).** A run that named a secret set has the set's
  ``in_code`` values as real values.  A file that run left with such a value, or a stored state value, is
  removed after the run, so a later run that reaches other hosts cannot carry it out.
- **Packages.** A run's pinned packages are installed once per workspace through the existing install path
  (wheels only, PyPI only, ``INSTALL_SECONDS``), kept as a read-only environment (``ENV_MAX_BYTES``, at most
  ``MAX_ENVS`` per line, least recently used first out).
- **Background jobs.** A run of an active line may start one job (``code_run background``): its own time and
  output budget, no network, no secret, the same workspace.  The owner, the line's stop and forgetting the
  line cancel it, signalled once their transaction committed; every process of its sandbox ends with it
  (``sandbox_reap``).  A restart marks it interrupted and never runs it again; a job of another live Still
  process keeps its lease (heartbeat and process id).  Each state is Evidence
  (``tool_events`` ``line_job``), never with code or output.  The line's next run is told how it ended.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import threading
import time
import uuid

from .code_run import CodeRunError
from .messages import msg

ROOT = 'line-workspaces'
FILES, ENVS, SEALED = 'files', 'envs', 'sealed'
#: The record of a long combination's sets beside its digest-named sealed folder.
SEALED_SETS = '.sets.json'
#: Review fix 10 on #1848: a long combination's sealed folder is named by this prefix and its digest.  ``_`` never
#: appears in a set's name (``SET_NAME``), so no combination of sets is ever read as a digest name.  Folders an earlier
#: version named ``h@<digest>`` (with their ``.sets.json``) are renamed on first use.
HASHED, OLD_HASHED = '_h@', 'h@'
#: Review fix 1 on #1848: a name inside each directory a run may write that no sandbox may create, write, rename or
#: remove.  On macOS, sandbox-runtime protects a write-denied path's directory and every ancestor of it from being
#: removed, renamed or created (``file-write-unlink``/``file-write-create`` on each as a literal), so the run's
#: writable directory itself can be neither removed nor swapped for a link; only its contents can change.  On Linux
#: the directory is a bind mount in the sandbox, which cannot be removed or renamed there (EBUSY).
PIN = '.still-pin'
#: Review fix 2 on #1848: what Still repaired in a line's workspace, told once to the line's next run.
REPAIRED = '.repaired.json'
#: A secret set's name as a directory name (``api_requests.NAME``).
SET_NAME = re.compile(r'[a-z0-9]+(-[a-z0-9]+)*\Z')
MAX_BYTES = 1024 ** 3
MAX_ENTRIES = 50_000
#: A per-file write limit is never set below this, so a run of a full workspace can still write small files
#: elsewhere (its own temporary folder) while it deletes.
MIN_FILE_LIMIT = 1024 ** 2
ENV_MAX_BYTES = 2 * 1024 ** 3
MAX_ENVS = 3
JOB_MAX_SECONDS = 2 * 3600
JOB_DEFAULT_SECONDS = 1800
JOB_OUTPUT_BYTES = 64 * 1024
#: What a job row keeps of each output stream (its end), and what a run is told of it.
JOB_KEPT_CHARS, JOB_TOLD_CHARS = 8000, 1500
MAX_RUNNING_PER_LINE, MAX_RUNNING = 1, 2
MAX_JOBS_KEPT = 50
POLL_SECONDS = 2
STATE_SECONDS = 5
#: Review fix 8 on #1848: a running job's row carries a heartbeat; another Still process marks it interrupted only
#: once the heartbeat is older than ``LEASE_SECONDS`` or the process that runs it is gone.
HEARTBEAT_SECONDS, LEASE_SECONDS = 15, 90
SCAN_CHUNK = 1024 ** 2
MIN_SECRET_CHARS = 8
LINE_ID = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
RUNNING, FINISHED, FAILED, TIMED_OUT, CANCELLED, INTERRUPTED = (
    'running', 'finished', 'failed', 'timed_out', 'cancelled', 'interrupted')
ENDED = (FINISHED, FAILED, TIMED_OUT, CANCELLED, INTERRUPTED)
#: Evidence rows (``tool_events.tool``) of a job's start and end.
EVENT = 'line_job'
#: This Still process.  A job row another process left ``running`` was cut off by a restart (C8).
PROCESS = uuid.uuid4().hex

DDL = '''
CREATE TABLE IF NOT EXISTS line_jobs(
  id TEXT PRIMARY KEY, line_id TEXT NOT NULL, work_id TEXT NOT NULL, start_key TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL, code_digest TEXT NOT NULL, packages TEXT NOT NULL, timeout_seconds INTEGER NOT NULL,
  output_bytes INTEGER NOT NULL, process TEXT NOT NULL, created REAL NOT NULL, finished REAL,
  exit_status INTEGER, timed_out INTEGER, stdout TEXT, stderr TEXT, reason TEXT, cancel_reason TEXT,
  told TEXT, heartbeat REAL, pid INTEGER);
CREATE INDEX IF NOT EXISTS line_jobs_line ON line_jobs(line_id, state);
CREATE TABLE IF NOT EXISTS line_workspace_envs(
  line_id TEXT NOT NULL, digest TEXT NOT NULL, packages TEXT NOT NULL, bytes INTEGER NOT NULL,
  created REAL NOT NULL, used REAL NOT NULL, PRIMARY KEY(line_id, digest));
'''

_events, _events_lock = {}, threading.Lock()
#: job -> (line, Event set once the job's sandbox has ended and its workspace cleanup is done), in this process.
_quiet = {}
_env_lock = threading.Lock()
_env_locks = {}
#: #1833 (Codex P1): lines with a run holding secret values in progress, in this process.  A background job of
#: the line neither starts nor runs beside one, so it never reads a value before that run's cleanup.
_secret_runs, _secret_lock = {}, threading.Lock()
#: The databases whose tables exist already (created once per process and database file).
_schemas = set()


def _refuse(key, code, **values):
    return CodeRunError(msg(key, **values), code)


def ensure_schema(store):
    path = getattr(store, 'path', None)
    try:
        # The file's identity too: a database replaced at the same path (a restore) has its tables created again.
        key = (str(path), os.stat(path).st_ino) if path else None
    except OSError:
        key = None
    if key is not None and key in _schemas:
        return
    with store.db() as db:
        db.executescript(DDL)
        # A table an earlier build of #1833 created has no lease columns yet.
        columns = {row[1] for row in db.execute('PRAGMA table_info(line_jobs)')}
        for column, kind in (('heartbeat', 'REAL'), ('pid', 'INTEGER')):
            if column not in columns:
                db.execute(f'ALTER TABLE line_jobs ADD COLUMN {column} {kind}')
    if key is not None:
        _schemas.add(key)


def _has_jobs(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_jobs'").fetchone() is not None


def _mb(value):
    return round(value / 1024 ** 2, 1)


# -- directories -----------------------------------------------------------------------------------------------

def root(store):
    """Still's own directory of line workspaces, created owner-only; a link or a file there is refused."""
    path = Path(os.path.realpath(store.root)) / ROOT
    path.mkdir(mode=0o700, exist_ok=True)
    _real_dir(path)
    return path


def _real_dir(path):
    try:
        info = os.lstat(path)
    except OSError:
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable') from None
    if not stat.S_ISDIR(info.st_mode):
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')


def _line_dir(store, line_id, create=True):
    """The line's directory, with its ``files``, ``envs`` and ``sealed`` directories as real directories.

    ``create=False`` (a background job): a workspace that is gone is never brought back.  Review fix 2 on #1848:
    a Still-owned directory that is not a real directory (a dangling or foreign link, a file) is taken out without
    following it, set aside and erased, and an empty directory takes its place; the line's next run is told once.
    """
    if not isinstance(line_id, str) or not LINE_ID.match(line_id):
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')
    top = root(store)
    base = top / line_id
    if not create and not os.path.lexists(base):
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')
    repaired = []
    _ensure_dir(top, line_id, repaired)
    for name in (FILES, ENVS, SEALED):
        _ensure_dir(base, name, repaired)
    if repaired:
        _note_repaired(base, repaired)
    return base


def _ensure_dir(parent, name, repaired=None):
    """``parent/name`` as a real directory Still owns: created, or repaired when something else is there."""
    path = Path(parent) / name
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISDIR(info.st_mode):
        aside = Path(parent) / f'.quarantine-{uuid.uuid4().hex[:12]}'
        # rename never follows the name it moves: a link moves as the link.
        os.rename(path, aside)
        erase(aside)
        if repaired is not None:
            repaired.append(name)
        info = None
    if info is None:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    _real_dir(path)
    return path


def _note_repaired(base, names):
    """Keep what was repaired for the line's next run (in the line's directory, which no run may read or write)."""
    target = Path(base) / REPAIRED
    try:
        with open(target, encoding='utf-8') as handle:
            before = json.load(handle)
    except (OSError, ValueError):
        before = []
    if os.path.islink(target):
        os.unlink(target)
    data = sorted({*(before if isinstance(before, list) else []), *names})
    tmp = Path(base) / f'.repaired-{uuid.uuid4().hex[:8]}'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(data, handle)
    os.replace(tmp, target)


def take_repaired(store, line_id):
    """What Still repaired in the line's workspace since a run was last told; told once."""
    target = Path(os.path.realpath(store.root)) / ROOT / line_id / REPAIRED
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return []
    try:
        with os.fdopen(fd, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = []
    try:
        os.unlink(target)
    except OSError:
        pass
    return [name for name in data if isinstance(name, str)] if isinstance(data, list) else []


def identity(path):
    """``(dev, inode)`` of a real directory at exactly ``path`` (its real path), else a refusal."""
    path = str(path)
    try:
        info = os.lstat(path)
    except OSError:
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable') from None
    if not stat.S_ISDIR(info.st_mode) or os.path.realpath(path) != path:
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')
    return info.st_dev, info.st_ino


def verify_identities(pinned):
    """Review fix 1(b,c) on #1848: each granted path is still the very directory Still made, by device and inode,
    and its real path is its own spelling; else the run is refused before its sandbox starts."""
    for path, dev, ino in pinned:
        if identity(path) != (dev, ino):
            raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')


def clear_pin(directory):
    """No entry may stand at a write root's pin before a sandbox protects it (one left by an older build goes)."""
    target = Path(directory) / PIN
    if os.path.lexists(target):
        erase(target)
    if os.path.lexists(target):
        raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')


#: ``_open_dir``'s answer for a directory that exists but cannot be opened.
BLOCKED = -1
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _open_child(fd, part, repair):
    """Open directory ``part`` under ``fd`` without following a link.

    ``repair`` (Codex P1 on #1848): a directory the code made untraversable (``chmod 0``) is given its owner's
    permissions back first, so cleanup sees inside it.  Only a real directory is changed, checked without
    following a link; the code that made it has ended.
    """
    try:
        return os.open(part, _DIR_FLAGS, dir_fd=fd)
    except PermissionError:
        if not repair:
            raise
        _chmod_dir_nofollow(fd, part)
        return os.open(part, _DIR_FLAGS, dir_fd=fd)


def _chmod_dir_nofollow(fd, part):
    """Give directory ``part`` under ``fd`` its owner's permissions back, never through a link (Codex P1 on #1848).

    The code may still be running and may swap the directory for a link at any moment, so the change itself must
    not follow one: ``fchmodat(AT_SYMLINK_NOFOLLOW)`` where the platform has it (macOS), else the directory is
    opened with ``O_PATH | O_NOFOLLOW | O_DIRECTORY`` (which needs no permission and can only be that directory)
    and changed through its descriptor (Linux).  Where neither exists the directory is left as it is.
    """
    try:
        os.chmod(part, 0o700, dir_fd=fd, follow_symlinks=False)
        return
    except (NotImplementedError, ValueError, OSError) as exc:
        # Linux has no fchmodat(AT_SYMLINK_NOFOLLOW): Python refuses the combination (ValueError) or the call fails.
        if isinstance(exc, OSError) and exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
            raise
    o_path = getattr(os, 'O_PATH', None)
    if o_path is None:
        raise PermissionError(errno.EACCES, 'cannot repair the directory without following a link')
    handle = os.open(part, o_path | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
    try:
        os.chmod(f'/proc/self/fd/{handle}', 0o700)
    finally:
        os.close(handle)


def _open_dir(top, parts, repair=False):
    """A directory descriptor for ``parts`` under descriptor ``top``, never through a link.

    None when gone (or not a directory), ``BLOCKED`` when it exists but cannot be opened.
    """
    fd = os.dup(top)
    try:
        for part in parts:
            child = _open_child(fd, part, repair)
            os.close(fd)
            fd = child
        return fd
    except (FileNotFoundError, NotADirectoryError):
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        return BLOCKED


_xattr_calls = None


def _xattr_size(path, name):
    """The size of one extended attribute of ``path`` (never following a link), without reading its value."""
    global _xattr_calls
    if _xattr_calls is None:
        import ctypes
        import ctypes.util
        try:
            libc = ctypes.CDLL(ctypes.util.find_library('c') or None, use_errno=True)
            if sys.platform == 'darwin':
                call = libc.getxattr
                call.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                                 ctypes.c_uint32, ctypes.c_int]
                call.restype = ctypes.c_ssize_t
                _xattr_calls = lambda p, n: call(p, n, None, 0, 0, 0x0001)  # noqa: E731 - XATTR_NOFOLLOW
            else:
                call = libc.lgetxattr
                call.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t]
                call.restype = ctypes.c_ssize_t
                _xattr_calls = lambda p, n: call(p, n, None, 0)  # noqa: E731
        except (OSError, AttributeError):
            _xattr_calls = False
    if _xattr_calls:
        size = _xattr_calls(os.fsencode(path), os.fsencode(name))
        if size >= 0:
            return size
    try:
        return len(os.getxattr(path, name, follow_symlinks=False))
    except OSError:
        return 0


def xattr_bytes(path):
    """Review fix 9 on #1848: the bytes of every extended attribute of ``path`` (a resource fork is one), never
    following a link.  Code may write them wherever it may write, so they count to the workspace's cap."""
    try:
        names = os.listxattr(path, follow_symlinks=False)
    except (OSError, AttributeError):
        return 0
    return sum(len(os.fsencode(name)) + _xattr_size(path, name) for name in names)


def walk(path, limit=None, repair=True):
    """``(bytes, entries, marks)`` under ``path``, read through descriptors that never follow a link.

    ``marks`` maps each entry's relative path to ``(kind, size, mtime_ns, inode, ctime_ns, xattr_bytes)``.  A regular
    file counts its apparent size (a sparse file counts in full), and every entry its extended attributes.  The walk
    stops past ``limit`` entries.  ``repair`` gives a
    directory the code made untraversable its owner's permissions back, so neither the size watch nor the cleanup
    can be hidden from; one that still cannot be opened is marked ``('x', ...)``, never equal to an earlier mark,
    so it always counts as changed.
    """
    try:
        top = os.open(path, _DIR_FLAGS)
    except PermissionError:
        if not repair:
            return 0, 1, {'.': ('x', object())}
        try:
            parent = os.open(os.path.dirname(os.path.abspath(path)), _DIR_FLAGS)
            try:
                _chmod_dir_nofollow(parent, os.path.basename(os.path.abspath(path)))
            finally:
                os.close(parent)
            top = os.open(path, _DIR_FLAGS)
        except OSError:
            return 0, 1, {'.': ('x', object())}
    except OSError:
        return 0, 0, {}
    total, marks, pending = 0, {}, [()]
    try:
        while pending:
            parts = pending.pop()
            fd = _open_dir(top, parts, repair)
            if fd is None:
                continue
            if fd == BLOCKED:
                marks['/'.join(parts) or '.'] = ('x', object())
                continue
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        rel = '/'.join((*parts, entry.name))
                        kind = 'd' if stat.S_ISDIR(info.st_mode) else 'f' if stat.S_ISREG(info.st_mode) \
                            else 'l' if stat.S_ISLNK(info.st_mode) else 'o'
                        extra = xattr_bytes(os.path.join(path, *parts, entry.name))
                        # ctime too: code can restore a file's mtime, never its ctime (Codex P1 on #1848).
                        marks[rel] = (kind, info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns, extra)
                        total += extra
                        if kind == 'f':
                            total += info.st_size
                        elif kind == 'd':
                            pending.append((*parts, entry.name))
                        if limit is not None and len(marks) > limit:
                            return total, len(marks), marks
            finally:
                os.close(fd)
    finally:
        os.close(top)
    return total, len(marks), marks


def _holds(data, values):
    return any(value in data for value in values)


def remove_secret_entries(path, rels, values, *, everything=False, failed=None):
    """Remove each entry in ``rels`` whose name, link target or content holds one of ``values``; the removed ones.

    Read through descriptors that never follow a link; a file is read in chunks that overlap by the longest value.
    ``everything``: the values are not known, so every entry in ``rels`` goes.  ``failed`` collects the entries
    that had to go and could not be removed.
    """
    values = sorted({value.encode('utf-8', 'surrogateescape') for value in values if isinstance(value, str) and len(value) >= MIN_SECRET_CHARS},
                    key=len, reverse=True)
    if not rels or not (values or everything):
        return []
    overlap = len(values[0]) if values else 0
    removed = []
    top = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Deepest first, so a directory's entries go before the directory itself.
        for rel in sorted(rels, key=lambda item: item.count('/'), reverse=True):
            parts = rel.split('/')
            parent = _open_dir(top, parts[:-1], repair=True)
            if parent is None:
                continue
            if parent == BLOCKED:
                if failed is not None:
                    failed.append(rel)
                continue
            name = parts[-1]
            try:
                # Codex P1 on #1848: a name that is not UTF-8 (surrogate escapes) is encoded as the filesystem has it.
                hit = everything or _holds(os.fsencode(rel), values)
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not hit and stat.S_ISLNK(info.st_mode):
                    hit = _holds(os.fsencode(os.readlink(name, dir_fd=parent)), values)
                elif not hit and stat.S_ISREG(info.st_mode):
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    with os.fdopen(fd, 'rb') as source:
                        tail = b''
                        while not hit:
                            chunk = source.read(SCAN_CHUNK)
                            if not chunk:
                                break
                            hit = _holds(tail + chunk, values)
                            tail = (tail + chunk)[-overlap:]
                if hit:
                    try:
                        _remove_at(parent, name, info)
                    except PermissionError:
                        # The code may have made the directory read-only; it is given its owner's permissions back.
                        os.fchmod(parent, 0o700)
                        _remove_at(parent, name, info)
                    removed.append(rel)
            except FileNotFoundError:
                continue
            except Exception:  # noqa: BLE001 - one entry never stops the rest of the cleanup
                # Unreadable as a plain file: it cannot be shown to hold nothing, so it goes too.
                try:
                    _remove_at(parent, name, os.stat(name, dir_fd=parent, follow_symlinks=False))
                    removed.append(rel)
                except FileNotFoundError:
                    pass
                except Exception:  # noqa: BLE001 - left for the caller to take out of reach
                    if failed is not None:
                        failed.append(rel)
            finally:
                os.close(parent)
    finally:
        os.close(top)
    return removed


def _remove_at(parent, name, info):
    if stat.S_ISDIR(info.st_mode):
        _remove_tree_at(parent, name)
    else:
        os.unlink(name, dir_fd=parent)


def _remove_tree_at(parent, name):
    fd = _open_child(parent, name, True)
    try:
        os.fchmod(fd, 0o700)
    except OSError:
        pass
    try:
        with os.scandir(fd) as entries:
            children = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
        for child, is_dir in children:
            if is_dir:
                _remove_tree_at(fd, child)
            else:
                os.unlink(child, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent)


def remove(store, line_id, wait=60):
    """Erase one line's workspace and installed packages (the owner deleted the line); the entries removed."""
    if not isinstance(line_id, str) or not LINE_ID.match(line_id):
        return 0
    base = Path(os.path.realpath(store.root)) / ROOT / line_id
    try:
        info = os.lstat(base)
    except FileNotFoundError:
        return 0
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(base)
        return 1
    entries = walk(base)[1]
    # Codex P1 on #1848: the line's jobs were told to stop; erase only once none of them can write again.
    if not wait_quiet(line_id, wait):
        raise WorkspaceNotErased(0, entries)
    left = erase(base)
    if left:
        # Codex P1 on #1848: what could not be erased is reported, never counted as erased.
        raise WorkspaceNotErased(entries - left, left)
    return entries


class WorkspaceNotErased(OSError):
    """Erasing a workspace left entries behind; ``erased`` and ``left`` count them."""

    def __init__(self, erased, left):
        super().__init__(f'{left} workspace entries could not be erased')
        self.erased, self.left = erased, left


def erase(path):
    """Remove the directory ``path`` and everything in it, never through a link; the entries left behind.

    Each directory gets its owner's permissions back before its entries go (the code may have made it read-only
    or untraversable), and the result is verified rather than assumed.
    """
    path = Path(path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 0
    try:
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(path)
        else:
            parent = os.open(path.parent, _DIR_FLAGS)
            try:
                _remove_tree_at(parent, path.name)
            finally:
                os.close(parent)
    except OSError:
        pass
    if not os.path.lexists(path):
        return 0
    return max(1, walk(path)[1])


# -- one run's view of the workspace ----------------------------------------------------------------------------

class Workspace:
    """One line's workspace as one sandboxed run (or job) uses it."""

    def __init__(self, store, line_id, clock=time.monotonic, *, create=True):
        self.store, self.line_id, self.clock = store, line_id, clock
        # ``create=False`` (a background job): an erased workspace is never brought back (Codex P1 on #1848).
        base = _line_dir(store, line_id, create=create)
        self.root = str(base.parent)
        self.base = str(base)
        self.files, self.envs, self.sealed_root = str(base / FILES), str(base / ENVS), str(base / SEALED)
        #: Review fix 1(b) on #1848: path -> (dev, inode) of each directory Still made or checked for this run.
        self._identities = {path: identity(path) for path in (self.base, self.files, self.envs, self.sealed_root)}
        self.before_bytes = self.before_entries = 0
        self._marks, self._sealed_marks, self._next = {}, {}, 0.0
        self.budget_bytes, self.budget_entries = MAX_BYTES, MAX_ENTRIES

    def _usage(self, limit=None):
        """``(bytes, entries, marks of the shared files, marks of the sealed folders)``: all of it counts to the cap."""
        used, entries, marks = walk(self.files, limit=limit)
        sealed_bytes, sealed_entries, sealed_marks = walk(self.sealed_root, limit=limit)
        return used + sealed_bytes, entries + sealed_entries, marks, sealed_marks

    def sealed(self, combination):
        """The one folder of exactly this combination of secret sets, each at its exact authority; created on first use.

        ``combination`` maps every set a run named to its authority fingerprint (Codex P1 on #1848, twice).  Only a
        run naming exactly the same sets, each as it is now, reaches the folder, and such a run reaches exactly the
        same hosts, so nothing written there can travel to a host the writing run could not reach.  A folder whose
        combination names one of these sets at another binding (the set was replaced or re-registered) is erased.
        """
        combination = dict(combination)
        if not combination or not all(isinstance(name, str) and SET_NAME.match(name) and isinstance(binding, str)
                                      and re.fullmatch(r'[a-z0-9]{1,64}', binding) for name, binding in combination.items()):
            raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')
        name = '+'.join(f'{set_name}@{combination[set_name]}' for set_name in sorted(combination))
        root = Path(self.sealed_root)
        hashed = len(name) > 240
        if hashed:
            # A long combination is named by its digest; its sets and bindings are kept beside it (Codex P2 on #1848),
            # where only Still writes (the sandbox may write inside the folder, never in the sealed root).
            name = HASHED + hashlib.sha256(name.encode()).hexdigest()
        self._migrate_hashed(root)
        for entry in root.iterdir():
            if entry.name == name or entry.name.endswith(SEALED_SETS):
                continue
            others = self._sealed_combination(root, entry.name)
            if others is None or any(others.get(set_name) not in (None, binding)
                                     for set_name, binding in combination.items()):
                erase(entry)
                try:
                    os.unlink(root / (entry.name + SEALED_SETS))
                except FileNotFoundError:
                    pass
        if hashed and not os.path.lexists(root / (name + SEALED_SETS)):
            fd = os.open(root / (name + SEALED_SETS), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w') as handle:
                json.dump(combination, handle, sort_keys=True)
        repaired = []
        path = _ensure_dir(root, name, repaired)
        if repaired:
            _note_repaired(self.base, [f'{SEALED}/{entry}' for entry in repaired])
        self._identities[str(path)] = identity(path)
        return str(path)

    @staticmethod
    def _migrate_hashed(root):
        """Review fix 10 on #1848: a digest-named folder an earlier build named ``h@<digest>`` takes its new name."""
        for entry in list(root.iterdir()):
            name = entry.name
            if (name.startswith(OLD_HASHED) and re.fullmatch(r'[0-9a-f]{64}', name[len(OLD_HASHED):])
                    and os.path.lexists(root / (name + SEALED_SETS))):
                new = HASHED + name[len(OLD_HASHED):]
                if os.path.lexists(root / new):
                    erase(entry)
                    os.unlink(root / (name + SEALED_SETS))
                    continue
                os.rename(root / (name + SEALED_SETS), root / (new + SEALED_SETS))
                os.rename(entry, root / new)

    @staticmethod
    def _sealed_combination(root, name):
        """``{set: binding}`` of an existing sealed folder, or None when it cannot be told (it is then retired)."""
        if name.startswith(HASHED):
            try:
                fd = os.open(root / (name + SEALED_SETS), os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, encoding='utf-8') as handle:
                    found = json.load(handle)
            except (OSError, ValueError):
                return None
            return found if isinstance(found, dict) else None
        parts = [part.split('@', 1) for part in name.split('+')]
        if not all(len(part) == 2 and SET_NAME.match(part[0]) for part in parts):
            return None
        return dict(parts)

    def start(self):
        """Measure before the run: a full workspace may shrink, never grow (the run's budget).

        Review fix 5 on #1848: an overshoot never stays (``finish``), so a workspace under the cap has exactly the cap
        as its budget; only one an earlier build left over it keeps its own size, and may only shrink.  The first size
        check runs at once.
        """
        self.before_bytes, self.before_entries, self._marks, self._sealed_marks = self._usage()
        self.budget_bytes = MAX_BYTES if self.before_bytes <= MAX_BYTES else self.before_bytes
        self.budget_entries = MAX_ENTRIES if self.before_entries <= MAX_ENTRIES else self.before_entries
        self._next = self.clock()
        return self

    def full(self):
        return self.before_bytes >= MAX_BYTES or self.before_entries >= MAX_ENTRIES

    def file_limit(self):
        """The largest file this run may write (``RLIMIT_FSIZE``): what the workspace has left."""
        return max(MIN_FILE_LIMIT, self.budget_bytes - self.before_bytes)

    def _full_error(self, used, entries):
        return _refuse('code_run.workspace_full', 'code_run_workspace_full', used=_mb(used), cap=_mb(MAX_BYTES),
                       files=entries, max_files=MAX_ENTRIES)

    def watch(self):
        """Called while the run goes; stops it once the workspace grew past its budget."""
        if self.clock() < self._next:
            return
        self._next = self.clock() + POLL_SECONDS
        used, entries, _marks, _sealed = self._usage(limit=self.budget_entries)
        if used > self.budget_bytes or entries > self.budget_entries:
            raise self._full_error(used, entries)

    def _over(self, used, entries):
        return used > self.budget_bytes or entries > self.budget_entries

    @staticmethod
    def _grown(before, marks):
        """What a run created or grew: new entries, replaced ones, ones that grew, and directories it could not open.

        A directory that was there before and only gained extended attributes is listed apart (its own entries
        stay; its attributes go).
        """
        entries, attributes = [], []
        for rel, mark in marks.items():
            old = before.get(rel)
            if mark[0] == 'x' or old is None or old[0] != mark[0] or old[3] != mark[3]:
                entries.append(rel)
            elif mark[0] == 'd':
                if mark[5] > old[5]:
                    attributes.append(rel)
            elif mark[1] + mark[5] > old[1] + old[5]:
                entries.append(rel)
        # Only the topmost of what goes: a created directory takes everything in it.
        top = [rel for rel in entries if not any(rel.startswith(other + '/') for other in entries)]
        return top, attributes

    def _trim(self):
        """Review fix 5 on #1848: a run that left the workspace over its budget loses what it created or grew."""
        removed, failed = 0, []
        for path, before in ((self.files, self._marks), (self.sealed_root, self._sealed_marks)):
            marks = walk(path)[2]
            entries, attributes = self._grown(before, marks)
            removed += len(remove_secret_entries(path, [rel for rel in entries if marks[rel][0] != 'x'], (),
                                                 everything=True, failed=failed))
            failed.extend(rel for rel in entries if marks[rel][0] == 'x')
            for rel in attributes:
                target = os.path.join(path, *rel.split('/'))
                try:
                    for name in os.listxattr(target, follow_symlinks=False):
                        os.removexattr(target, name, follow_symlinks=False)
                    removed += 1
                except OSError:
                    failed.append(rel)
        return removed, failed

    def finish(self, secret_values=(), *, everything=False):
        """After the run: remove what holds a secret value, then report the size (numbers only).

        ``everything``: the run held secret values Still cannot name now, so every entry it changed goes.  A run that
        left the workspace over its budget loses what it created or grew, so no overshoot stays.
        """
        checking = bool(everything or any(isinstance(value, str) and len(value) >= MIN_SECRET_CHARS
                                          for value in secret_values))
        used, entries, marks, _sealed = self._usage()
        # A directory that only had its entries changed counts by those entries, not as a whole.
        changed = [rel for rel, mark in marks.items() if self._marks.get(rel) != mark
                   and not (mark[0] == 'd' and self._marks.get(rel, ('',))[0] == 'd')]
        failed = []
        removed = remove_secret_entries(self.files, [rel for rel in changed if marks[rel][0] != 'x'], secret_values,
                                        everything=everything, failed=failed)
        quarantined = checking and (failed or any(marks[rel][0] == 'x' for rel in changed))
        if quarantined:
            # Fail closed: what could not be checked or removed leaves the workspace with everything in it.
            self._quarantine()
        if removed or quarantined:
            used, entries, _marks, _sealed = self._usage()
        trimmed = 0
        if self._over(used, entries):
            trimmed, left = self._trim()
            used, entries, _marks, _sealed = self._usage()
            if left or self._over(used, entries):
                # What could not be taken back leaves with the rest of the shared files (never past the cap).
                self._quarantine()
                quarantined = True
                used, entries, _marks, _sealed = self._usage()
        summary = {'line': self.line_id, 'bytes': used, 'entries': entries, 'cap_bytes': MAX_BYTES,
                   'cap_entries': MAX_ENTRIES, 'changed': len(changed)}
        if removed:
            summary['removed_secret_entries'] = len(removed)
        if trimmed:
            summary['removed_over_cap'] = trimmed
        if quarantined:
            summary['quarantined'] = True
        if used > MAX_BYTES or entries > MAX_ENTRIES:
            summary['over_cap'] = True
        return summary

    def _quarantine(self):
        """Move the whole workspace out of reach and start an empty one; what can be erased is erased.

        The moved directory stays under the line's read-denied directory, so no run reaches what remains of it.
        """
        aside = Path(self.files).parent / f'.quarantine-{uuid.uuid4().hex[:12]}'
        os.rename(self.files, aside)
        Path(self.files).mkdir(mode=0o700)
        self._identities[self.files] = identity(self.files)
        erase(aside)

    def sandbox(self, env_dir=None, sealed=()):
        """What the sandbox adds for this run: this workspace, its environment read-only, everything else denied.

        ``sealed`` (Codex P1 on #1848): for a run holding some set's in-code values as real values, every set it
        named and that set's authority fingerprint.  Such a run reaches only those sets' hosts, so it must not leave
        anything where a run reaching other hosts reads: the shared files are read-only to it, and it writes only
        the sealed folder of exactly that combination (``STILL_SEALED_DIR``).  No scan can find every encoding of a
        value (another encoding, an extended attribute, a timestamp), so the boundary is where the run can write.

        ``pinned`` (review fix 1 on #1848): every granted directory with the device and inode Still made it with;
        the session checks them again right before the sandbox starts, and the runner once more after it resolved
        the paths.  ``pins``: one name inside each writable directory that the sandbox protects, so the directory
        itself can be neither removed nor swapped for a link from inside.
        """
        read, write, env = [self.files], [self.files], {'STILL_WORKSPACE': self.files}
        if sealed:
            folder = self.sealed(sealed)
            read.append(folder)
            write = [folder]
            env['STILL_SEALED_DIR'] = folder
        if env_dir:
            env_dir = str(env_dir)
            self._identities.setdefault(env_dir, identity(env_dir))
            read.append(env_dir)
        for directory in write:
            clear_pin(directory)
        pinned = [[path, *self._identities[path]] for path in dict.fromkeys([self.base, *read, *write])]
        return {'read': read, 'write': write, 'deny': [self.root], 'env': env, 'pinned': pinned,
                'pins': [os.path.join(directory, PIN) for directory in write]}

    # -- pinned packages per workspace ----------------------------------------------------------------------

    @staticmethod
    def env_digest(packages):
        return hashlib.sha256('\n'.join(sorted(packages)).encode()).hexdigest()[:16]

    def env(self, packages):
        """The installed environment of exactly these pins, or None."""
        digest = self.env_digest(packages)
        path = Path(self.envs) / digest
        ensure_schema(self.store)
        with self.store.db() as db:
            row = db.execute('SELECT packages FROM line_workspace_envs WHERE line_id=? AND digest=?',
                             (self.line_id, digest)).fetchone()
            if row is None or json.loads(row['packages']) != sorted(packages):
                return None
            try:
                _real_dir(path)
            except CodeRunError:
                db.execute('DELETE FROM line_workspace_envs WHERE line_id=? AND digest=?', (self.line_id, digest))
                return None
            db.execute('UPDATE line_workspace_envs SET used=? WHERE line_id=? AND digest=?', (time.time(), self.line_id, digest))
        return path

    def env_lock(self, packages):
        """One install at a time for one environment, in this process."""
        key = str(Path(self.envs) / self.env_digest(packages))
        with _env_lock:
            return _env_locks.setdefault(key, threading.Lock())

    def fresh_env(self, packages):
        """The empty directory these pins are installed into, at its final path.

        Installed where it stays, so the interpreter paths an install writes (console-script shebangs) remain
        valid.  Without its database row an environment is incomplete (a cut-off install); it is removed first.
        """
        target = Path(self.envs) / self.env_digest(packages)
        if os.path.islink(target) or (os.path.lexists(target) and not os.path.isdir(target)):
            os.unlink(target)
        elif os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(mode=0o700)
        return target

    def install_watch(self, staging):
        """Stops an install whose environment grew past ``ENV_MAX_BYTES``."""
        state = {'next': self.clock() + POLL_SECONDS}

        def watch():
            if self.clock() < state['next']:
                return
            state['next'] = self.clock() + POLL_SECONDS
            used = walk(staging)[0]
            if used > ENV_MAX_BYTES:
                raise _refuse('code_run.workspace_env_too_large', 'code_run_workspace_full', cap=_mb(ENV_MAX_BYTES))
        return watch

    def adopt(self, packages, target):
        """Keep a finished install as this workspace's environment for these pins; the oldest beyond ``MAX_ENVS`` go."""
        digest = self.env_digest(packages)
        used = walk(target)[0]
        if used > ENV_MAX_BYTES:
            shutil.rmtree(target, ignore_errors=True)
            raise _refuse('code_run.workspace_env_too_large', 'code_run_workspace_full', cap=_mb(ENV_MAX_BYTES))
        ensure_schema(self.store)
        now = time.time()
        with _env_lock, self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO line_workspace_envs VALUES (?,?,?,?,?,?)',
                       (self.line_id, digest, json.dumps(sorted(packages)), used, now, now))
            busy = {Workspace.env_digest(json.loads(row['packages'])) for row in db.execute(
                'SELECT packages FROM line_jobs WHERE line_id=? AND state=?', (self.line_id, RUNNING))} \
                if _has_jobs(db) else set()
            old = [row['digest'] for row in db.execute(
                'SELECT digest FROM line_workspace_envs WHERE line_id=? ORDER BY used DESC', (self.line_id,))][MAX_ENVS:]
            for name in old:
                if name in busy or name == digest:
                    continue
                db.execute('DELETE FROM line_workspace_envs WHERE line_id=? AND digest=?', (self.line_id, name))
                erase(Path(self.envs) / name)
        return target

    def environments(self):
        ensure_schema(self.store)
        with self.store.db() as db:
            return [json.loads(row['packages']) for row in db.execute(
                'SELECT packages FROM line_workspace_envs WHERE line_id=? ORDER BY used DESC', (self.line_id,))]


# -- background jobs -------------------------------------------------------------------------------------------

def secret_run_active(line_id):
    with _secret_lock:
        return _secret_runs.get(line_id, 0) > 0


class SecretRun:
    """Held by a line run that holds secret values, from before its sandbox starts until its cleanup ends.

    Refused while a background job of the line runs: the job shares the workspace and could read a value
    before the cleanup removes it, then write it back after.
    """

    def __init__(self, store, line_id):
        self.store, self.line_id = store, line_id

    def __enter__(self):
        with _secret_lock:
            ensure_schema(self.store)
            with self.store.db() as db:
                running = db.execute('SELECT id FROM line_jobs WHERE line_id=? AND state=?', (self.line_id, RUNNING)).fetchone()
            if running is not None:
                raise _refuse('code_run.workspace_secret_beside_job', 'code_run_background_busy', job=running['id'])
            _secret_runs[self.line_id] = _secret_runs.get(self.line_id, 0) + 1
        return self

    def __exit__(self, *exc):
        with _secret_lock:
            _secret_runs[self.line_id] -= 1
            if not _secret_runs[self.line_id]:
                del _secret_runs[self.line_id]
        return False


def job_registered(job_id, line_id):
    """A job thread of this process is about to start for ``line_id``; erasing that line waits for it to be quiet."""
    with _events_lock:
        _quiet[job_id] = (line_id, threading.Event())


def job_quiet(job_id):
    """The job's sandbox has ended and its workspace cleanup is done; nothing of it writes the workspace again."""
    with _events_lock:
        entry = _quiet.get(job_id)
    if entry:
        entry[1].set()


def wait_quiet(line_id, timeout=60):
    """Wait until every job of ``line_id`` in this process is quiet; whether all are.

    Review fix 3 on #1848: a job is quiet only once its whole process tree is gone (the session reaps every process
    of its sandbox), so a job that left a process it could not end keeps its line's workspace from being erased.
    """
    deadline = time.monotonic() + timeout
    with _events_lock:
        waits = [event for line, event in _quiet.values() if line == line_id]
    return all(event.wait(max(0.0, deadline - time.monotonic())) for event in waits)


def job_event(job_id):
    with _events_lock:
        return _events.setdefault(job_id, threading.Event())


def drop_event(job_id, quiet=True):
    """The job's thread ended.  ``quiet=False``: a process of its sandbox outlived it, so erasing waits (and fails)."""
    with _events_lock:
        _events.pop(job_id, None)
        entry = _quiet.pop(job_id, None) if quiet else None
    if entry:
        entry[1].set()


def _evidence(db, work_id, state, detail, now):
    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
               (work_id, EVENT, state, json.dumps(detail, sort_keys=True), now))


def _detail(row, **extra):
    """What Evidence keeps of a job: never its code or output."""
    return {'line': row['line_id'], 'job': row['id'], 'code_digest': row['code_digest'],
            'packages': json.loads(row['packages']), 'timeout_seconds': row['timeout_seconds'],
            'output_bytes': row['output_bytes'], 'network': 'none', 'secrets': 'none', **extra}


def cancel_jobs_in(db, line_id, reason, now=None):
    """Record a stop for every running job of ``line_id``, inside the caller's transaction; the job ids.

    Review fix 7 on #1848: nothing is signalled here.  The caller signals the ids with ``signal_cancelled`` after its
    transaction commits; a job also finds a committed stop on its next state check, and a rolled-back one never.
    """
    if not _has_jobs(db):
        return []
    ids = [row['id'] for row in db.execute('SELECT id FROM line_jobs WHERE line_id=? AND state=?', (line_id, RUNNING))]
    for job_id in ids:
        db.execute('UPDATE line_jobs SET cancel_reason=coalesce(cancel_reason,?) WHERE id=?', (reason, job_id))
    return ids


def signal_cancelled(store, ids):
    """Wake the threads of jobs whose stop is committed (a hint: each thread reads the committed row itself)."""
    ids = [job_id for job_id in ids or () if isinstance(job_id, str)]
    if not ids:
        return
    try:
        with store.db() as db:
            committed = {row['id'] for row in db.execute(
                f"SELECT id FROM line_jobs WHERE id IN ({','.join('?' * len(ids))}) AND "
                "(cancel_reason IS NOT NULL OR state<>?)", (*ids, RUNNING))}
    except Exception:  # noqa: BLE001 - the job's own state check finds the stop
        return
    for job_id in committed:
        job_event(job_id).set()


def _alive(pid):
    """Whether OS process ``pid`` exists on this machine (another Still process that runs a job)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class Jobs:
    """The background jobs of every line in one owner store."""

    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock
        ensure_schema(store)

    def _cut_off(self, row, now):
        """Review fix 8 on #1848: a job of another Still process is cut off only when that process is gone or its
        heartbeat is older than ``LEASE_SECONDS``; a live process's job is never marked."""
        beat = row['heartbeat'] if row['heartbeat'] is not None else row['created']
        return now - beat > LEASE_SECONDS or not _alive(row['pid'])

    def reconcile(self):
        """C8: a job another Still process left running was cut off by a restart; it is marked, never rerun."""
        now = self.clock()
        with self.store.db() as db:
            rows = db.execute('SELECT * FROM line_jobs WHERE state=? AND process<>?', (RUNNING, PROCESS)).fetchall()
        if not any(self._cut_off(row, now) for row in rows):
            return 0
        marked = 0
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT * FROM line_jobs WHERE state=? AND process<>?', (RUNNING, PROCESS)).fetchall()
            for row in rows:
                if not self._cut_off(row, now):
                    continue
                db.execute("UPDATE line_jobs SET state=?,finished=?,reason='still-restarted' WHERE id=? AND state=?",
                           (INTERRUPTED, now, row['id'], RUNNING))
                _evidence(db, row['work_id'], INTERRUPTED, _detail(row, reason='still-restarted'), now)
                marked += 1
        return marked

    def heartbeat(self, job_id):
        """This process still runs the job (its lease, review fix 8 on #1848)."""
        with self.store.db() as db:
            db.execute('UPDATE line_jobs SET heartbeat=? WHERE id=? AND state=? AND process=?',
                       (self.clock(), job_id, RUNNING, PROCESS))

    def get(self, job_id, db=None):
        if db is None:
            with self.store.db() as db:
                return self.get(job_id, db)
        row = db.execute('SELECT * FROM line_jobs WHERE id=?', (job_id,)).fetchone()
        return dict(row) if row else None

    def by_key(self, start_key):
        with self.store.db() as db:
            row = db.execute('SELECT * FROM line_jobs WHERE start_key=?', (start_key,)).fetchone()
        return dict(row) if row else None

    def capacity_refusal(self, line_id, db=None):
        if db is None:
            with self.store.db() as db:
                return self.capacity_refusal(line_id, db)
        if secret_run_active(line_id):
            return _refuse('code_run.background_secret_run', 'code_run_background_busy')
        running = db.execute('SELECT id FROM line_jobs WHERE line_id=? AND state=?', (line_id, RUNNING)).fetchall()
        if len(running) >= MAX_RUNNING_PER_LINE:
            return _refuse('code_run.background_busy', 'code_run_background_busy', job=running[0]['id'])
        if db.execute('SELECT count(*) FROM line_jobs WHERE state=?', (RUNNING,)).fetchone()[0] >= MAX_RUNNING:
            return _refuse('code_run.background_busy_all', 'code_run_background_busy', limit=MAX_RUNNING)
        return None

    def start(self, line_id, work_id, start_key, code_digest, packages, timeout, output_bytes):
        """``(row, created)``: the job this Work already started with exactly these arguments, or a new running one."""
        now = self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM line_jobs WHERE start_key=?', (start_key,)).fetchone()
            if row is not None:
                return dict(row), False
            refusal = self.capacity_refusal(line_id, db)
            if refusal is not None:
                raise refusal
            job_id = uuid.uuid4().hex[:16]
            db.execute('INSERT INTO line_jobs(id,line_id,work_id,start_key,state,code_digest,packages,timeout_seconds,'
                       'output_bytes,process,created,heartbeat,pid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (job_id, line_id, work_id, start_key, RUNNING, code_digest, json.dumps(sorted(packages)),
                        timeout, output_bytes, PROCESS, now, now, os.getpid()))
            row = dict(db.execute('SELECT * FROM line_jobs WHERE id=?', (job_id,)).fetchone())
            _evidence(db, work_id, RUNNING, _detail(row), now)
            # Bounded: the line's oldest ended jobs beyond ``MAX_JOBS_KEPT`` leave (their Evidence stays).
            db.execute(f"DELETE FROM line_jobs WHERE line_id=? AND state IN ({','.join('?' * len(ENDED))}) AND id NOT IN "
                       f"(SELECT id FROM line_jobs WHERE line_id=? ORDER BY created DESC LIMIT {MAX_JOBS_KEPT})",
                       (line_id, *ENDED, line_id))
        job_event(job_id)
        return row, True

    def cancel_reason(self, job_id):
        with self.store.db() as db:
            row = db.execute('SELECT state,cancel_reason FROM line_jobs WHERE id=?', (job_id,)).fetchone()
        if row is None:
            return 'job-removed'
        if row['state'] != RUNNING:
            return row['cancel_reason'] or row['state']
        return row['cancel_reason']

    def finish(self, job_id, state, *, exit_status=None, timed_out=False, stdout='', stderr='', reason=None,
               workspace=None, seconds=None):
        """Record how a job of this process ended, once; a row a restart or a cancel already settled is kept."""
        now = self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM line_jobs WHERE id=? AND state=? AND process=?',
                             (job_id, RUNNING, PROCESS)).fetchone()
            if row is None:
                return False
            # Inside this write transaction, so a stop or forget that cancelled the job has committed its reason.
            reason = reason or row['cancel_reason'] or ('cancelled' if state == CANCELLED else None)
            db.execute('UPDATE line_jobs SET state=?,finished=?,exit_status=?,timed_out=?,stdout=?,stderr=?,reason=? WHERE id=?',
                       (state, now, exit_status, int(bool(timed_out)), stdout[-JOB_KEPT_CHARS:], stderr[-JOB_KEPT_CHARS:],
                        reason, job_id))
            extra = {'exit_status': exit_status, 'timed_out': bool(timed_out), 'reason': reason,
                     'seconds': round(seconds) if seconds is not None else None}
            if workspace:
                extra['workspace'] = {key: workspace[key] for key in ('bytes', 'entries', 'over_cap') if key in workspace}
            _evidence(db, row['work_id'], state, _detail(row, **{key: value for key, value in extra.items() if value is not None}), now)
        return True

    def cancel(self, line_id, job_id, *, reason, work_id=None):
        """Ask one running job of ``line_id`` to stop; the job as it stands.  Cancelling grants and widens nothing."""
        now = self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM line_jobs WHERE id=? AND line_id=?', (str(job_id or ''), line_id)).fetchone()
            if row is None:
                return None
            if row['state'] != RUNNING:
                return dict(row)
            db.execute('UPDATE line_jobs SET cancel_reason=coalesce(cancel_reason,?) WHERE id=?', (reason, row['id']))
            _evidence(db, work_id or row['work_id'], 'cancel_requested', _detail(row, reason=reason), now)
            found = {**dict(row), 'state': 'cancelling', 'cancel_reason': reason}
        # Review fix 7 on #1848: signalled once the stop is committed.
        signal_cancelled(self.store, [found['id']])
        return found

    def jobs(self, line_id, limit=5):
        with self.store.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM line_jobs WHERE line_id=? ORDER BY created DESC LIMIT ?',
                                                    (line_id, limit))]

    def take_untold(self, line_id, work_id):
        """The line's ended jobs no other run was told about, marked told to ``work_id`` (its input may be built twice)."""
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = [dict(row) for row in db.execute(
                f"SELECT * FROM line_jobs WHERE line_id=? AND (told IS NULL OR told=?) AND state IN ({','.join('?' * len(ENDED))}) "
                'ORDER BY created', (line_id, work_id, *ENDED))]
            for row in rows:
                db.execute('UPDATE line_jobs SET told=? WHERE id=?', (work_id, row['id']))
        return rows


def public_job(row):
    """A job as a run or the owner's AI sees it: no code, output only where told."""
    keys = ('id', 'state', 'timeout_seconds', 'output_bytes', 'exit_status', 'reason', 'cancel_reason')
    out = {key: row.get(key) for key in keys if row.get(key) is not None}
    out['packages'] = json.loads(row.get('packages') or '[]')
    out['started_at'] = row.get('created')
    if row.get('finished'):
        out['finished_at'] = row['finished']
    if row.get('timed_out'):
        out['timed_out'] = True
    return out


def _tail(text):
    text = str(text or '')
    return text if len(text) <= JOB_TOLD_CHARS else '…' + text[-JOB_TOLD_CHARS:]


def line_usage(base):
    """``(bytes, entries)`` a line's cap counts: its shared files and every sealed folder (Codex P2 on #1848)."""
    used, entries, _marks = walk(Path(base) / FILES)
    sealed_bytes, sealed_entries, _marks = walk(Path(base) / SEALED)
    return used + sealed_bytes, entries + sealed_entries


def run_text(store, line_id, work_id, lang='ko'):
    """What run ``work_id`` of the line reads about its workspace and its background jobs (each ended job in one run)."""
    try:
        base = Path(os.path.realpath(store.root)) / ROOT / line_id
        used, entries = line_usage(base)
        jobs = Jobs(store)
        jobs.reconcile()
        told = jobs.take_untold(line_id, work_id)
        running = [row for row in jobs.jobs(line_id, limit=MAX_RUNNING_PER_LINE + 2) if row['state'] == RUNNING]
        repaired = take_repaired(store, line_id)
    except Exception:  # noqa: BLE001 - a workspace that cannot be read leaves the run's input as before
        return ''
    lines = [msg('lines.workspace_run', lang, used=_mb(used), cap=_mb(MAX_BYTES), entries=entries,
                 hours=JOB_MAX_SECONDS // 3600)]
    if repaired:
        # Review fix 2 on #1848: told once.
        lines.append(msg('lines.workspace_repaired', lang, folders=', '.join(repaired)))
    for row in running:
        lines.append(msg('lines.workspace_job_running', lang, job=row['id'],
                         minutes=max(0, round((time.time() - row['created']) / 60))))
    for row in told:
        lines.append(msg('lines.workspace_job_ended', lang, job=row['id'], state=row['state'],
                         exit=row['exit_status'] if row['exit_status'] is not None else '-',
                         reason=row['reason'] or '-', stdout=_tail(row['stdout']) or '-', stderr=_tail(row['stderr']) or '-'))
    return '\n'.join(lines)


def recover(store):
    """At service start and on the periodic sweep (review fixes 6 and 8 on #1848): jobs a gone Still process left
    running are marked interrupted, and a line deletion committed before its files were erased finishes erasing."""
    ensure_schema(store)
    marked = Jobs(store).reconcile()
    from .owner_forget import OwnerForget
    settled = OwnerForget(store).settle_workspaces(wait=0)
    return {'interrupted': marked, 'erased': settled}


def read_part(store, line_id):
    """The line read's view: the workspace size and the latest jobs (no output)."""
    try:
        base = Path(os.path.realpath(store.root)) / ROOT / line_id
        used, entries = line_usage(base)
        jobs = Jobs(store)
        jobs.reconcile()
        rows = jobs.jobs(line_id)
    except Exception:  # noqa: BLE001
        return {}
    return {'workspace': {'bytes': used, 'entries': entries, 'cap_bytes': MAX_BYTES, 'cap_entries': MAX_ENTRIES,
                          'jobs': [public_job(row) for row in rows]}}
