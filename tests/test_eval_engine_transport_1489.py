"""#1489: a sweep sets the sandbox worker's engine transport through the product's own setter."""
import argparse
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
from agentos_eval import cli, sandbox  # noqa: E402
from personal_agent.bounded_execution import engine_transport  # noqa: E402
from personal_agent.quickstart_store import QuickStore  # noqa: E402


def test_the_stored_choice_is_the_one_the_product_reads(tmp_path):
    store = QuickStore(tmp_path)
    assert engine_transport(store, 'codex') == 'cli'
    sandbox.set_sandbox_engine_transport(tmp_path, sys.executable, 'claude-code', 'acp', src=ROOT / 'src')
    store = QuickStore(tmp_path)
    assert engine_transport(store, 'claude-code') == 'acp'
    assert engine_transport(store, 'codex') == 'cli', 'only the named worker moves'
    sandbox.set_sandbox_engine_transport(tmp_path, sys.executable, 'claude-code', 'cli', src=ROOT / 'src')
    assert engine_transport(QuickStore(tmp_path), 'claude-code') == 'cli'


def test_an_unknown_transport_is_refused_by_the_product_setter(tmp_path):
    QuickStore(tmp_path)
    with pytest.raises(sandbox.SandboxError):
        sandbox.set_sandbox_engine_transport(tmp_path, sys.executable, 'codex', 'smoke-signal', src=ROOT / 'src')


def test_a_sandbox_starts_from_the_warm_adapters(tmp_path, monkeypatch):
    cache = tmp_path / 'cache' / 'tools'
    (cache / 'node').mkdir(parents=True)
    (cache / 'node' / 'marker').write_text('x')
    monkeypatch.setattr(sandbox, 'acp_tools_cache', lambda: cache)
    data = tmp_path / 'data'
    data.mkdir()
    assert sandbox.clone_acp_tools(data)
    assert (data / 'tools' / 'node' / 'marker').read_text() == 'x'
    monkeypatch.setattr(sandbox, 'acp_tools_cache', lambda: tmp_path / 'none')
    assert not sandbox.clone_acp_tools(data)


def test_a_pool_hands_the_transport_to_the_sandbox_of_its_worker(tmp_path):
    seen = []

    class Box:
        def __init__(self, root, **kwargs):
            seen.append(kwargs)
            self.cached = None

        def start(self, config=None):
            pass

        def stop(self):
            pass

    pool = sandbox.SandboxPool(size=1, root=tmp_path, sandbox_factory=Box, engine_transport='acp')
    with pool.sandbox(worker='codex'):
        pass
    assert seen[0]['engine_transport'] == 'acp' and seen[0]['engine_worker'] == 'codex'


def test_the_sweep_passes_the_transport_and_refuses_what_it_cannot_hold(tmp_path):
    seen = {}

    class Stop(Exception):
        pass

    def task_factory(**kwargs):
        seen['task'] = kwargs
        return SimpleNamespace(metadata={})

    def inspect_eval(task, **kwargs):
        seen['run'] = kwargs['metadata']
        raise Stop

    args = argparse.Namespace(worker='codex', worker_model='', worker_effort='', engine_transport='acp',
                              cap_usd=None, world='', judge='none', seed='', scenarios='', split=None, instances=1,
                              epochs=1, turn_timeout=1, no_local=True, keep_sandboxes=False, limit=None,
                              display='plain')
    with pytest.raises(Stop):
        cli.cmd_sweep(args, folder=tmp_path, inspect_eval=inspect_eval, task_factory=task_factory,
                      warm=lambda python, worker: seen.setdefault('warm', worker) and 0)
    assert seen['warm'] == 'codex'
    assert seen['task']['engine_transport'] == seen['run']['engine_transport'] == 'acp'
    with pytest.raises(SystemExit):
        cli.cmd_sweep(argparse.Namespace(**{**vars(args), 'worker': 'both'}), folder=tmp_path)
