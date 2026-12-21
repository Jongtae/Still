"""Run one command until it ends, its time is up or its caller is gone (#2092, #2100); development process only.

    python bounded_run.py [--started <file>] [--left <file>] <seconds> -- <command> [args...]

The caller holds this process's stdin open. When that pipe closes, for any reason including SIGKILL of the
caller, the command and every descendant found are stopped, also those in a session of their own: a sandbox
server left behind would go on calling a model. The same happens when the command ends by itself. This process does
not end while one it found still runs, so a file lock handed over with ``pass_fds`` stays held until then.

Finding a descendant must not depend on its parent still being there:

- Linux: this process is the subreaper of its descendants, so an orphan becomes its child. Nothing gets past that.
- macOS has no subreaper. An orphan is found by the kernel's id of the process that started it, by the run's name in
  its environment, or by its session. All three can be lost together: the id when an orphan replaces its program,
  the name when it clears its environment or is a system program such as ``/bin/sh``, which does not show one, and
  the session when it starts its own. What it cannot lose is its coalition, the group of everything one app started.
  An orphan of this coalition, younger than this run and without another trace, may come from this run or from
  another session of the same app, so it is not signalled but reported.

``--left`` names a file for what became of the descendants: ``stopped`` when one outlived the command and had to be
stopped, ``unplaced`` when an orphan was alive at the end that may have come from this run, and last ``done``. Without
``done`` the clean-up did not finish and nothing is known. Not reported: an unplaced one that ended before that, and
what a system service starts on request, which is no descendant.
The ids and the coalition come from ``proc_pidinfo`` flavors that Apple does not document; without them nothing starts.

With ``--started`` the file is created when the command starts and stdin is ignored: that is the inner run of a command
that first queued for a lock. Exit codes: the command's own, 124 for time, 125 for a lost caller.
"""
import argparse
import ctypes
import os
from pathlib import Path
import select
import signal
import struct
import subprocess
import sys
import time
import uuid

TIMED_OUT, CALLER_GONE = 124, 125
GRACE_SECONDS = 10
#: The outer run gives a nested one time to finish its own clean-up and report.
OUTER_GRACE_SECONDS = 30
WATCH_SECONDS = 0.5
#: A command's own helpers get this long to end after it before they count as left over.
LINGER_SECONDS = 2
#: Variables with this prefix name the runs a process belongs to; a nested run adds its own.
RUN_PREFIX = 'RESEARCH_RUN_'
MAC = sys.platform == 'darwin'
_libc = ctypes.CDLL(None, use_errno=True)


def _ids(pid):
    """macOS: a process's unique id, its starter's and its coalition's, or ``None`` when it is gone or another user's."""
    ids, group = ctypes.create_string_buffer(56), ctypes.create_string_buffer(40)
    if (_libc.proc_pidinfo(pid, 17, ctypes.c_uint64(0), ids, 56) != 56             # PROC_PIDUNIQIDENTIFIERINFO
            or _libc.proc_pidinfo(pid, 20, ctypes.c_uint64(0), group, 40) != 40):  # PROC_PIDCOALITIONINFO
        return None
    return (*struct.unpack_from('QQ', ids, 16), *struct.unpack_from('Q', group))


def _carries(pid, name):
    """macOS: whether a process was started with this variable. What was read is not kept, shown or raised."""
    query, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(0)        # CTL_KERN, KERN_PROCARGS2
    if _libc.sysctl(query, 3, None, ctypes.byref(size), None, 0):
        return False
    found = ctypes.create_string_buffer(size.value)
    return not _libc.sysctl(query, 3, found, ctypes.byref(size), None, 0) and b'\0' + name.encode() in found.raw


def _session(pid):
    try:
        return os.getsid(pid)
    except (ProcessLookupError, PermissionError):
        return None


