"""Suite-wide guards."""
import functools
import os
import pwd
import shutil
import subprocess
import tempfile
import threading
import unittest

import pytest

#: #142: the service's own background seams, each starting one daemon thread per call, by thread name.
SERVICE_SPAWNS = {
    'owner_model_spawn': 'agentos-owner-model',
    'steer_spawn': 'agentos-steer-judgment',
    'turn_reaction_spawn': 'agentos-telegram-turn-reaction',
    'early_judgment_spawn': 'agentos-early-judgment',
}
SERVICE_THREAD_JOIN_SECONDS = 30


#: #2141: the engine CLIs a test must not find or start on a development machine.  CI has none of them,
#: so a test that found the developer's own install ran a different path there than in CI.
ENGINE_COMMANDS = ('codex', 'claude', 'grok')
#: The opt-in for tests that run a real installed CLI under the developer's own login (``skipUnless`` it).
REAL_CLI_OPT_IN = 'AGENTOS_CLI_QUALIFICATION'
#: The real engine CLIs found when the run started; the guard below hides and refuses these paths.
INSTALLED_ENGINES = set()
#: The macOS keychain tool, which finds the login keychain through HOME, and the opt-in of the tests that use the
#: real keychain (``test_browser_webkit`` ``KeychainIntegrationTests`` and the encrypted session jar).
KEYCHAIN_TOOL, REAL_KEYCHAIN_OPT_IN = '/usr/bin/security', 'AGENTOS_REAL_BROWSER_TESTS'
#: The run's home folder and the real home, handed from the controller to xdist workers.
SHARED_HOME, REAL_HOME = 'STILL_TEST_HOME', 'STILL_TEST_REAL_HOME'


def _installed_engines(home):
    """Every path the product's lookup would find a real engine CLI at, before the suite moves HOME."""
    from personal_agent.subscription_engines import INSTALL_DIRS
    dirs = os.environ.get('PATH', '').split(os.pathsep)
    dirs += [os.path.join(home, entry[2:]) if entry.startswith('~/') else entry for entry in INSTALL_DIRS]
    found = set()
    for command in ENGINE_COMMANDS:
        for folder in dirs:
            path = shutil.which(command, path=folder) if folder else None
            if path:
                found.update({os.path.abspath(path), os.path.realpath(path)})
    return frozenset(found)


_RESTORE = []


