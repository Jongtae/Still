"""Opt-in WKWebView integration against two local HTTP origins."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit

from personal_agent.browser_session import WebKitWorkerDriver


CAP = 'Fixture account cap is holding'
WAIT = 5


class NetworkFixture(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), NetworkHandler)
        self.host_port = f'127.0.0.1:{self.server_port}'
        self.origin = f'http://{self.host_port}'
        self.pages = {}
        self.requests = []
        self.changed = threading.Condition()
        self.go = threading.Event()

    def wait_for(self, method, target):
        with self.changed:
            assert self.changed.wait_for(
                lambda: any(row[:2] == (method, target) for row in self.requests), WAIT
            ), self.requests

    def posts(self):
        with self.changed:
            return [(target, body) for method, target, body in self.requests if method == 'POST']


class NetworkHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data='', *, status=200, location=None):
        message = data.encode()
        self.send_response(status)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(message)))
        origin = self.headers.get('Origin')
        if origin in (self.server.origin, self.server.peer):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Access-Control-Allow-Credentials', 'true')
        if location:
            self.send_header('Location', location)
        self.end_headers()
        self.wfile.write(message)

    def record(self, body=b''):
        with self.server.changed:
            self.server.requests.append((self.command, self.path, body))
            self.server.changed.notify_all()

    def do_GET(self):
        self.record()
        if self.path == '/popup-ready' and not self.server.go.wait(WAIT):
            return self.respond(status=504)
        self.respond(self.server.pages.get(urlsplit(self.path).path, 'ok'))

    def do_POST(self):
        self.record(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
        if self.path == '/redirect':
            return self.respond(status=307, location=self.server.peer + '/redirect-target')
        self.respond()


XHR = """
new Promise(resolve => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/xhr');
    xhr.onload = () => resolve(String(xhr.status));
    xhr.onerror = () => resolve('refused');
    xhr.send('xhr');
})
"""


def fetch_post(url, body='fetch'):
    return f"fetch({json.dumps(url)}, {{method: 'POST', body: {json.dumps(body)}}})"


def page_script(body):
    return '<!doctype html><meta charset="utf-8"><body>Network fixture<script>\n' + body + '\n</script>'


@unittest.skipUnless(os.environ.get('AGENTOS_REAL_BROWSER_TESTS') == '1' and sys.platform == 'darwin',
                     'real macOS WebKit; set AGENTOS_REAL_BROWSER_TESTS=1')
class RealWebKitNetworkTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.capped, self.uncapped = [stack.enter_context(NetworkFixture()) for _ in range(2)]
        self.capped.peer, self.uncapped.peer = self.uncapped.origin, self.capped.origin
        for server in (self.capped, self.uncapped):
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
            thread.start()
            stack.callback(thread.join, WAIT)
            stack.callback(server.shutdown)
            stack.callback(server.go.set)
        cwd = stack.enter_context(tempfile.TemporaryDirectory())
        self.worker = WebKitWorkerDriver(
            'network-test', cwd=cwd, start_seconds=10, grace_seconds=1,
            allowed_origins_for_tests=(self.capped.host_port, self.uncapped.host_port),
        )
        stack.callback(self.worker.close)
        self.held = True
        self.approvable = False
        self.checked = []
        self.worker.set_network_cap_check(self.check)
        self.worker.set_network_cap_approval(lambda _: self.approvable, lambda: self.held, lambda: False)

    def check(self, origin):
        self.checked.append(origin)
        return CAP if self.held and origin == self.capped.origin else None

    def run_page(self, server, script):
        server.pages['/page'] = page_script(script)
        self.worker.goto(server.origin + '/page', WAIT)

    def await_worker(self, observe):
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            value = observe()
            if value is not None:
                return value
            time.sleep(.02)
        self.fail(f'No worker observation. Origins checked: {self.checked!r}')

    def assert_refusal(self):
        self.assertEqual(self.await_worker(self.worker.take_network_refusal), CAP)
        self.assertEqual(self.capped.posts(), [])

    def test_fetch_post_is_retained_without_reaching_capped_origin(self):
        self.approvable = True
        self.run_page(self.capped, fetch_post('/fetch') +
                      ".then(() => fetch('/result?sent'), () => fetch('/result?refused'));")
        hold = self.await_worker(self.worker.network_hold)
        self.assertEqual(hold['origin'], self.capped.origin)
        self.assertEqual((hold['exact']['method'], hold['exact']['path']), ('POST', '/fetch'))
        self.assertEqual(self.capped.posts(), [])
        self.assertFalse(self.worker.release_network_hold(hold['nonce'], approved=False))
        self.capped.wait_for('GET', '/result?refused')
        self.assert_refusal()

    def test_xhr_post_is_held(self):
        self.run_page(self.capped, XHR + ".then(result => fetch('/result?' + result));")
        self.capped.wait_for('GET', '/result?refused')
        self.assert_refusal()

    def test_send_beacon_is_held(self):
        self.run_page(self.capped, "fetch('/queued?' + navigator.sendBeacon('/beacon', 'beacon'));")
        self.capped.wait_for('GET', '/queued?true')
        self.assert_refusal()

    def test_cross_origin_iframe_post_is_held(self):
        self.uncapped.pages['/frame'] = page_script(fetch_post(self.capped.origin + '/frame-write') +
            ".then(() => fetch('/frame-result?sent'), () => fetch('/frame-result?refused'));")
        self.run_page(self.capped, f"const frame = document.createElement('iframe');"
                      f"frame.src = {json.dumps(self.uncapped.origin + '/frame')}; document.body.append(frame);")
        self.uncapped.wait_for('GET', '/frame-result?refused')
        self.assert_refusal()

    def test_live_work_popup_post_is_held_after_state_push(self):
        self.held = False
        self.worker.set_provider_sign_in_policy(lambda: {
            'enabled': True, 'popup_sites': ['127.0.0.1'], 'protected_hosts': ['127.0.0.1'],
        })
        popup = self.capped.origin + '/popup?response_type=code&client_id=fixture'
        self.uncapped.pages['/page'] = (
            f"<button onclick=\"window.open('{popup}', 'network-test')\">Open popup</button>"
        )
        self.capped.pages['/popup'] = page_script("""
            (async () => {
                if (!window.opener) return;
                await fetch('/before-hold', {method: 'POST', body: 'before'});
                if (!(await fetch('/popup-ready')).ok) return;
                const result = await fetch('/after-hold', {method: 'POST', body: 'after'})
                    .then(() => 'sent', () => 'refused');
                await fetch('/popup-result?' + result);
                window.close();
            })();
        """)
        self.worker.goto(self.uncapped.origin + '/page', WAIT)
        index = next(e['index'] for e in self.worker.snapshot()['elements'] if e['name'] == 'Open popup')
        # The real click can wait for the popup to close. Send it on the worker pipe
        # so the regular state command can still deliver the cap update while it is open.
        self.worker._write_command(self.worker._proc, {
            'op': 'click', 'id': 0, 'timeout': WAIT * 2, **self.worker._target(index),
        })
        self.capped.wait_for('GET', '/popup-ready')
        self.assertEqual(self.capped.posts(), [('/before-hold', b'before')])
        self.held = True
        self.worker._request('state', WAIT)
        self.capped.go.set()
        self.capped.wait_for('GET', '/popup-result?refused')
        self.assertEqual(self.await_worker(self.worker.take_network_refusal), CAP)
        self.assertEqual(self.capped.posts(), [('/before-hold', b'before')])

    def test_307_post_redirect_stops_before_capped_origin(self):
        self.run_page(self.uncapped, fetch_post('/redirect') +
                      ".then(response => fetch('/result?' + response.type), () => fetch('/result?failed'));")
        self.uncapped.wait_for('GET', '/result?opaqueredirect')
        self.assertEqual(self.uncapped.posts(), [('/redirect', b'fetch')])
        self.assertEqual(self.capped.posts(), [])

    def test_get_passes_while_cap_holds(self):
        self.run_page(self.capped, "fetch('/read').then(response => fetch('/result?' + response.status));")
        self.capped.wait_for('GET', '/result?200')
        self.assertIn(('GET', '/read', b''), self.capped.requests)
        self.assertEqual(self.checked, [])

    def test_posts_pass_without_a_cap(self):
        self.held = False
        self.run_page(self.capped, fetch_post('/fetch') + ".then(response => fetch('/fetch?' + response.status));" +
                      XHR + ".then(result => fetch('/xhr?' + result));" +
                      "navigator.sendBeacon('/beacon', 'beacon');")
        self.capped.wait_for('GET', '/fetch?200')
        self.capped.wait_for('GET', '/xhr?200')
        self.capped.wait_for('POST', '/beacon')
        self.assertCountEqual(self.capped.posts(),
                              [('/fetch', b'fetch'), ('/xhr', b'xhr'), ('/beacon', b'beacon')])
        self.assertEqual(self.checked, [self.capped.origin] * 3)
