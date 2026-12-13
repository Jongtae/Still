"""STEWARD-WORKSPACE-01 (#1833): an entrusted line's persistent research workspace.

Secretary Agency Contract, *Entrusted stewardship*, As built (#1833).  C16: nothing here knows what a line
is about.  The owner's AI writes the code; Still only removes the blocker that a run of a line could keep
nothing between runs.  Background jobs are deferred to #1852 (OS-level isolation).

- **Workspace.** Each line has one directory in Still's own data area (``<store root>/line-workspaces/<line>/files``).
  Only a ``code_run`` of that line's own Work may read and write it (the sandbox's ``allowRead``/``allowWrite``);
  the parent directory, and so every other line's workspace, stays read-denied.  It is bounded: ``MAX_BYTES``
  and ``MAX_ENTRIES`` (extended attributes count), checked when a run starts, every ``POLL_SECONDS`` while it goes
  and after it, plus a per-file size limit (``RLIMIT_FSIZE``) on the run's process.  A run that would grow a full
  workspace is stopped with a clear refusal; a run may always shrink it.  A run that ends over the cap loses only
  entries it created itself, newest first, until the workspace is under the cap; nothing that was there before
  the run (or that another run of the line made) is ever removed or truncated for size, nor a sealed folder or its
  set record, and nothing is trimmed for an entry that could not be measured.  A workspace still over the cap stays
  so: it may only shrink, and the owner is told once.
- **The directory itself stays Still's.** A run can change the directory's contents, never the directory: the
  sandbox protects it from removal, rename and replacement (``PIN``). Open descriptors keep each granted directory's
  inode allocated while the host and runner check its path. A Still-owned directory that is not a real one is replaced
  and the line's next run is told once.
- **Host reads never follow a link.** Still walks, scans and removes the directory through file descriptors
  opened with ``O_NOFOLLOW``, and reads and removes extended attributes through descriptors too; it never
  writes into it.  What code put on an entry to stop its owner (a mode, a macOS ACL or an immutable or
  append-only flag) is undone, flags first, whenever Still measures, trims, cleans or erases.
- **Secrets stay where the set allows them (C17 case 1).** A run that named a secret set has the set's
  ``in_code`` values as real values; it writes only the sealed folder of exactly its sets.  A file it left there
  with such a value, or a stored state value, is removed after the run. Extended attributes with those values in
  their names or contents are removed too. The shared files, which it could not write, are never scanned,
  removed or moved after it (review r5 on #1848).
- **Packages.** A run's pinned packages are installed once per workspace through the existing install path
  (wheels only, PyPI only, ``INSTALL_SECONDS``), kept as a read-only environment (``ENV_MAX_BYTES``, at most
  ``MAX_ENVS`` per line, least recently used first out, never one a run of the line in flight uses).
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
#: Review r6 on #1848: an entry of ``REPAIRED`` naming the sets whose sealed folder Still retired (a set re-saved).
RETIRED = 'retired:'
#: A secret set's name as a directory name (``api_requests.NAME``).
SET_NAME = re.compile(r'[a-z0-9]+(-[a-z0-9]+)*\Z')
MAX_BYTES = 1024 ** 3
MAX_ENTRIES = 50_000
#: A per-file write limit is never set below this, so a run of a full workspace can still write small files
#: elsewhere (its own temporary folder) while it deletes.
MIN_FILE_LIMIT = 1024 ** 2
ENV_MAX_BYTES = 2 * 1024 ** 3
MAX_ENVS = 3
POLL_SECONDS = 2
SCAN_CHUNK = 1024 ** 2
MIN_SECRET_CHARS = 8
LINE_ID = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
#: Review on #1848 (task 2): the workspace was left over its cap by a run; the owner was told once, until it is
#: under the cap again.  Kept in the line's directory, which no run may read or write.
OVER_CAP = '.over-cap'
#: Review r8 on #1848: where an install moves a package environment it drops before deleting it, after its commit.
#: Kept in the line's directory, which no run may read or write.
TRASH = '.trash'
#: Review r5 on #1848: the mark of an entry Still could not measure even after giving its owner's permissions back
#: and taking its ACL off.  Each counts as more than the whole cap (``unmeasured``), so the workspace is over the
#: cap while one is there and may only shrink, and the owner is told.
UNMEASURED = 'x'


def unmeasured(marks):
    """How many entries of ``marks`` could not be measured."""
    return sum(1 for mark in marks.values() if mark[0] == UNMEASURED)

DDL = '''
CREATE TABLE IF NOT EXISTS line_workspace_envs(
  line_id TEXT NOT NULL, digest TEXT NOT NULL, packages TEXT NOT NULL, bytes INTEGER NOT NULL,
  created REAL NOT NULL, used REAL NOT NULL, PRIMARY KEY(line_id, digest));
'''

_env_lock = threading.Lock()
_env_locks = {}
#: Review on #1848 (task 2): per line (store root, line id), one run's finish at a time, and the runs of the line
#: whose sandbox may be writing now.  A run's size cleanup never takes what another of them may have made.
_lines_lock = threading.Lock()
_line_locks, _in_flight = {}, {}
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
    if key is not None:
        _schemas.add(key)


def _mb(value):
    return round(value / 1024 ** 2, 1)


def _line_key(store, line_id):
    return (os.path.realpath(store.root), line_id)


def line_lock(store, line_id):
    """One run's finish, a run's workspace being made, and a line's erase at a time per line, in this process.

    Re-entrant: a settle holds it around its erase (review r5 on #1848), which takes it again.
    """
    with _lines_lock:
        return _line_locks.setdefault(_line_key(store, line_id), threading.RLock())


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

    ``create=False``: a workspace that is gone is never brought back.  Review fix 2 on #1848:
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


def hold_identities(pinned, resources):
    """Keep each checked directory's inode allocated until the sandbox sessions are done."""
    for path, dev, ino in pinned:
        try:
            fd = os.open(path, _DIR_FLAGS)
            resources.callback(os.close, fd)
            info = os.fstat(fd)
        except OSError:
            raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable') from None
        if (info.st_dev, info.st_ino) != (dev, ino):
            raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')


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
        # Review r5 on #1848 (macOS): an ACL that denies the owner is taken off first; a mode alone cannot undo it.
        # Review r6: an immutable or append-only flag before it, as neither the ACL nor the mode can change then.
        unlock(fd, part)
        _chmod_dir_nofollow(fd, part)
        return os.open(part, _DIR_FLAGS, dir_fd=fd)


# -- access control lists (review r5 on #1848) -------------------------------------------------------------------
#
# On macOS code may put an ACL on what it writes that denies everyone, its owner included, listing, reading,
# reading attributes or deleting; ``chmod`` does not undo it, so the size watch, the trim and the erase would not
# see inside.  The owner may always change an entry's security, so Still takes the whole ACL off (as ``chmod -N``)
# with ``setattrlistat(ATTR_CMN_EXTENDED_SECURITY, FSOPT_NOFOLLOW)`` on the name under a directory descriptor (a
# name swapped for a link changes the link, never what it points at), or ``fsetattrlist`` on a descriptor.  On
# Linux a POSIX ACL never denies an entry's owner what its mode grants, so the mode repair is enough there.

_darwin_acl = None


def _acl_calls():
    global _darwin_acl
    if _darwin_acl is None:
        import ctypes
        import ctypes.util
        import struct
        libc = ctypes.CDLL(ctypes.util.find_library('c') or None, use_errno=True)
        at, on_fd = libc.setattrlistat, libc.fsetattrlist
        at.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t,
                       ctypes.c_uint32]
        on_fd.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32]
        at.restype = on_fd.restype = ctypes.c_int
        # struct attrlist: ATTR_BIT_MAP_COUNT groups, only ATTR_CMN_EXTENDED_SECURITY.
        attributes = struct.pack('=HHIIIII', 5, 0, 0x00400000, 0, 0, 0, 0)
        # A kauth_filesec (its magic, no owner or group change) whose ACL entry count is KAUTH_FILESEC_NOACL.
        filesec = struct.pack('=I16s16sII', 0x012cc16d, bytes(16), bytes(16), 0xFFFFFFFF, 0)
        value = struct.pack('=iI', 8, len(filesec)) + filesec
        _darwin_acl = (at, on_fd, attributes, value)
    return _darwin_acl


