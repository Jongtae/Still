"""#2141: the suite's guard keeps a unit test away from the real home folder and installed engine CLIs."""
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from personal_agent.subscription_engines import find_cli

pytestmark = pytest.mark.skipif(os.environ.get('AGENTOS_CLI_QUALIFICATION') == '1',
                                reason='the opt-in real-CLI run uses the real home and CLIs')


def fake_cli(folder, name):
    path = Path(folder) / name
    path.write_text('#!/bin/sh\necho fake-cli\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_home_is_an_empty_run_folder_even_when_a_test_clears_the_environment():
    home = Path.home()
    assert home.name.startswith('still-test-home-') and Path(tempfile.gettempdir()).resolve() in home.resolve().parents
    with patch.dict(os.environ, {}, clear=True):
        assert Path.home() == home                      # the password-database fallback points there too
        assert Path('~/.local/share/agentos').expanduser() == home / '.local/share/agentos'


def test_an_installed_engine_is_hidden_from_lookup_and_refused_at_start(installed_engines, monkeypatch):
    with tempfile.TemporaryDirectory() as folder:
        codex = fake_cli(folder, 'codex')
        monkeypatch.setenv('PATH', folder + os.pathsep + os.environ['PATH'])
        assert find_cli('codex') == str(codex)          # a test's own fake CLI is still found and runs
        assert subprocess.run(['codex'], capture_output=True, text=True).stdout == 'fake-cli\n'
        installed_engines.add(os.path.realpath(codex))
        try:
            assert find_cli('codex') is None
            with pytest.raises(PermissionError, match='installed codex'):
                subprocess.run(['codex', '--version'])
            with pytest.raises(PermissionError):
                subprocess.run([str(codex), 'login', 'status'])
        finally:
            installed_engines.discard(os.path.realpath(codex))
        assert find_cli('codex') == str(codex)


def test_a_path_built_from_home_at_import_is_already_the_run_folder():
    """``LIVE_DATA`` is computed when ``agentos_eval.paths`` is imported, which can be during collection."""
    import sys
    evals = str(Path(__file__).resolve().parents[1] / 'evals')
    if evals not in sys.path:
        sys.path.insert(0, evals)
    from agentos_eval.paths import LIVE_DATA
    assert LIVE_DATA == Path.home() / '.local' / 'share' / 'agentos'