class Family:
    """Every process that came from one, remembered by start time so a reused number is never signalled."""

    def __init__(self, root=None, name=None):
        self.root, self.name, self.known, self.unplaced = root or os.getpid(), name, {}, []
        self.ids, self.sessions, self.child = {}, set(), None
        if MAC:
            own = _ids(self.root)
            if own is None:
                raise RuntimeError('This system does not say which process started another')
            self.ids[self.root], self.coalition = own[0], own[2]
            if _session(self.root) == self.root:
                self.sessions.add(self.root)
        self.update()

    def update(self):
        """Look again; returns the running descendants."""
        look = subprocess.Popen(['ps', '-axo', 'pid=,ppid=,stat=,lstart='], stdout=subprocess.PIPE, text=True,
                                env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        rows = [line.split(None, 3) for line in look.communicate()[0].splitlines()]
        if look.returncode or not rows:
            raise RuntimeError('The process table cannot be read')
        born, children, ended = {}, {}, set()
        for pid, parent, state, started in (row for row in rows if len(row) == 4):
            if int(pid) != look.pid:
                born[int(pid)] = started
                children.setdefault(int(parent), []).append(int(pid))
                if state[0] == 'Z':
                    ended.add(int(pid))         # it still leads to a child that has not been handed over yet
                    if int(parent) == self.root == os.getpid() and int(pid) != self.child:
                        self._reap(int(pid))
        found = [pid for pid, started in self.known.items() if born.get(pid) == started]
        self._follow(found, [self.root], children, born)
        if MAC:
            self._orphans(found, children, born)
            # A number is free again once its session is empty.
            self.sessions &= {self.root, *map(_session, found)}
        return [pid for pid in found if pid not in ended]

    @staticmethod
    def _reap(pid):
        """An orphan taken in has no other parent to collect it, and a runner may wait for its number to go away."""
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass

    def _follow(self, found, parents, children, born):
        parents = [*parents, *found]
        for parent in parents:
            for pid in children.get(parent, ()):
                if pid not in found and pid != self.root:
                    self._add(pid, born, found)
                    parents.append(pid)

    def _add(self, pid, born, found):
        found.append(pid)
        self.known[pid] = born[pid]
        if MAC:
            if ids := _ids(pid):
                self.ids[pid, born[pid]] = ids[0]
            if _session(pid) == pid:
                self.sessions.add(pid)

    def _orphans(self, found, children, born):
        while True:
            mine, self.unplaced, known = [], [], set(self.ids.values())
            for pid in children.get(1, ()):
                ids = None if pid in found or pid == self.root else _ids(pid)
                if not ids or ids[0] < self.ids[self.root] or ids[2] != self.coalition:
                    continue
                if 1 < ids[1] < self.ids[self.root]:
                    continue                                # its starter is older than this run
                if ids[1] in known or _session(pid) in self.sessions or self.name and _carries(pid, self.name):
                    mine.append(pid)
                elif not _carries(pid, RUN_PREFIX):         # that would be another run's
                    self.unplaced.append(pid)
            if not mine:
                return
            for pid in mine:
                self._add(pid, born, found)
            self._follow(found, mine, children, born)

    def stop(self, grace=GRACE_SECONDS):
        """Return only when nothing found runs any more."""
        begun, asked = time.monotonic(), set()
        while found := self._look():
            late = time.monotonic() - begun >= grace
            for pid in found:
                if late or pid not in asked:
                    asked.add(pid)
                    try:
                        os.kill(pid, signal.SIGKILL if late else signal.SIGTERM)
                    except (ProcessLookupError, PermissionError):
                        pass
            time.sleep(0.2)

    def _look(self):
        """What runs now. Nothing does only when two looks agree: an ending parent can hide its child from one.

        A failed look is no proof that nothing runs, so the lock stays held until one succeeds.
        """
        empty = 0
        while empty < 2:
            try:
                if found := self.update():
                    return found
                empty += 1
                time.sleep(0.1)
            except (OSError, RuntimeError):
                time.sleep(1)
        return []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--started', type=Path)
    parser.add_argument('--left', type=Path)
    parser.add_argument('seconds', type=float)
    argv = sys.argv[1:] if argv is None else argv
    cut = argv.index('--')
    args, command = parser.parse_args(argv[:cut]), argv[cut + 1:]

    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    if sys.platform == 'linux' and _libc.prctl(36, 1, 0, 0, 0):         # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'This process cannot take in the orphans of its command')
    if _session(0) != os.getpid():
        try:
            os.setsid()         # a session of its own is one more trace of its descendants
        except PermissionError:
            pass                # it leads its process group already
    family = Family(name=RUN_PREFIX + uuid.uuid4().hex)
    if args.started:
        args.started.touch()
    deadline = time.monotonic() + args.seconds
    ended = False
    try:
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, env={**os.environ, family.name: '1'})
        family.child = child.pid
        _try(family.update)     # so what it starts has a known parent even if it ends at once
        looked = time.monotonic()
        while (code := child.poll()) is None:
            if time.monotonic() >= deadline:
                return TIMED_OUT
            if time.monotonic() - looked >= WATCH_SECONDS:
                _try(family.update)
                looked = time.monotonic()
            if args.started:
                time.sleep(0.1)
            elif select.select([0], [], [], 0.1)[0] and not os.read(0, 1024):
                return CALLER_GONE
        ended = True
        return code if code >= 0 else 128 - code
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)       # a second one must not cut the clean-up short
        lingers = time.monotonic() + LINGER_SECONDS
        while (left := family._look()) and ended and time.monotonic() < lingers:
            time.sleep(0.1)
        family.stop(GRACE_SECONDS if args.started else OUTER_GRACE_SECONDS)
        if args.left:
            words = ['stopped'] * bool(ended and left) + ['unplaced'] * bool(family.unplaced) + ['done']
            args.left.write_text('\n'.join(words) + '\n')


def _try(look):
    """One look that failed under load does not end a healthy run; the next one follows shortly."""
    try:
        look()
    except (OSError, RuntimeError):
        pass


if __name__ == '__main__':
    sys.exit(main())