def clear_acl(fd, name=None):
    """Take every ACL entry off ``name`` under directory descriptor ``fd`` (or off ``fd`` itself); whether it was.

    Never through a link (``FSOPT_NOFOLLOW``).  Only macOS; elsewhere nothing is changed.
    """
    if sys.platform != 'darwin':
        return False
    try:
        at, on_fd, attributes, value = _acl_calls()
    except (OSError, AttributeError):
        return False
    if name is None:
        return on_fd(fd, attributes, value, len(value), 0) == 0
    return at(fd, os.fsencode(name), attributes, value, len(value), 0x1) == 0


# -- file flags (review r6 on #1848) -----------------------------------------------------------------------------
#
# On macOS code may set a user flag on what it writes (``chflags uchg``/``uappnd``): an immutable or append-only
# entry can be neither changed (its mode or ACL) nor removed, nor can an entry inside an immutable or append-only
# directory be removed, so the size watch, the trim and the erase would stop at it for good.  The owner may always
# clear a user flag, so Still clears ``UF_IMMUTABLE`` and ``UF_APPEND`` first (they are the user flags that stop a
# change or a removal; the others, such as ``UF_HIDDEN`` or the system's ``UF_COMPRESSED``, are left as they are)
# with ``setattrlistat(ATTR_CMN_FLAGS, FSOPT_NOFOLLOW)`` on the name under a directory descriptor, or
# ``fsetattrlist`` on a descriptor.  On Linux the immutable and append-only attributes need ``CAP_LINUX_IMMUTABLE``,
# which a run never has, so nothing is changed there.

#: ``UF_IMMUTABLE | UF_APPEND``.
BLOCKING_FLAGS = stat.UF_IMMUTABLE | stat.UF_APPEND
#: Review r7 on #1848: what a blind clear writes when an entry's flags cannot be read at all.  ``UF_COMPRESSED`` is
#: kept set (the system drops it on a file that is not compressed); the blocking flags and nothing else are meant to
#: go, though a user flag such as ``UF_HIDDEN`` that could not be read is lost with them.
BLIND_FLAGS = stat.UF_COMPRESSED
_darwin_flags = None


def _flag_calls():
    global _darwin_flags
    if _darwin_flags is None:
        import struct
        at, on_fd = _acl_calls()[:2]
        # struct attrlist: only ATTR_CMN_FLAGS.
        _darwin_flags = (at, on_fd, struct.pack('=HHIIIII', 5, 0, 0x00040000, 0, 0, 0, 0), struct)
    return _darwin_flags


def clear_flags(fd, name=None, blind=False):
    """Clear ``UF_IMMUTABLE`` and ``UF_APPEND`` on ``name`` under directory descriptor ``fd`` (or on ``fd``); whether
    a flag was cleared.  Never through a link (``FSOPT_NOFOLLOW``).  Only macOS.

    ``blind``: flags that cannot be read by name (an ACL denying the entry's attributes, which cannot be taken off
    while the entry is immutable) are read through a descriptor of the entry where it can be opened (``fstat`` needs
    no attribute permission).  Review r7 on #1848: where even that fails, only ``UF_IMMUTABLE`` and ``UF_APPEND``
    are cleared; ``UF_COMPRESSED`` is written as set (``BLIND_FLAGS``), which keeps a compressed file's data readable
    and which the system ignores on a file that is not compressed.  Never zero: clearing ``UF_COMPRESSED`` on a
    compressed file would leave its data unreadable.
    """
    if sys.platform != 'darwin':
        return False
    try:
        info = os.fstat(fd) if name is None else os.stat(name, dir_fd=fd, follow_symlinks=False)
        flags = info.st_flags
    except FileNotFoundError:
        return False
    except OSError:
        if not blind:
            return False
        flags = _flags_through_descriptor(fd, name)
    if flags is not None and not flags & BLOCKING_FLAGS:
        return False
    try:
        at, on_fd, attributes, struct = _flag_calls()
    except (OSError, AttributeError):
        return False
    value = struct.pack('=I', BLIND_FLAGS if flags is None else flags & ~BLOCKING_FLAGS)
    if name is None:
        return on_fd(fd, attributes, value, len(value), 0) == 0
    return at(fd, os.fsencode(name), attributes, value, len(value), 0x1) == 0


def _flags_through_descriptor(fd, name):
    """Review r7 on #1848: ``st_flags`` of ``name`` under ``fd`` read through a descriptor of the entry (never through
    a link), or None when it cannot be opened."""
    if name is None:
        return None
    for flags in (os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, os.O_RDONLY | (_O_SYMLINK or 0)):
        try:
            entry = os.open(name, flags, dir_fd=fd)
        except OSError:
            continue
        try:
            return os.fstat(entry).st_flags
        except OSError:
            return None
        finally:
            os.close(entry)
    return None


def unlock(fd, name=None):
    """Everything code may have put on an entry that stops its owner, taken off: its flags first (an immutable
    entry's ACL cannot be changed), then its ACL.  Whether its ACL was taken off or a flag cleared."""
    flagged = clear_flags(fd, name)
    if clear_acl(fd, name):
        # Its attributes may only now be readable.
        return clear_flags(fd, name) or True
    if sys.platform != 'darwin':
        return flagged
    # Unreadable flags and an ACL that could not be taken off: an immutable entry whose ACL hides its attributes.
    if clear_flags(fd, name, blind=True):
        if clear_acl(fd, name):
            # Review r7: its flags are read again once they can be, and any blocking flag left is cleared.
            clear_flags(fd, name)
        return True
    return flagged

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


# -- extended attributes, through descriptors (review on #1848, task 3) ------------------------------------------
#
# Review fix 9 on #1848: code may write extended attributes (a resource fork is one) wherever it may write, so they
# count to the cap.  They are read and removed only through a descriptor of the entry, opened without following a
# link under a parent directory that was itself opened with ``O_NOFOLLOW | O_DIRECTORY``; a name swapped for a link
# after the walk saw it is never followed.  Python has no extended-attribute calls on macOS, so libc's ``f*xattr``
# calls are used there (``ctypes``); on Linux ``os.listxattr``/``os.getxattr``/``os.removexattr`` take the
# descriptor.

#: macOS ``O_SYMLINK``: opens a link itself (its own attributes), never what it points at.
_O_SYMLINK = getattr(os, 'O_SYMLINK', 0x200000) if sys.platform == 'darwin' else None
_darwin_xattr = None


