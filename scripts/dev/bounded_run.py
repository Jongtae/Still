"""Run one command until it ends, its time is up or its caller is gone (#2092); development process only.

    python bounded_run.py <seconds> -- <command> [args...]

The caller holds this process's stdin open. When that pipe closes, for any reason including SIGKILL of the
caller, the command and every process it started are stopped, also those in a session of their own: a sandbox
server left behind would go on calling a model. A file lock handed over with ``pass_fds`` therefore stays held
until nothing of the command runs any more. Exit codes: the command's own, 124 for time, 125 for a lost caller.
"""
import os
import select
import signal
import subprocess
import sys
import time

TIMED_OUT, CALLER_GONE = 124, 125
GRACE_SECONDS = 15


def tree(pid):
    """``pid`` and its descendants, found by parent id."""
    rows = subprocess.run(['ps', '-axo', 'pid=,ppid='], capture_output=True, text=True, check=True).stdout.split()
    children = {}
    for child, parent in zip(rows[::2], rows[1::2]):
        children.setdefault(int(parent), []).append(int(child))
    found = [pid]
    for item in found:
        found.extend(children.get(item, ()))
    return found


def _signal(pids, number):
    alive = []
    for pid in pids:
        try:
            os.kill(pid, number)
            alive.append(pid)
        except (ProcessLookupError, PermissionError):
            pass
    return alive


def stop(child, grace=GRACE_SECONDS):
    if child.poll() is not None:
        return
    pids = set(tree(child.pid))
    _signal(pids, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        child.poll()
        if not _signal(pids, 0):
            break
        time.sleep(0.1)
    # What a stopping process started meanwhile hangs under one that is still alive.
    _signal({found for pid in _signal(pids, 0) for found in tree(pid)}, signal.SIGKILL)
    child.wait()


def main(argv):
    seconds, separator, command = float(argv[0]), argv[1], argv[2:]
    if separator != '--' or not command:
        raise SystemExit(__doc__)

    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    deadline = time.monotonic() + seconds
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    try:
        while (code := child.poll()) is None:
            if time.monotonic() >= deadline:
                return TIMED_OUT
            if select.select([0], [], [], 0.2)[0] and not os.read(0, 1024):
                return CALLER_GONE
        return code if code >= 0 else 128 - code
    finally:
        stop(child)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