def pytest_configure(config):
    """#2141: a unit test runs as on CI, away from this machine's real Still data and engine CLIs.

    It starts in ``pytest_configure``, before collection, because some modules build a path from
    ``Path.home()`` when imported (``evals/agentos_eval/paths.py`` ``LIVE_DATA``).  HOME points at an
    empty folder for the whole run, and so does the password-database fallback that
    ``Path.home()`` uses when a test clears the environment (``test_first_run_login_service`` did, and
    every run then made a login folder under the real ``~/.local/share/agentos/engine-runs``).  An
    installed ``codex``, ``claude`` or ``grok`` is hidden from the product's lookup and refused if a test
    starts it anyway, so a test never asks a real CLI for its version, login or models.  A fake CLI a
    test puts on its own PATH is still found.  With ``AGENTOS_CLI_QUALIFICATION=1`` the opt-in real-CLI
    tests run against the real home and CLIs, as before; nothing here limits the product, evals or
    development tools.
    """
    if os.environ.get(REAL_CLI_OPT_IN) == '1':
        return
    # One folder for the whole run: xdist workers inherit it from the controller, so a test id that
    # names a path under it (``test_research_tick_2092``) is collected the same in every worker.
    owner = SHARED_HOME not in os.environ
    real_home = os.environ.get(REAL_HOME) or os.path.expanduser('~')
    INSTALLED_ENGINES.update(_installed_engines(real_home))
    installed = INSTALLED_ENGINES
    home = tempfile.mkdtemp(prefix='still-test-home-') if owner else os.environ[SHARED_HOME]
    os.environ.setdefault(SHARED_HOME, home)
    os.environ.setdefault(REAL_HOME, real_home)
    saved = {name: os.environ.get(name) for name in ('HOME', 'PYENV_ROOT')}
    if os.path.isdir(os.path.join(real_home, '.pyenv')) and not saved['PYENV_ROOT']:
        os.environ['PYENV_ROOT'] = os.path.join(real_home, '.pyenv')    # a pyenv ``python3`` shim still resolves
    os.environ['HOME'] = home
    if owner:
        # #2271: a commit starts ``git maintenance`` in the background, which adds and removes files under
        # ``.git`` while a test copies or deletes that repository.
        with open(os.path.join(home, '.gitconfig'), 'w', encoding='utf-8') as config_file:
            config_file.write('[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n')
    real_getpwuid = pwd.getpwuid

    def getpwuid(uid):
        entry = real_getpwuid(uid)
        if uid != os.getuid():
            return entry
        return pwd.struct_passwd((*entry[:5], home, entry[6]))

    from personal_agent import subscription_engines
    real_which = subscription_engines.which

    def which(command, *args, **kwargs):
        found = real_which(command, *args, **kwargs)
        return None if found and os.path.realpath(found) in installed else found

    real_execute = subprocess.Popen._execute_child

    def execute_child(popen, args, executable, *rest, **kwargs):
        program = executable or (args if isinstance(args, (str, bytes)) else args[0])
        program = os.fsdecode(program)
        if program == KEYCHAIN_TOOL and os.environ.get(REAL_KEYCHAIN_OPT_IN) == '1' and len(rest) > 4:
            # The opt-in real-Keychain tests: ``security`` finds the login keychain through HOME, so this
            # one process gets the real home; Still's own data folder stays out of reach.
            rest = (*rest[:4], {**(rest[4] if rest[4] is not None else os.environ), 'HOME': real_home}, *rest[5:])
        if os.path.basename(program) in ENGINE_COMMANDS:
            env = rest[4] if len(rest) > 4 else kwargs.get('env')
            path = (env or os.environ).get('PATH') if os.sep not in program else None
            resolved = shutil.which(program, path=path) if os.sep not in program else program
            if resolved and os.path.realpath(resolved) in installed:
                raise PermissionError(f'a test tried to start the installed {os.path.basename(program)}; '
                                      f'real-CLI tests run only with {REAL_CLI_OPT_IN}=1')
        return real_execute(popen, args, executable, *rest, **kwargs)

    pwd.getpwuid = getpwuid
    subscription_engines.which = which
    subprocess.Popen._execute_child = execute_child

    def restore():
        subprocess.Popen._execute_child = real_execute
        subscription_engines.which = real_which
        pwd.getpwuid = real_getpwuid
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        if owner:
            os.environ.pop(SHARED_HOME, None)
            os.environ.pop(REAL_HOME, None)
            shutil.rmtree(home, ignore_errors=True)
    _RESTORE.append(restore)


def pytest_unconfigure(config):
    while _RESTORE:
        _RESTORE.pop()()


@pytest.fixture
def installed_engines():
    """The guard's set of real engine CLI paths, for the test of the guard itself."""
    return INSTALLED_ENGINES


@pytest.fixture(autouse=True)
def _no_automatic_phone_login(monkeypatch):
    """#953: a login prompt never starts a real ngrok tunnel in a test; a test that wants it opts in with a fake."""
    from personal_agent import quickstart_service
    monkeypatch.setattr(quickstart_service.AgentService, 'AUTO_PHONE_LOGIN', False)
    monkeypatch.setattr(quickstart_service.AgentService, 'SESSION_KEEPALIVE', False)


@pytest.fixture(autouse=True)
def _eval_sandbox_root_may_be_temp(monkeypatch):
    """#1199: fixture-transport eval tests build sandboxes under pytest's /tmp; the refusal is for real runs.

    A test of the refusal itself turns it back on with ``monkeypatch.setattr(sandbox, 'REFUSE_BASELINE_READABLE_ROOT', True)``.
    """
    import sys
    from pathlib import Path
    evals = str(Path(__file__).resolve().parents[1] / 'evals')
    if evals not in sys.path:
        sys.path.insert(0, evals)
    from agentos_eval import sandbox
    monkeypatch.setattr(sandbox, 'REFUSE_BASELINE_READABLE_ROOT', False)