def _darwin_calls():
    global _darwin_xattr
    if _darwin_xattr is None:
        import ctypes
        import ctypes.util
        libc = ctypes.CDLL(ctypes.util.find_library('c') or None, use_errno=True)
        listing, getting, removing = libc.flistxattr, libc.fgetxattr, libc.fremovexattr
        listing.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
        listing.restype = ctypes.c_ssize_t
        getting.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32,
                            ctypes.c_int]
        getting.restype = ctypes.c_ssize_t
        removing.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        removing.restype = ctypes.c_int
        _darwin_xattr = (ctypes, listing, getting, removing)
    return _darwin_xattr


def fd_xattrs(fd):
    """``{name: size}`` of every extended attribute of the entry open on ``fd``."""
    if sys.platform == 'darwin':
        ctypes, listing, getting, _removing = _darwin_calls()
        for _attempt in range(3):
            size = listing(fd, None, 0, 0)
            if size < 0 and ctypes.get_errno() in (errno.EACCES, errno.EPERM):
                raise PermissionError(ctypes.get_errno(), 'the attributes cannot be listed')
            if size <= 0:
                return {}
            buffer = ctypes.create_string_buffer(size)
            got = listing(fd, buffer, size, 0)
            if got >= 0:
                break
        else:
            return {}
        return {os.fsdecode(raw): max(0, getting(fd, raw, None, 0, 0, 0))
                for raw in buffer.raw[:got].split(b'\0') if raw}
    found = {}
    for name in os.listxattr(fd):
        try:
            found[name] = len(os.getxattr(fd, name))
        except OSError:
            found[name] = 0
    return found


def _remove_fd_xattr(fd, name):
    if sys.platform == 'darwin':
        ctypes, _listing, _getting, removing = _darwin_calls()
        if removing(fd, os.fsencode(name), 0) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return
    os.removexattr(fd, name)


def _entry_fd(parent, name, kind):
    """A descriptor on entry ``name`` of directory descriptor ``parent`` for its attributes, never through a link.

    None when it cannot be opened so: a name that became a link since it was seen fails (``O_NOFOLLOW``); a link
    is opened as itself on macOS (``O_SYMLINK``) and carries no user attributes on Linux.
    """
    if kind == 'd':
        flags = _DIR_FLAGS
    elif kind == 'l':
        if _O_SYMLINK is None:
            return None
        flags = os.O_RDONLY | _O_SYMLINK
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        return os.open(name, flags, dir_fd=parent)
    except OSError:
        return None


def _proc_path(parent, name):
    """Linux: ``name`` inside the directory open on ``parent``, resolved through that descriptor (never a path walk)."""
    if not sys.platform.startswith('linux') or not os.path.isdir(f'/proc/self/fd/{parent}'):
        return None
    return f'/proc/self/fd/{parent}/{name}'


def entry_xattrs(parent, name, kind, repair=False):
    """``{name: size}`` of the extended attributes of entry ``name`` of directory descriptor ``parent``.

    ``repair`` (review r5 on #1848, macOS): an entry whose ACL denies opening it or listing its attributes has its
    ACL taken off first.
    """
    fd = _entry_fd(parent, name, kind)
    if fd is None and repair and kind != 'l' and unlock(parent, name):
        fd = _entry_fd(parent, name, kind)
    if fd is not None:
        try:
            try:
                return fd_xattrs(fd)
            except PermissionError:
                if not (repair and unlock(fd)):
                    raise
                return fd_xattrs(fd)
        except (OSError, AttributeError):
            return {}
        finally:
            os.close(fd)
    if kind == 'l':
        return {}
    # Not openable for reading (its mode, or a socket).  Linux: through the parent's descriptor, the last name not
    # followed.  macOS: a regular file gets its owner's read permission for the moment it is opened (never through
    # a link: ``fchmodat(AT_SYMLINK_NOFOLLOW)`` and ``O_NOFOLLOW``), and its mode back at once.
    path = _proc_path(parent, name)
    if path is not None:
        try:
            return {item: len(os.getxattr(path, item, follow_symlinks=False))
                    for item in os.listxattr(path, follow_symlinks=False)}
        except OSError:
            return {}
    if sys.platform != 'darwin' or kind != 'f':
        return {}
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            return {}
        os.chmod(name, stat.S_IMODE(info.st_mode) | stat.S_IRUSR, dir_fd=parent, follow_symlinks=False)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except OSError:
        return {}
    try:
        os.fchmod(fd, stat.S_IMODE(info.st_mode))
        return fd_xattrs(fd)
    except OSError:
        return {}
    finally:
        os.close(fd)


def remove_entry_xattr(parent, name, kind, attribute, inode=None):
    """Remove one extended attribute of entry ``name`` of directory descriptor ``parent``, never through a link.

    ``inode``: only while the entry is still that one.
    """
    fd = _entry_fd(parent, name, kind)
    if fd is None and kind != 'l' and unlock(parent, name):
        fd = _entry_fd(parent, name, kind)
    if fd is not None:
        try:
            if inode is not None and os.fstat(fd).st_ino != inode:
                raise FileNotFoundError(errno.ENOENT, 'the entry changed')
            try:
                _remove_fd_xattr(fd, attribute)
            except PermissionError:
                # Review r7 on #1848: an immutable or append-only entry keeps its attributes until its flags are
                # cleared, through its own descriptor (never a link), as ``_unlink_at`` does for a removal.
                if not unlock(fd):
                    raise
                _remove_fd_xattr(fd, attribute)
        finally:
            os.close(fd)
        return
    path = _proc_path(parent, name) if kind != 'l' else None
    if path is None:
        raise PermissionError(errno.EACCES, 'the entry cannot be opened without following a link')
    if inode is not None and os.stat(path, follow_symlinks=False).st_ino != inode:
        raise FileNotFoundError(errno.ENOENT, 'the entry changed')
    os.removexattr(path, attribute, follow_symlinks=False)


def _xattr_total(found):
    return sum(len(os.fsencode(name)) + size for name, size in found.items())


