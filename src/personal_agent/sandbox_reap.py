"""Every process of one code-run sandbox ends with the run (#1833, review fix 3 on #1848).

The runner stops a run by killing the sandbox's process group.  Code can leave that group (``fork`` then
``setsid``), and on macOS such a process kept running after a cancel, a timeout, a stop or a delete, still able to
write the line's workspace.

- **Linux.** sandbox-runtime starts bubblewrap with ``--unshare-pid`` and ``--die-with-parent``: every process of
  the run lives in its own PID namespace, whose init dies with bubblewrap, and the kernel then kills the whole
  namespace.  Killing the group is enough; nothing is done here.
- **macOS.** Seatbelt has no process namespace.  What every process of one sandbox shares, and no other process
  has, is its sandbox profile: the run's own directory is readable in it, and one marker file inside that directory
  is read-denied.  ``sandbox_check(3)`` (libsystem_sandbox, the call ``sandbox-exec`` itself rests on) asks the
  kernel, per process, what its profile allows.  A process of this user that is sandboxed, may read the run
  directory and may not read the marker belongs to this run, whatever its parent, group or session; it is stopped,
  then killed, until none is left.

Existing Solutions Review: a process tree walk (``psutil``, ``pgrep -P``) misses a process that was reparented by
``setsid`` and a double fork; a job object or cgroup does not exist on macOS; ``sandbox_check`` is the platform's own
answer for "which processes does this sandbox hold".  Denying ``process-fork`` would break ``subprocess`` and
``multiprocessing`` in the owner's AI's code, and sandbox-runtime does not offer it.
"""
from __future__ import annotations

import ctypes
import os
import signal
import stat
import sys
import time

#: The read-denied file inside a run's directory by which its processes are told apart.
MARKER = '.still-sandbox-marker'
#: ``SANDBOX_FILTER_PATH`` and ``SANDBOX_CHECK_NO_REPORT`` (sandbox/libsandbox.h).
_FILTER_PATH, _NO_REPORT = 1, 0x40000000
#: ``PROC_UID_ONLY`` (sys/proc_info.h).
_PROC_UID_ONLY = 4
REAP_SECONDS = 10

_calls = None


def _load():
    global _calls
    if _calls is None:
        try:
            system = ctypes.CDLL('/usr/lib/libSystem.dylib', use_errno=True)
            check = system.sandbox_check
            check.restype = ctypes.c_int
            # Three fixed parameters; the path is passed as the variadic fourth.
            check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            listpids = system.proc_listpids
            listpids.restype = ctypes.c_int
            listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
            _calls = (check, listpids)
        except (OSError, AttributeError):
            _calls = False
    return _calls


def available():
    return sys.platform == 'darwin' and bool(_load())


def _pids():
    _check, listpids = _load()
    size = listpids(_PROC_UID_ONLY, os.getuid(), None, 0)
    if size <= 0:
        return []
    count = size // ctypes.sizeof(ctypes.c_int) + 64
    buffer = (ctypes.c_int * count)()
    size = listpids(_PROC_UID_ONLY, os.getuid(), buffer, ctypes.sizeof(buffer))
    return [pid for pid in buffer[:max(0, size) // ctypes.sizeof(ctypes.c_int)] if pid > 0 and pid != os.getpid()]


def _allowed(pid, path):
    check, _listpids = _load()
    return check(pid, b'file-read-data', _FILTER_PATH | _NO_REPORT, ctypes.c_char_p(os.fsencode(path))) == 0


def members(workdir):
    """The processes of this user that run inside the sandbox of run directory ``workdir``."""
    if not available():
        return []
    check, _listpids = _load()
    marker = os.path.join(workdir, MARKER)
    if not os.path.isfile(marker):
        return []
    found = []
    for pid in _pids():
        try:
            if check(pid, None, 0) != 1:
                continue
            if _allowed(pid, workdir) and not _allowed(pid, marker):
                found.append(pid)
        except OSError:
            continue
    return found


def prepare(workdir):
    """Create the marker the sandbox will deny; its path for the session's ``denyRead`` (None where not needed)."""
    if not available():
        return None
    marker = os.path.join(workdir, MARKER)
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        os.close(fd)
    except FileExistsError:
        # A later session in the same run directory (a library check): the earlier sandbox could not touch it.
        info = os.lstat(marker)
        if not stat.S_ISREG(info.st_mode):
            os.unlink(marker)
            return prepare(workdir)
    return marker


def reap(workdir, seconds=REAP_SECONDS):
    """Stop, then kill, every process left in the sandbox of ``workdir``; how many are still alive (0 when done).

    Stopped first, so none can fork another while the rest are found; then killed; repeated until a pass finds none.
    """
    if not available() or not os.path.isfile(os.path.join(workdir, MARKER)):
        return 0
    deadline = time.monotonic() + seconds
    while True:
        found = members(workdir)
        if not found:
            return 0
        for sig in (signal.SIGSTOP, signal.SIGKILL):
            for pid in found:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
                except OSError:
                    continue
        if time.monotonic() > deadline:
            return len(members(workdir))
        time.sleep(0.05)
