"""Suite-wide guards."""
import functools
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
