"""#1506: a sweep turns the sandbox's "use connected AIs together" setting on through the product's own row."""
import argparse
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
from agentos_eval import cli, sandbox  # noqa: E402
from personal_agent.main_ai import TOGETHER  # noqa: E402
from personal_agent.quickstart_store import QuickStore  # noqa: E402


def test_the_stored_row_is_the_one_the_product_reads(tmp_path):
    store = QuickStore(tmp_path)
    assert store.config(TOGETHER, {}) == {}
    sandbox.set_sandbox_combined_ai(tmp_path, sys.executable, ['claude-code'], src=ROOT / 'src')
    row = QuickStore(tmp_path).config(TOGETHER, {})
    assert row == {'enabled': True, 'routes': ['claude-code']}


def test_an_unknown_ai_is_refused_in_the_sandbox(tmp_path):
    QuickStore(tmp_path)
    with pytest.raises(sandbox.SandboxError):
        sandbox.set_sandbox_combined_ai(tmp_path, sys.executable, ['smoke-signal'], src=ROOT / 'src')
    assert QuickStore(tmp_path).config(TOGETHER, {}) == {}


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
