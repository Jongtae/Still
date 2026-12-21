"""Run one command until it ends, its time is up or its caller is gone (#2092); development process only.

    python bounded_run.py [--started <file>] <seconds> -- <command> [args...]

The caller holds this process's stdin open. When that pipe closes, for any reason including SIGKILL of the
caller, the command and every process it started are stopped, also those in a session of their own: a sandbox
server left behind would go on calling a model. The same happens when the command ends by itself. A file lock handed
over with ``pass_fds`` therefore stays held until nothing of the command runs any more. With ``--started`` the file
is created when the command starts and stdin is ignored: that is the inner run of a command that first queued for a
lock. Exit codes: the command's own, 124 for time, 125 for a lost caller.
"""
import argparse
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

TIMED_OUT, CALLER_GONE = 124, 125
GRACE_SECONDS = 10
WATCH_SECONDS = 1


class Family:
    """The processes that came from one, remembered by start time so a reused number is never signalled."""

    def __init__(self, pid):
        self.known = {}
        self.update(pid)

    def update(self, *roots):
        """Add what the known, still running ones have started since; returns the running ones."""
        # `lstart` is the one start time both macOS and Linux print in full.
        done = subprocess.run(['ps', '-axo', 'pid=,ppid=,lstart='], capture_output=True, text=True, check=True,
                              env={**os.environ, 'LC_ALL': 'C'})
        rows = [line.split(None, 2) for line in done.stdout.splitlines()]
        born, children = {}, {}
        for pid, parent, started in (row for row in rows if len(row) == 3):
            born[int(pid)] = started
            children.setdefault(int(parent), []).append(int(pid))
        found = [pid for pid in dict.fromkeys((*roots, *self.known)) if pid in born and self.known.get(pid, born[pid]) == born[pid]]
        for pid in found:
            found.extend(child for child in children.get(pid, ()) if child not in found)
        self.known.update((pid, born[pid]) for pid in found)
        return found

    def stop(self, child, grace=GRACE_SECONDS):
        self._signal(signal.SIGTERM)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            child.poll()        # an ended child stays listed until it is reaped
            if not self.update():
                return
            time.sleep(0.2)
        self._signal(signal.SIGKILL)
        child.wait()

    def _signal(self, number):
        for pid in self.update():
            try:
                os.kill(pid, number)
            except (ProcessLookupError, PermissionError):
                pass


def tree(pid):
    return Family(pid).update()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--started', type=Path)
    parser.add_argument('seconds', type=float)
    argv = sys.argv[1:] if argv is None else argv
    cut = argv.index('--')
    args, command = parser.parse_args(argv[:cut]), argv[cut + 1:]

    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    if args.started:
        args.started.touch()
    deadline = time.monotonic() + args.seconds
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    family = Family(child.pid)
    try:
        looked = time.monotonic()
        while (code := child.poll()) is None:
            if time.monotonic() >= deadline:
                return TIMED_OUT
            if time.monotonic() - looked >= WATCH_SECONDS:
                family.update()
                looked = time.monotonic()
            if args.started:
                time.sleep(0.1)
            elif select.select([0], [], [], 0.1)[0] and not os.read(0, 1024):
                return CALLER_GONE
        return code if code >= 0 else 128 - code
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)       # a second one must not cut the clean-up short
        family.stop(child)


if __name__ == '__main__':
    sys.exit(main())
