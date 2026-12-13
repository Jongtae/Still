"""The eval CLI reports stale dependency pins without interrupting commands."""

from importlib.metadata import PackageNotFoundError

import pytest

from agentos_eval import cli, env_check


@pytest.fixture
def requirements(tmp_path, monkeypatch):
    path = tmp_path / 'requirements.txt'
    monkeypatch.setattr(cli, 'REQUIREMENTS_PATH', path)
    return path


@pytest.mark.parametrize('use_fallback', [False, True])
def test_matching_pins_are_quiet(requirements, monkeypatch, capsys, use_fallback):
    requirements.write_text('Example_Pkg==1.2\n', encoding='utf-8')
    if use_fallback:
        monkeypatch.setattr(env_check, 'Requirement', None)
    monkeypatch.setattr(env_check, 'version', {'example-pkg': '1.2'}.__getitem__)

    assert cli.main(['scenarios', '--no-local']) == 0
    assert capsys.readouterr().err == ''


def test_reports_wrong_and_missing_versions_in_one_notice_and_runs_command(
    requirements, monkeypatch, capsys,
):
    requirements.write_text('Old_Pkg==2.0\nMissing.Pkg==3.0\n', encoding='utf-8')

    def version_lookup(name):
        if name == 'missing-pkg':
            raise PackageNotFoundError(name)
        return {'old-pkg': '1.0'}[name]

    monkeypatch.setattr(env_check, 'version', version_lookup)

    assert cli.main(['scenarios', '--no-local']) == 0
    captured = capsys.readouterr()
    assert captured.out.strip()
    notice, = captured.err.splitlines()
    assert 'old-pkg 1.0->2.0' in notice
    assert 'missing-pkg not installed' in notice
    assert 'sh scripts/dev/eval_env.sh' in notice


@pytest.mark.parametrize('use_fallback', [False, True])
def test_ignores_comments_blank_lines_and_non_exact_requirements(
    requirements, monkeypatch, use_fallback,
):
    requirements.write_text(
        '  # ignored==1.0\n\nExample-_.Pkg==1.2  # an inline comment\n'
        'range>=1.0\nwildcard==1.*\n',
        encoding='utf-8',
    )
    if use_fallback:
        monkeypatch.setattr(env_check, 'Requirement', None)

    assert env_check.pin_mismatches(requirements, {'example-pkg': '1.0'}.__getitem__) == [
        ('example-pkg', '1.0', '1.2'),
    ]


def test_missing_requirements_are_quiet(requirements, monkeypatch, capsys):
    monkeypatch.setattr(env_check, 'version', {}.__getitem__)

    assert cli.main(['scenarios', '--no-local']) == 0
    assert capsys.readouterr().err == ''
