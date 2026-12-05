"""#1506: a sweep turns "use connected AIs together" on through the owner's own routes, after the owner's check.

The first version wrote the stored row directly; the product then listed Claude Code as ``not_connected`` (no 확인하고 사용
check was recorded in the sandbox), ``Catalogue.combined()`` dropped it and no re-plan left the Main AI's vendor.
"""
import argparse
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
from agentos_eval import cli, client as eval_client, runner, sandbox  # noqa: E402


def test_the_owner_check_comes_before_the_setting_and_the_main_ai_is_restored():
    calls = []
    http = eval_client.AgentOSClient('http://127.0.0.1:1')
    http.post = lambda path, body=None: calls.append((path, body)) or {}
    http.combine('codex', ['claude-code'])
    assert calls == [('/api/main-ai/activate', {'route': 'claude-code'}),
                     ('/api/main-ai/activate', {'route': 'codex'}),
                     ('/api/main-ai/together', {'enabled': True, 'routes': ['claude-code']})]


@pytest.mark.parametrize('ais', [(), ('claude-code',)])
def test_the_runner_combines_after_the_judgment_is_ready_and_only_when_the_arm_asks(ais, monkeypatch):
    order = []

    class Client:
        def __init__(self, url):
            pass

        def combine(self, worker, routes):
            order.append(('combine', worker, tuple(routes)))

        def __getattr__(self, name):
            return lambda *args, **kwargs: {}

    box = SimpleNamespace(url='', data=None, slot=None, combined_ai=ais, wait_healthy=lambda client: True)

    class Pool:
        worker_pin = None

        @__import__('contextlib').contextmanager
        def sandbox(self, worker):
            yield box

    monkeypatch.setattr(runner, 'prepare_judgment', lambda *a, **k: order.append(('judgment',)) or {})
    monkeypatch.setattr(runner, 'sandbox_zone', lambda *a: None)
    monkeypatch.setattr(runner, 'run_turns', lambda *a, **k: order.append(('turns',)) or [])
    monkeypatch.setattr(runner, 'work_measurements', lambda *a: {})
    monkeypatch.setattr(runner, 'state_diff', lambda *a: {})
    runner.run_scenario({'id': 's', 'turns': []}, 'codex', Pool(), client_factory=Client)
    expected = [('judgment',), ('combine', 'codex', ais), ('turns',)] if ais else [('judgment',), ('turns',)]
    assert order == expected


def test_a_pool_hands_the_combined_ais_to_each_sandbox(tmp_path):
    seen = []

    class Box:
        def __init__(self, root, **kwargs):
            seen.append(kwargs)
            self.cached = None

        def start(self, config=None):
            pass

        def stop(self):
            pass

    with sandbox.SandboxPool(size=1, root=tmp_path, sandbox_factory=Box, combined_ai=('claude-code',)).sandbox(worker='codex'):
        pass
    with sandbox.SandboxPool(size=1, root=tmp_path, sandbox_factory=Box).sandbox(worker='codex'):
        pass
    assert seen[0]['combined_ai'] == ('claude-code',)
    assert 'combined_ai' not in seen[1], 'off by default'


def test_the_sweep_records_the_setting_and_refuses_what_it_cannot_hold(tmp_path):
    seen = {}

    class Stop(Exception):
        pass

    def task_factory(**kwargs):
        seen['task'] = kwargs
        return SimpleNamespace(metadata={})

    def inspect_eval(task, **kwargs):
        seen['run'] = kwargs['metadata']
        raise Stop

    args = argparse.Namespace(worker='codex', worker_model='', worker_effort='', engine_transport='',
                              combined_ai='claude-code', cap_usd=None, world='', judge='none', seed='',
                              scenarios='', split=None, instances=1, epochs=1, turn_timeout=1, no_local=True,
                              keep_sandboxes=False, limit=None, display='plain')
    with pytest.raises(Stop):
        cli.cmd_sweep(args, folder=tmp_path, inspect_eval=inspect_eval, task_factory=task_factory)
    assert seen['task']['combined_ai'] == seen['run']['combined_ai'] == 'claude-code'
    with pytest.raises(SystemExit):
        cli.cmd_sweep(argparse.Namespace(**{**vars(args), 'combined_ai': 'smoke-signal'}), folder=tmp_path)
    with pytest.raises(SystemExit):
        cli.cmd_sweep(argparse.Namespace(**{**vars(args), 'worker': 'both'}), folder=tmp_path)