@pytest.fixture(autouse=True)
def _subscription_works_keep_the_cli_path_unless_a_test_opts_in(monkeypatch):
    """#1554: the shipped default runs Codex and Claude Code over their ACP adapters, which a Work installs
    with Node.js on first use.  The suite's Works stand in for those CLIs with runners on the CLI path, so
    no test downloads an adapter; a test of the ACP default sets ``DEFAULT_ENGINE_TRANSPORT`` back to the
    value it imported (``test_acp_default_1554``)."""
    from personal_agent import bounded_execution
    monkeypatch.setattr(bounded_execution, 'DEFAULT_ENGINE_TRANSPORT', 'cli')


@pytest.fixture(autouse=True)
def _quiet_backoff_off_unless_a_module_opts_in(request, monkeypatch):
    """#1636: a quiet recurring row skips slots in the shipped default.  The suite's scheduling cases run
    quiet rows slot by slot to test other behaviour, so the back-off widens nothing (ceiling 1) unless a
    test module sets ``QUIET_BACKOFF = True`` (``test_quiet_backoff_1636``)."""
    if getattr(request.module, 'QUIET_BACKOFF', False):
        return
    from personal_agent import preparations
    monkeypatch.setattr(preparations, 'QUIET_BACKOFF_CEILING', 1)


@pytest.fixture(autouse=True)
def _no_cloudflared_download(monkeypatch):
    """#523: no test downloads cloudflared (a test that wants it injects ``fetch``) or waits for DNS."""
    from personal_agent import quick_tunnel

    def refused(url):
        raise OSError('a test tried to download cloudflared')
    monkeypatch.setattr(quick_tunnel, '_fetch', refused)
    monkeypatch.setattr(quick_tunnel, 'SETTLE_SECONDS', 0)


@pytest.fixture(autouse=True, scope='session')
def _fixture_servers_skip_the_reverse_lookup():
    """#156: a fixture HTTP server binds without a reverse DNS lookup of its own address.

    ``http.server.HTTPServer.server_bind`` sets ``server_name`` from
    ``socket.getfqdn(host)``.  On the macOS CI runners that lookup of
    127.0.0.1 took about 0.55 s per server (35 s of the real-WebKit step alone,
    and the suite starts about 280 servers).  No test reads ``server_name``;
    the bound socket and ``server_port`` are unchanged.
    """
    import http.server
    import socketserver
    original = http.server.HTTPServer.server_bind

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    http.server.HTTPServer.server_bind = server_bind
    yield
    http.server.HTTPServer.server_bind = original


@pytest.fixture(autouse=True)
def _service_threads_end_before_the_test_cleans_up(request, monkeypatch):
    """#142: a service's background judgment ends before its test removes the data folder.

    The turn reaction (#969) and the other seams above run off the worker on
    purpose, so a Work can finish while one still reads or writes the store.
    Under a loaded parallel run such a thread was still writing when the
    test's temporary directory was removed ("Directory not empty").  Each
    seam keeps its real thread; the test joins those threads in a cleanup
    registered when the service is built, which runs before the cleanups
    registered earlier (the data folder's).  A test that sets its own seam
    keeps it.
    """
    case = request.instance
    if not isinstance(case, unittest.TestCase):
        return
    from personal_agent.quickstart_service import AgentService
    build = AgentService.__init__

    @functools.wraps(build)
    def tracked(service, *args, **kwargs):
        build(service, *args, **kwargs)
        started = []

        def seam(name):
            def spawn(target):
                thread = threading.Thread(target=target, name=name, daemon=True)
                started.append(thread)
                thread.start()
            return spawn

        for attribute, name in SERVICE_SPAWNS.items():
            setattr(service, attribute, seam(name))
        case.addCleanup(_join_service_threads, case, started)

    monkeypatch.setattr(AgentService, '__init__', tracked)


def _join_service_threads(case, started):
    for thread in started:
        thread.join(SERVICE_THREAD_JOIN_SECONDS)
    case.assertEqual([thread.name for thread in started if thread.is_alive()], [],
                     'a service background thread outlived its test')


@pytest.fixture(autouse=True)
def _no_code_run_leftover_sweep(monkeypatch):
    """#2138: a code run sweeps this user's day-old run folders from /tmp; a test never sweeps the machine's own."""
    from personal_agent import code_run
    monkeypatch.setitem(code_run._swept, 'at', float('inf'))
