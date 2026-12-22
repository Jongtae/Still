"""Run folders under engine-runs are cleaned once stale, whatever made them (#2138)."""
import os
import time

from personal_agent.agent_runtime import WORK_DEADLINE_SECONDS
from personal_agent.bounded_execution import BoundedExecutionAdapter


def test_stale_decision_capability_and_login_folders_go_and_the_judgment_server_stays(tmp_path):
    root = tmp_path / 'engine-runs'
    root.mkdir()
    old = time.time() - WORK_DEADLINE_SECONDS - 61
    stale = [root / name for name in ('decision-ab12cd', 'capability-ef34gh', 'login-ij56kl', 'turn-mn78op')]
    kept = [root / 'judgment-server-qr90st', root / 'decision-fresh1', root / 'notes']
    for path in stale + kept:
        path.mkdir()
        (path / 'auth.json').write_text('synthetic credential copy')
    for path in stale + kept[:1] + kept[2:]:
        os.utime(path, (old, old))
    BoundedExecutionAdapter(runtime_root=root).cleanup_stale_turns()
    assert [path.exists() for path in stale] == [False] * len(stale)
    assert [path.exists() for path in kept] == [True] * len(kept)