def walk(path, limit=None, repair=True):
    """``(bytes, entries, marks)`` under ``path``, read through descriptors that never follow a link.

    ``marks`` maps each entry's relative path to ``(kind, size, mtime_ns, inode, ctime_ns, xattr_bytes,
    xattr_names)``.  A regular
    file counts its apparent size (a sparse file counts in full), and every entry its extended attributes.  The walk
    stops past ``limit`` entries.  ``repair`` gives an
    entry the code made unreadable or untraversable its owner's permissions back and takes its ACL off (macOS), so
    neither the size watch nor the cleanup can be hidden from.  One that still cannot be measured is marked
    ``(UNMEASURED, inode)``: the same entry always gives the same mark (review r5 on #1848: an entry that could not
    be opened when a run started is never that run's change), and the workspace's size counts it as over the cap
    (``unmeasured``).
    """
    def blocked_top():
        try:
            return 0, 1, {'.': (UNMEASURED, os.lstat(path).st_ino)}
        except OSError:
            return 0, 1, {'.': (UNMEASURED, None)}
    try:
        top = os.open(path, _DIR_FLAGS)
    except PermissionError:
        if not repair:
            return blocked_top()
        try:
            parent = os.open(os.path.dirname(os.path.abspath(path)), _DIR_FLAGS)
            try:
                unlock(parent, os.path.basename(os.path.abspath(path)))
                _chmod_dir_nofollow(parent, os.path.basename(os.path.abspath(path)))
            finally:
                os.close(parent)
            top = os.open(path, _DIR_FLAGS)
        except OSError:
            return blocked_top()
    except OSError:
        return 0, 0, {}
    total, marks, pending = 0, {}, [()]
    try:
        if repair:
            # Review r7 on #1848: an immutable or append-only flag (or an ACL) code put on the top directory itself
            # is taken off at once, not only when it stops the open, so it never blocks a later run or the cleanup.
            unlock(top)
        # Review r7 on #1848: the top directory's own extended attributes count too (a write root's own inode is
        # writable to the code), as the mark ``'.'``, which is never counted as an entry.
        total += _mark_top(top, marks, repair)
        while pending:
            parts = pending.pop()
            fd = _open_dir(top, parts, repair)
            if fd is None:
                continue
            if fd == BLOCKED:
                rel = '/'.join(parts) or '.'
                marks[rel] = (UNMEASURED, marks.get(rel, (None,) * 4)[3])
                continue
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        rel = '/'.join((*parts, entry.name))
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except PermissionError:
                            # Review r5 on #1848: an ACL denying its attributes hides an entry's size (macOS).
                            info = None
                            if repair and unlock(fd, entry.name):
                                try:
                                    info = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
                                except OSError:
                                    pass
                            if info is None:
                                marks[rel] = (UNMEASURED, entry.inode())
                                if limit is not None and _entries(marks) > limit:
                                    return total, _entries(marks), marks
                                continue
                        except OSError:
                            continue
                        kind = 'd' if stat.S_ISDIR(info.st_mode) else 'f' if stat.S_ISREG(info.st_mode) \
                            else 'l' if stat.S_ISLNK(info.st_mode) else 'o'
                        # Task 3 on #1848: read through this directory's descriptor, never a path.
                        attributes = entry_xattrs(fd, entry.name, kind, repair)
                        extra = _xattr_total(attributes)
                        # ctime too: code can restore a file's mtime, never its ctime (Codex P1 on #1848).
                        marks[rel] = (kind, info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns, extra,
                                      tuple(sorted(attributes)))
                        total += extra
                        if kind == 'f':
                            total += info.st_size
                        elif kind == 'd':
                            pending.append((*parts, entry.name))
                        if limit is not None and _entries(marks) > limit:
                            return total, _entries(marks), marks
            finally:
                os.close(fd)
    finally:
        os.close(top)
    return total, _entries(marks), marks


def _entries(marks):
    """The entries ``marks`` counts: every one but a measured top directory (``'.'``)."""
    top = marks.get('.')
    return len(marks) - (1 if top is not None and top[0] != UNMEASURED else 0)


def _mark_top(top, marks, repair):
    """Review r7 on #1848: the mark of the top directory open on ``top`` (``'.'``) and its attributes' bytes."""
    info = os.fstat(top)
    try:
        try:
            attributes = fd_xattrs(top)
        except PermissionError:
            if not (repair and unlock(top)):
                raise
            attributes = fd_xattrs(top)
    except PermissionError:
        # Hidden attributes are never taken as none: the top counts as unmeasured, as any other entry would.
        marks['.'] = (UNMEASURED, info.st_ino)
        return 0
    except (OSError, AttributeError):
        attributes = {}   # a file system without extended attributes
    extra = _xattr_total(attributes)
    marks['.'] = ('d', 0, info.st_mtime_ns, info.st_ino, info.st_ctime_ns, extra, tuple(sorted(attributes)))
    return extra


def _holds(data, values):
    return any(value in data for value in values)


def _darwin_xattr_holds(fd, attribute, values):
    ctypes, _listing, getting, _removing = _darwin_calls()
    name = os.fsencode(attribute)
    size = getting(fd, name, None, 0, 0, 0)
    if size < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    if size == 0:
        return False
    # Only the resource fork accepts a read offset. Read it in chunks like the data fork.
    step = SCAN_CHUNK if name == b'com.apple.ResourceFork' else size
    buffer = ctypes.create_string_buffer(min(step, size))
    overlap = len(values[0])
    tail = b''
    for offset in range(0, size, step):
        count = getting(fd, name, buffer, min(step, size - offset), offset, 0)
        if count < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        chunk = tail + buffer[:count]
        if _holds(chunk, values):
            return True
        tail = chunk[-overlap:]
    return False


def _remove_secret_xattrs(parent, name, mark, values):
    """Strip matching attributes using the same no-follow reads and removals as size accounting."""
    kind, _, _, inode, _, _, attributes = mark
    darwin = sys.platform == 'darwin'
    if not darwin and not hasattr(os, 'getxattr'):
        return 0
    fd = _entry_fd(parent, name, kind)
    path = _proc_path(parent, name) if fd is None and kind != 'l' else None
    missing = {getattr(errno, 'ENOATTR', 0), getattr(errno, 'ENODATA', 0), errno.ENOTSUP, errno.EOPNOTSUPP}
    removed = 0
    try:
        if fd is not None and os.fstat(fd).st_ino != inode:
            raise FileNotFoundError(errno.ENOENT, 'the entry changed')
        if path is not None and os.stat(path, follow_symlinks=False).st_ino != inode:
            raise FileNotFoundError(errno.ENOENT, 'the entry changed')
        for attribute in attributes:
            try:
                hit = _holds(os.fsencode(attribute), values)
                if not hit:
                    if fd is None and path is None:
                        raise PermissionError(errno.EACCES, 'the attributes cannot be read')
                    if darwin:
                        hit = _darwin_xattr_holds(fd, attribute, values)
                    elif fd is not None:
                        hit = _holds(os.getxattr(fd, attribute), values)
                    else:
                        hit = _holds(os.getxattr(path, attribute, follow_symlinks=False), values)
                if hit:
                    remove_entry_xattr(parent, name, kind, attribute, inode=inode)
                    removed += 1
            except OSError as exc:
                if exc.errno not in missing:
                    raise
    finally:
        if fd is not None:
            os.close(fd)
    return removed


def remove_secret_entries(path, rels, values, *, attribute_marks=None, everything=False, failed=None):
    """Remove matching entries in ``rels`` and matching attributes in ``attribute_marks``; the removed entries and attribute count.

    Read through descriptors that never follow a link; a file is read in chunks that overlap by the longest value.
    ``everything``: the values are not known, so every entry in ``rels`` goes.  ``failed`` collects the entries
    that had to go and could not be removed.
    """
    values = sorted({value.encode('utf-8', 'surrogateescape') for value in values if isinstance(value, str) and len(value) >= MIN_SECRET_CHARS},
                    key=len, reverse=True)
    rels = set(rels)
    attribute_marks = (attribute_marks or {}) if values and not everything else {}
    if not (rels or attribute_marks) or not (values or everything):
        return [], 0
    overlap = len(values[0]) if values else 0
    removed, stripped = [], 0
    top = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Deepest first, so a directory's entries go before the directory itself.
        for rel in sorted(rels | attribute_marks.keys(), key=lambda item: item.count('/'), reverse=True):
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
                if rel not in rels:
                    stripped += _remove_secret_xattrs(parent, name, attribute_marks[rel], values)
                    continue
                # Codex P1 on #1848: a name that is not UTF-8 (surrogate escapes) is encoded as the filesystem has it.
                hit = everything or _holds(os.fsencode(rel), values)
                try:
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except PermissionError:
                    # Review r5 on #1848: an ACL hiding the entry is taken off first (macOS).
                    unlock(parent, name)
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not hit and stat.S_ISLNK(info.st_mode):
                    hit = _holds(os.fsencode(os.readlink(name, dir_fd=parent)), values)
                elif not hit and stat.S_ISREG(info.st_mode):
                    try:
                        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    except PermissionError:
                        unlock(parent, name)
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
                elif rel in attribute_marks:
                    stripped += _remove_secret_xattrs(parent, name, attribute_marks[rel], values)
            except FileNotFoundError:
                continue
            except Exception:  # noqa: BLE001 - one entry never stops the rest of the cleanup
                if rel not in rels:
                    if failed is not None:
                        failed.append(rel)
                    continue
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
    return removed, stripped


def _remove_at(parent, name, info):
    if stat.S_ISDIR(info.st_mode):
        _remove_tree_at(parent, name)
    else:
        _unlink_at(parent, name)


def _unlink_at(parent, name, directory=False):
    """Remove ``name`` under directory descriptor ``parent``, never through a link.

    Review r5 on #1848: a ``delete`` deny on the entry or a ``delete_child`` deny on its directory (macOS ACLs) is
    taken off, and a read-only directory gets its owner's permissions back, before one more try.  Review r6: an
    immutable or append-only flag on either is cleared first (``unlock``).
    """
    act = (lambda: os.rmdir(name, dir_fd=parent)) if directory else (lambda: os.unlink(name, dir_fd=parent))
    try:
        act()
    except PermissionError:
        unlock(parent)
        unlock(parent, name)
        os.fchmod(parent, 0o700)
        act()


def _remove_tree_at(parent, name):
    top = _open_child(parent, name, True)
    try:
        # Reopen each directory from the pinned root, as walk does, to keep descriptor use independent of depth.
        pending = [((), None)]
        while pending:
            parts, remove_name = pending.pop()
            fd = _open_dir(top, parts, repair=True)
            if fd is None:
                continue
            if fd == BLOCKED:
                raise PermissionError(errno.EACCES, 'cannot open directory for removal', '/'.join(parts))
            try:
                if remove_name is not None:
                    _unlink_at(fd, remove_name, directory=True)
                    continue
                try:
                    unlock(fd)
                    os.fchmod(fd, 0o700)
                except OSError:
                    pass
                if parts:
                    pending.append((parts[:-1], parts[-1]))
                with os.scandir(fd) as entries:
                    children = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
                for child, is_dir in children:
                    if is_dir:
                        pending.append(((*parts, child), None))
                    else:
                        _unlink_at(fd, child)
            finally:
                os.close(fd)
    finally:
        os.close(top)
    _unlink_at(parent, name, directory=True)


def remove(store, line_id):
    """Erase one line's workspace and installed packages (the owner deleted the line); the entries removed.

    Never beside a run's finish of the same line (``line_lock``).
    """
    if not isinstance(line_id, str) or not LINE_ID.match(line_id):
        return 0
    base = Path(os.path.realpath(store.root)) / ROOT / line_id
    with line_lock(store, line_id):
        try:
            info = os.lstat(base)
        except FileNotFoundError:
            return 0
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(base)
            return 1
        entries = walk(base)[1]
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
        parent = os.open(path.parent, _DIR_FLAGS)
        try:
            if stat.S_ISDIR(info.st_mode):
                _remove_tree_at(parent, path.name)
            else:
                _unlink_at(parent, path.name)
        finally:
            os.close(parent)
    except OSError:
        pass
    if not os.path.lexists(path):
        return 0
    return max(1, walk(path)[1])


# -- one run's view of the workspace ----------------------------------------------------------------------------

class Workspace:
    """One line's workspace as one sandboxed run uses it."""

    def __init__(self, store, line_id, clock=time.monotonic, *, create=True):
        self.store, self.line_id, self.clock = store, line_id, clock
        # ``create=False``: an erased workspace is never brought back (Codex P1 on #1848).
        base = _line_dir(store, line_id, create=create)
        self.root = str(base.parent)
        self.base = str(base)
        self.files, self.envs, self.sealed_root = str(base / FILES), str(base / ENVS), str(base / SEALED)
        #: Review fix 1(b) on #1848: path -> (dev, inode) of each directory Still made or checked for this run.
        self._identities = {path: identity(path) for path in (self.base, self.files, self.envs, self.sealed_root)}
        self.before_bytes = self.before_entries = 0
        self._marks, self._sealed_marks, self._next = {}, {}, 0.0
        self.budget_bytes, self.budget_entries = MAX_BYTES, MAX_ENTRIES
        #: Task 2 on #1848: what existed when this run started (``_known``), and what another run of the line made
        #: while this one was in flight (``_foreign``).  Neither is ever removed for size.
        self._known, self._foreign = frozenset(), set()
        #: Review r5 on #1848: the one sealed folder this run may write (a run that named a secret set), or None.
        self._sealed_folder = None
        #: Review r6 on #1848: the package environment this run uses, never evicted while the run is in flight.
        self._env_dir = None

    def _usage(self, limit=None):
        """``(bytes, entries, marks of the shared files, marks of the sealed folders)``: all of it counts to the cap.

        An entry that could not be measured counts as more than the whole cap (review r5 on #1848).
        """
        used, entries, marks = walk(self.files, limit=limit)
        sealed_bytes, sealed_entries, sealed_marks = walk(self.sealed_root, limit=limit)
        blind = unmeasured(marks) + unmeasured(sealed_marks)
        return used + sealed_bytes + blind * (MAX_BYTES + 1), entries + sealed_entries, marks, sealed_marks

    def sealed(self, combination):
        """The one folder of exactly this combination of secret sets, each at its exact authority; created on first use.

        ``combination`` maps every set a run named to its authority fingerprint (Codex P1 on #1848, twice).  Only a
        run naming exactly the same sets, each as it is now, reaches the folder, and such a run reaches exactly the
        same hosts, so nothing written there can travel to a host the writing run could not reach.  A folder whose
        combination names one of these sets at a binding other than its current registration is erased. Retirement
        holds the line's lock, skips folders in use, and is reported once to the line's next run.
        """
        combination = dict(combination)
        if not combination or not all(isinstance(name, str) and SET_NAME.match(name) and isinstance(binding, str)
                                      and re.fullmatch(r'[a-z0-9]{1,64}', binding) for name, binding in combination.items()):
            raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')
        name = '+'.join(f'{set_name}@{combination[set_name]}' for set_name in sorted(combination))
        hashed = len(name) > 240
        if hashed:
            # A long combination is named by its digest; its sets and bindings are kept beside it (Codex P2 on #1848),
            # where only Still writes (the sandbox may write inside the folder, never in the sealed root).
            name = HASHED + hashlib.sha256(name.encode()).hexdigest()
        try:
            # Review r6 on #1848: retiring folders and making this one hold the line's lock, beside a run's finish,
            # another run's retirement and the line's erase.
            with line_lock(self.store, self.line_id):
                return self._sealed(Path(self.sealed_root), name, hashed, combination)
        except (FileNotFoundError, NotADirectoryError):
            # Review r6 on #1848: the workspace was erased (the line deleted) since this run's workspace was made.
            raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable') from None

    def _sealed(self, root, name, hashed, combination):
        self._migrate_hashed(root)
        # Snapshot candidates before reading registrations so a newly created folder cannot enter a stale scan.
        entries = sorted(root.iterdir())
        current = self._registered_bindings(combination)
        # Review r6 on #1848: a folder another run of the line is using now is never retired under it.
        in_use = {os.path.basename(other._sealed_folder) for other in self._others() if other._sealed_folder}
        retired = []
        for entry in entries:
            if entry.name == name or entry.name.endswith(SEALED_SETS) or entry.name in in_use:
                continue
            others = self._sealed_combination(root, entry.name)
            if others is None or any(others.get(set_name) not in (None, binding)
                                     for set_name, binding in current.items()):
                erase(entry)
                try:
                    os.unlink(root / (entry.name + SEALED_SETS))
                except FileNotFoundError:
                    pass
                # Told once to the line's next run: a re-saved set starts with an empty sealed folder.
                retired.append(RETIRED + ','.join(sorted(others or ())))
        if hashed and not os.path.lexists(root / (name + SEALED_SETS)):
            fd = os.open(root / (name + SEALED_SETS), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w') as handle:
                json.dump(combination, handle, sort_keys=True)
        repaired = []
        path = _ensure_dir(root, name, repaired)
        if repaired or retired:
            _note_repaired(self.base, [*retired, *(f'{SEALED}/{entry}' for entry in repaired)])
        self._identities[str(path)] = identity(path)
        self._sealed_folder = str(path)
        return str(path)

    def _registered_bindings(self, names):
        """Read the bindings for retirement while holding the line lock, including after a package install."""
        from .api_credentials import fingerprint
        from .api_requests import CODE_KIND, slots
        return {name: fingerprint(name, slot)[:16] for name, slot in slots(self.store).items()
                if name in names and slot.get('kind') == CODE_KIND}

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

    # -- one run: measure, watch, finish --------------------------------------------------------------------

    @staticmethod
    def _keys(trees):
        """What exists, by identity: ``('e', tree, inode)`` per entry and ``('x', tree, inode, name)`` per attribute."""
        keys = set()
        for tree, marks in enumerate(trees):
            for mark in marks.values():
                if mark[0] == UNMEASURED:
                    continue
                keys.add(('e', tree, mark[3]))
                keys.update(('x', tree, mark[3], name) for name in mark[6])
        return keys

    def start(self):
        """Measure before the run: a full workspace may shrink, never grow (the run's budget).

        A workspace under the cap has exactly the cap as its budget; one over it keeps its own size and may only
        shrink.  The first size check runs at once.  Task 2 on #1848: what exists now is this run's start snapshot,
        and the run joins the line's runs in flight until it is released.
        """
        with line_lock(self.store, self.line_id):
            self.before_bytes, self.before_entries, self._marks, self._sealed_marks = self._usage()
            self._known, self._foreign = frozenset(self._keys((self._marks, self._sealed_marks))), set()
            with _lines_lock:
                _in_flight.setdefault(_line_key(self.store, self.line_id), set()).add(self)
        self.budget_bytes = MAX_BYTES if self.before_bytes <= MAX_BYTES else self.before_bytes
        self.budget_entries = MAX_ENTRIES if self.before_entries <= MAX_ENTRIES else self.before_entries
        self._next = self.clock()
        return self

    def release(self):
        """The run is over: it leaves the line's runs in flight (idempotent)."""
        key = _line_key(self.store, self.line_id)
        with _lines_lock:
            flights = _in_flight.get(key)
            if flights is not None:
                flights.discard(self)
                if not flights:
                    del _in_flight[key]

    def _others(self):
        with _lines_lock:
            return [other for other in _in_flight.get(_line_key(self.store, self.line_id), ()) if other is not self]

    def _surely_mine(self, key, others):
        """Whether ``key`` is surely this run's own making: absent when it started, made by no run of the line that
        finished meanwhile, and present when every other run still in flight started (so none of them made it)."""
        return key not in self._known and key not in self._foreign and all(key in other._known for other in others)

    def full(self):
        return self.before_bytes >= MAX_BYTES or self.before_entries >= MAX_ENTRIES

    def file_limit(self):
        """Cap the resulting file size, allowing an existing writable file to use the remaining budget."""
        if self._sealed_folder is None:
            marks = self._marks.values()
        else:
            prefix = os.path.basename(self._sealed_folder) + '/'
            marks = (mark for rel, mark in self._sealed_marks.items() if rel.startswith(prefix))
        largest = max((mark[1] for mark in marks if mark[0] == 'f'), default=0)
        return max(MIN_FILE_LIMIT, largest + self.budget_bytes - self.before_bytes)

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

    @staticmethod
    def _over_cap(used, entries):
        return used > MAX_BYTES or entries > MAX_ENTRIES

    @staticmethod
    def _at(path, rel, act):
        """``act(parent_fd, name)`` on entry ``rel`` under ``path``, its parent opened without following a link."""
        parts = rel.split('/')
        try:
            top = os.open(path, _DIR_FLAGS)
        except OSError:
            return None
        try:
            parent = _open_dir(top, parts[:-1], repair=True)
            if parent is None or parent == BLOCKED:
                return None
            try:
                return act(parent, parts[-1])
            except OSError:
                return None
            finally:
                os.close(parent)
        finally:
            os.close(top)

    @classmethod
    def _take(cls, path, rel, mark):
        """Remove one entry a run made, never through a link and only while it is still that entry (its inode)."""
        def act(parent, name):
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if info.st_ino != mark[3]:
                return False
            # The run may have made the directory read-only or denied deleting by an ACL; both are undone.
            _unlink_at(parent, name, directory=stat.S_ISDIR(info.st_mode))
            return True
        return bool(cls._at(path, rel, act))

    @classmethod
    def _take_attribute(cls, path, rel, mark, attribute):
        """Remove one extended attribute a run added; the bytes it took, or None."""
        def act(parent, name):
            size = entry_xattrs(parent, name, mark[0], repair=True).get(attribute)
            if size is None:
                return None
            remove_entry_xattr(parent, name, mark[0], attribute, inode=mark[3])
            return len(os.fsencode(attribute)) + size
        return cls._at(path, rel, act)

    def _trim(self, used, entries, others):
        """Task 2 on #1848: what this run surely made itself goes, newest first, until the workspace is under the cap.

        Only entries whose path and inode both were absent when the run started, and that no other run of the line
        may have made, are candidates; anything that was there before (a file the run appended to, rewrote in place
        or atomically replaced, renamed or moved) is never removed or truncated.  Files and links first, then folders
        the run made that are empty by then (one may hold what was there before), then attributes the run added.
        Review r6: a sealed folder itself and its set record are never taken; ``used`` is the measured size only.
        """
        removed, files, folders, attributes = 0, [], [], []
        for tree, (path, before) in enumerate(((self.files, self._marks), (self.sealed_root, self._sealed_marks))):
            for rel, mark in walk(path)[2].items():
                if mark[0] == UNMEASURED:
                    continue
                # Review r6 on #1848: a sealed folder and its set record are Still's, never a run's to lose for size.
                # Review r7: the attributes a run surely added to a write root itself (the shared files' top, a
                # sealed folder that was there when the run started) are taken back like any other attribute.
                if tree == 1 and '/' not in rel:
                    if rel != '.' and rel in before and mark[0] == 'd':
                        attributes.extend((path, rel, mark, name) for name in mark[6]
                                          if self._surely_mine(('x', tree, mark[3], name), others))
                    continue
                if rel not in before and self._surely_mine(('e', tree, mark[3]), others):
                    (folders if mark[0] == 'd' else files).append((path, rel, mark))
                attributes.extend((path, rel, mark, name) for name in mark[6]
                                  if self._surely_mine(('x', tree, mark[3], name), others))
        files.sort(key=lambda item: item[2][4], reverse=True)
        for path, rel, mark in files:
            if not self._over_cap(used, entries):
                return removed
            if self._take(path, rel, mark):
                removed, entries = removed + 1, entries - 1
                used -= (mark[1] if mark[0] == 'f' else 0) + mark[5]
        folders.sort(key=lambda item: (item[1].count('/'), item[2][4]), reverse=True)
        for path, rel, mark in folders:
            if not self._over_cap(used, entries):
                return removed
            if self._take(path, rel, mark):
                removed, entries, used = removed + 1, entries - 1, used - mark[5]
        for path, rel, mark, name in attributes:
            if not self._over_cap(used, entries):
                return removed
            taken = self._take_attribute(path, rel, mark, name)
            if taken is not None:
                removed, used = removed + 1, used - taken
        return removed

    def _note_over_cap(self, over):
        """Whether the owner is to be told now: once per stretch over the cap (a marker in the line's directory)."""
        target = os.path.join(self.base, OVER_CAP)
        if not over:
            try:
                os.unlink(target)
            except OSError:
                pass
            return False
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        except OSError:
            return False
        return True

    def finish(self, secret_values=(), *, everything=False):
        """After the run: remove what holds a secret value, keep the size under the cap, report it (numbers only).

        ``everything``: the run held secret values Still cannot name now, so every entry it changed goes.  One
        finish at a time per line; the run leaves the line's runs in flight however this ends.
        """
        try:
            with line_lock(self.store, self.line_id):
                return self._finish(secret_values, everything)
        finally:
            self.release()

    @staticmethod
    def _changed(before, now):
        """The entries whose mark differs from the start snapshot; a directory that only had its entries changed
        counts by those entries, not as a whole."""
        return [rel for rel, mark in now.items() if before.get(rel) != mark
                and not (mark[0] == 'd' and before.get(rel, ('',))[0] == 'd')]

    def _touched(self, marks, sealed_marks):
        """Whether an entry was made, changed or removed in the shared files or inside a sealed folder since the
        run started.  The sealed folders themselves (and their set records) are Still's: one made or retired for
        this run is not the run's use.  Review r6 on #1848: an entry that cannot be measured at the finish may hide
        anything the run wrote inside it, so it counts as touched."""
        if unmeasured(marks) or unmeasured(sealed_marks):
            return True
        # Review r7 on #1848: the attributes of a write root itself (the shared files' top, each sealed folder) are
        # the run's use too, though the folder itself is Still's.
        # A sealed folder made or retired for this run is compared only where it was there at both ends.
        tops = [(before, now, rel) for before, now in ((self._marks, marks), (self._sealed_marks, sealed_marks))
                for rel in before if (rel == '.' and now is marks) or (now is sealed_marks and rel != '.'
                                                                       and '/' not in rel and rel in now)]
        if any(before[rel][5:7] != now.get(rel, (None,) * 7)[5:7] for before, now, rel in tops):
            return True
        inside = lambda found: {rel: mark for rel, mark in found.items() if '/' in rel}  # noqa: E731
        return any(self._changed(before, now) or set(before) - set(now)
                   for before, now in ((self._marks, marks), (inside(self._sealed_marks), inside(sealed_marks))))

    def _finish(self, secret_values, everything):
        others = self._others()
        checking = bool(everything or any(isinstance(value, str) and len(value) >= MIN_SECRET_CHARS
                                          for value in secret_values))
        used, entries, marks, sealed_marks = self._usage()
        changed = self._changed(self._marks, marks)
        sealed_changed = self._changed(self._sealed_marks, sealed_marks)
        touched = self._touched(marks, sealed_marks)
        removed, stripped, quarantined, unchecked = [], 0, False, 0
        if checking:
            # Review r5 on #1848: a run that named a secret set could write only its own sealed folder (``sandbox``),
            # so only that folder is scanned and cleaned; the shared files, which it could not change, are left
            # exactly as they are (whatever other runs of the line did to them).
            if self._sealed_folder is not None:
                top = os.path.basename(self._sealed_folder)
                prefix = top + '/'
                path, tree, before, now = self.sealed_root, 1, self._sealed_marks, sealed_marks
                scope = [rel for rel in sealed_changed if rel.startswith(prefix)]
                attribute_scope = (rel for rel in now if rel == top or rel.startswith(prefix))
            else:
                path, tree, before, now, scope = self.files, 0, self._marks, marks, changed
                attribute_scope = iter(now)
            targets = [rel for rel in scope if now[rel][0] != UNMEASURED]
            attribute_marks = {}
            if not everything:
                # Existing directories and the write root also carry attributes. Scan those without treating the
                # directory itself as new or scanning/removing it by name.
                attribute_marks = {rel: now[rel] for rel in attribute_scope if now[rel][0] != UNMEASURED
                                   and now[rel][6] and before.get(rel) != now[rel]}
            if everything:
                # The values are unknown, so only what this run surely made goes: never an entry of its start
                # snapshot (an appended or rewritten file that was there before), nor one another run may have made.
                targets = [rel for rel in targets if self._surely_mine(('e', tree, now[rel][3]), others)]
            failed = []
            removed, stripped = remove_secret_entries(path, targets, secret_values, attribute_marks=attribute_marks,
                                                       everything=everything, failed=failed)
            blocked = [rel for rel in scope if now[rel][0] == UNMEASURED]
            if self._sealed_folder is not None:
                # What could not be checked stays in the sealed folder, which only a run naming exactly the same
                # sets at the same authority reaches; it is counted, never moved with anything else.
                unchecked = len(failed) + len(blocked)
            elif failed or blocked:
                # A finish holding values without a sealed folder (``code_run`` never makes one: every run naming
                # a set is sealed) fails closed: the shared files leave reach.
                quarantined = True
                self._quarantine()
        if removed or stripped or quarantined:
            used, entries, marks, sealed_marks = self._usage()
        trimmed = 0
        # Review r6 on #1848: what could not be measured counts as over the cap, but nothing is trimmed for it: only
        # what was measured over the cap is (the workspace is then reported over the cap and may only shrink).
        measured = used - (unmeasured(marks) + unmeasured(sealed_marks)) * (MAX_BYTES + 1)
        if self._over_cap(measured, entries):
            trimmed = self._trim(measured, entries, others)
            if trimmed:
                used, entries, marks, sealed_marks = self._usage()
        # What this run leaves made is another run's for the line's runs still in flight.
        made = self._keys((marks, sealed_marks)) - self._known
        for other in others:
            other._foreign |= made
        summary = {'line': self.line_id, 'bytes': used, 'entries': entries, 'cap_bytes': MAX_BYTES,
                   'cap_entries': MAX_ENTRIES, 'changed': len(changed),
                   # Review r5 on #1848: whether the workspace (shared files or a sealed folder) changed while the
                   # run went, a runtime fact the check proof is decided by.
                   'touched': touched}
        blind = unmeasured(marks) + unmeasured(sealed_marks)
        if blind:
            summary['unmeasured'] = blind
        if unchecked:
            summary['unchecked'] = unchecked
        if removed:
            summary['removed_secret_entries'] = len(removed)
        if stripped:
            summary['removed_secret_attributes'] = stripped
        if trimmed:
            summary['removed_over_cap'] = trimmed
        if quarantined:
            summary['quarantined'] = True
        over = self._over_cap(used, entries)
        if over:
            # Nothing that was there before is taken for size: the workspace stays over, may only shrink, and the
            # owner is told once.
            summary['over_cap'] = True
        if self._note_over_cap(over):
            summary['tell_owner'] = True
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

    def sandbox(self, env_dir=None, sealed=(), *, resources=None):
        """What the sandbox adds for this run: this workspace, its environment read-only, everything else denied.

        ``sealed`` (Codex P1 on #1848): for a run holding some set's in-code values as real values, every set it
        named and that set's authority fingerprint.  Such a run reaches only those sets' hosts, so it must not leave
        anything where a run reaching other hosts reads: the shared files are read-only to it, and it writes only
        the sealed folder of exactly that combination (``STILL_SEALED_DIR``).  No scan can find every encoding of a
        value (another encoding, an extended attribute, a timestamp), so the boundary is where the run can write.

        ``pinned`` (review fix 1 on #1848): every granted directory with the device and inode Still made it with;
        the session checks them again right before the sandbox starts, and the runner once more after it resolved
        the paths. The runner's ``resources`` stack keeps the referenced inodes allocated through both checks.
        ``pins``: one name inside each writable directory that the sandbox protects, so the directory itself can be
        neither removed nor swapped for a link from inside.
        """
        read, write, env = [self.files], [self.files], {'STILL_WORKSPACE': self.files}
        if sealed:
            folder = self.sealed(sealed)
            self._sealed_folder = folder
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
        if resources is not None:
            hold_identities(pinned, resources)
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
        # Review r6 on #1848: chosen under the lock an eviction holds, so an environment is never taken between
        # being found here and being marked as this run's.
        with _env_lock, self.store.db() as db:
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
            self._env_dir = str(path)
        return path

    def _envs_in_use(self):
        """The environments (digests) this run and the line's other runs in flight use now."""
        with _lines_lock:
            runs = [self, *_in_flight.get(_line_key(self.store, self.line_id), ())]
        return {os.path.basename(run._env_dir) for run in runs if run._env_dir}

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
        from .owner_forget import workspace_erase_pending
        # Review r8 on #1848: what goes is only moved aside under the database's write lock (a rename, which never
        # follows the name it moves) and deleted after the commit, so a large tree never holds the lock every other
        # write of Still waits on.  Moved, it is no longer where a later install of the same pins puts its own.
        doomed = []
        try:
            with _env_lock, self.store.db() as db:
                # Review r7 on #1848: checked and recorded holding the database's write lock, which a line's delete
                # needs to commit: an install that ends after its line was deleted (in this process or another)
                # records nothing, so no row outlives the line's erase.
                db.execute('BEGIN IMMEDIATE')
                try:
                    same = identity(self.base) == self._identities.get(self.base)
                except CodeRunError:
                    same = False
                if not same or workspace_erase_pending(db, self.line_id):
                    # A line directory that is no longer the one checked is never written into.
                    doomed.append(self._set_aside(target) if same else Path(target))
                    raise _refuse('code_run.workspace_unavailable', 'code_run_workspace_unavailable')
                db.execute('INSERT OR REPLACE INTO line_workspace_envs VALUES (?,?,?,?,?,?)',
                           (self.line_id, digest, json.dumps(sorted(packages)), used, now, now))
                self._env_dir = str(target)
                # Review r6 on #1848: an environment a run of the line in flight uses is never evicted under it; the
                # line may then keep more than ``MAX_ENVS`` until a later install finds it unused.
                in_use = self._envs_in_use()
                old = [row['digest'] for row in db.execute(
                    'SELECT digest FROM line_workspace_envs WHERE line_id=? ORDER BY used DESC',
                    (self.line_id,))][MAX_ENVS:]
                for name in old:
                    if name == digest or name in in_use:
                        continue
                    try:
                        aside = self._set_aside(Path(self.envs) / name, fallback=False)
                    except OSError:
                        continue   # kept, and recorded, until a later install moves it
                    db.execute('DELETE FROM line_workspace_envs WHERE line_id=? AND digest=?', (self.line_id, name))
                    doomed.append(aside)
        finally:
            for path in doomed:
                erase(path)
            self._empty_trash()
        return target

    def _set_aside(self, path, fallback=True):
        """Move ``path`` into the line's trash (never following it); where it went.

        ``fallback``: when it cannot be moved there (a staging directory elsewhere, a line already erased), ``path``
        itself, deleted where it is.
        """
        trash = Path(self.base) / TRASH
        try:
            try:
                os.mkdir(trash, 0o700)   # never brings back an erased line's directory: its parent must exist
            except FileExistsError:
                pass
            _real_dir(trash)
            aside = trash / uuid.uuid4().hex[:16]
            os.rename(path, aside)
            return aside
        except (OSError, CodeRunError):
            if fallback:
                return Path(path)
            raise

    def _empty_trash(self):
        """Delete what an install moved aside and could not delete (a stop between the move and the delete)."""
        try:
            if identity(self.base) != self._identities.get(self.base):
                return   # not the line directory this run checked
            fd = os.open(Path(self.base) / TRASH, _DIR_FLAGS)
        except (OSError, CodeRunError):
            return
        try:
            names = os.listdir(fd)
        finally:
            os.close(fd)
        for name in names:
            erase(Path(self.base) / TRASH / name)

    def environments(self):
        ensure_schema(self.store)
        with self.store.db() as db:
            return [json.loads(row['packages']) for row in db.execute(
                'SELECT packages FROM line_workspace_envs WHERE line_id=? ORDER BY used DESC', (self.line_id,))]


# -- what a run and the owner's AI are told ---------------------------------------------------------------------

def line_usage(base):
    """``(bytes, entries)`` a line's cap counts: its shared files and every sealed folder (Codex P2 on #1848)."""
    used, entries, marks = walk(Path(base) / FILES)
    sealed_bytes, sealed_entries, sealed_marks = walk(Path(base) / SEALED)
    blind = unmeasured(marks) + unmeasured(sealed_marks)
    return used + sealed_bytes + blind * (MAX_BYTES + 1), entries + sealed_entries


def run_text(store, line_id, work_id=None, lang='ko'):
    """What a run of the line reads about its workspace (and, once, what Still repaired in it)."""
    try:
        used, entries = line_usage(Path(os.path.realpath(store.root)) / ROOT / line_id)
        with line_lock(store, line_id):
            notes = take_repaired(store, line_id)
    except Exception:  # noqa: BLE001 - a workspace that cannot be read leaves the run's input as before
        return ''
    lines = [msg('lines.workspace_run', lang, used=_mb(used), cap=_mb(MAX_BYTES), entries=entries)]
    repaired = [name for name in notes if not name.startswith(RETIRED)]
    retired = sorted({set_name for name in notes if name.startswith(RETIRED)
                      for set_name in name[len(RETIRED):].split(',') if set_name})
    if repaired:
        # Review fix 2 on #1848: told once.
        lines.append(msg('lines.workspace_repaired', lang, folders=', '.join(repaired)))
    if any(name.startswith(RETIRED) for name in notes):
        # Review r6 on #1848: told once, so the AI can tell the owner why kept results are gone.
        lines.append(msg('lines.workspace_sealed_retired', lang, sets=', '.join(retired) or '?'))
    return '\n'.join(lines)


def recover(store):
    """At service start and on the periodic sweep (review fix 6 on #1848): a line deletion committed before its
    files were erased finishes erasing."""
    from .owner_forget import OwnerForget
    return {'erased': OwnerForget(store).settle_workspaces()}


def read_part(store, line_id):
    """The line read's view: the workspace size (numbers only)."""
    try:
        used, entries = line_usage(Path(os.path.realpath(store.root)) / ROOT / line_id)
    except Exception:  # noqa: BLE001
        return {}
    return {'workspace': {'bytes': used, 'entries': entries, 'cap_bytes': MAX_BYTES, 'cap_entries': MAX_ENTRIES}}

