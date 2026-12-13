"""Model-free fake WebKit and JavaScript transport tests. No native view or network."""
from hashlib import sha256
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from personal_agent import browser_worker as webkit
from personal_agent.browser_network import NetworkCaps
from personal_agent.browser_network_webkit import NETWORK_SCRIPT, NETWORK_STATE_SCRIPT


@pytest.fixture
def worker():
    worker = webkit.Worker.__new__(webkit.Worker)
    worker.messages = []
    worker.emit = worker.messages.append
    worker.view = mock.Mock()
    worker.popups, worker.pending, worker.network_frames = [], {}, {}
    worker.deciding, worker.main_navigations = 0, 0
    worker.network_caps = worker.network_redirects_held = True
    worker.network_cap_requests = NetworkCaps(worker)
    worker.AppHelper = SimpleNamespace(callLater=mock.Mock())
    worker.controller, worker.world, worker.page_world = mock.Mock(), object(), object()
    worker.guard_off = worker.owner_visible = False
    return worker


def test_network_script_runs_at_document_start_in_all_frames(worker):
    initializer = mock.Mock(side_effect=lambda *args: args)
    script = SimpleNamespace(initWithSource_injectionTime_forMainFrameOnly_inContentWorld_=initializer)
    worker.WebKit = SimpleNamespace(WKUserScriptInjectionTimeAtDocumentStart=0,
                                    WKUserScript=SimpleNamespace(alloc=lambda: script))
    worker._install_guard_scripts()
    worker.controller.addUserScript_.assert_any_call((NETWORK_SCRIPT, 0, False, worker.page_world))


def test_popup_inherits_controller_and_state(worker, monkeypatch):
    child, config, window = mock.Mock(), mock.Mock(), mock.Mock()
    worker.WebKit = SimpleNamespace(WKWebView=mock.Mock())
    worker.WebKit.WKWebView.alloc.return_value.initWithFrame_configuration_.return_value = child
    worker.Foundation = SimpleNamespace(NSMakeRect=mock.Mock())
    worker.AppKit = SimpleNamespace(**{name: 1 for name in (
        'NSWindowStyleMaskTitled', 'NSWindowStyleMaskClosable', 'NSWindowStyleMaskMiniaturizable',
        'NSWindowStyleMaskResizable', 'NSBackingStoreBuffered')}, NSWindow=mock.Mock())
    worker.AppKit.NSWindow.alloc.return_value.initWithContentRect_styleMask_backing_defer_.return_value = window
    worker.park_window = mock.Mock()
    monkeypatch.setattr(webkit, '_popup_delegate_class', mock.Mock())
    assert worker.open_popup(config) is child
    config.setUserContentController_.assert_called_once_with(worker.controller)
    worker.WebKit.WKWebView.alloc.return_value.initWithFrame_configuration_.assert_called_once_with(mock.ANY, config)
    child.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_.assert_called_once_with(
        NETWORK_SCRIPT + '\n' + NETWORK_STATE_SCRIPT, {'held': True}, None, worker.page_world, mock.ANY)

    frame = SimpleNamespace(isMainFrame=lambda: False, request=lambda: 'https://other.test/')
    worker.receive_network_script(SimpleNamespace(webView=lambda: child, body=lambda: {'frame': True},
                                                  frameInfo=lambda: frame), mock.Mock())
    worker.op_snapshot = mock.Mock()
    worker.handle({'op': 'snapshot', 'id': 1, 'check_network_caps': True, 'network_redirects_held': False})
    worker.op_snapshot.assert_called_once()
    worker.view.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_.assert_called_once_with(
        NETWORK_SCRIPT + '\n' + NETWORK_STATE_SCRIPT, {'held': False}, None, worker.page_world, mock.ANY)
    child.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_.assert_any_call(
        NETWORK_STATE_SCRIPT, {'held': False}, frame, worker.page_world, mock.ANY)


def test_webkit_holds_original_script_request_until_one_release(worker):
    body = {'url': 'https://destination.test/pay?secret=true', 'method': 'POST', 'digest': 'a' * 64}
    msg = SimpleNamespace(webView=lambda: worker.view, body=lambda: body)
    reply, other = mock.Mock(), mock.Mock()
    worker.receive_network_script(msg, reply)
    check = worker.messages[-1]
    worker.handle_network_cap({'op': 'network_cap_decision', 'check': check['check'], 'hold': True, 'refusal': 'Cap'})
    nonce = worker.messages[-1]['nonce']
    reply.assert_not_called()

    worker.receive_network_script(msg, other)
    worker.handle_network_cap({'op': 'network_cap_decision', 'check': worker.messages[-1]['check'],
                               'hold': True, 'refusal': 'Cap'})
    other.assert_called_once_with(None, mock.ANY)
    worker.handle_network_cap({'op': 'network_cap_release', 'id': 1, 'nonce': nonce, 'approved': True})
    reply.assert_called_once_with('manual', None)
    assert worker.messages[-1]['released'] is True
    worker.handle_network_cap({'op': 'network_cap_release', 'id': 2, 'nonce': nonce, 'approved': True})
    assert worker.messages[-1]['released'] is False
    reply.assert_called_once()


def test_script_allow_cannot_downgrade_a_new_redirect_hold(worker):
    worker.network_redirects_held = False
    reply = mock.Mock()
    worker.receive_network_script(SimpleNamespace(
        webView=lambda: worker.view,
        body=lambda: {'url': 'https://destination.test/write', 'method': 'POST'}), reply)
    check = worker.messages[-1]['check']
    worker.op_snapshot = mock.Mock()
    worker.handle({'op': 'snapshot', 'id': 1, 'check_network_caps': True, 'network_redirects_held': True})
    worker.handle_network_cap({'op': 'network_cap_decision', 'check': check, 'allowed': True, 'manual': False})
    reply.assert_called_once_with('manual', None)


@pytest.mark.parametrize('factory', [webkit._delegate_class, webkit._popup_delegate_class])
def test_webkit_native_navigation_uses_the_observed_redirect_destination(worker, monkeypatch, factory):
    class NSObject:
        def __init_subclass__(cls, protocols=()):
            super().__init_subclass__()

    for name, module in {
        'Foundation': SimpleNamespace(NSObject=NSObject),
        'objc': SimpleNamespace(ivar=lambda: None, protocolNamed=lambda name: object()),
        'WebKit': SimpleNamespace(WKNavigationActionPolicyAllow=1, WKNavigationActionPolicyCancel=0,
                                  WKNavigationTypeFormSubmitted=1, WKNavigationTypeFormResubmitted=2),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(webkit, '_DELEGATE', [])
    monkeypatch.setattr(webkit, '_POPUP_DELEGATE', [])
    delegate = factory()()
    delegate.worker = worker
    worker.reading = False
    if factory is webkit._popup_delegate_class:
        worker.guard_off = worker.owner_visible = True
    worker.decide = mock.Mock()
    reply = mock.Mock()
    url = SimpleNamespace(absoluteString=lambda: 'https://second.test/pay')
    request = SimpleNamespace(HTTPBody=lambda: b'original', HTTPMethod=lambda: 'POST', URL=lambda: url)
    frame = SimpleNamespace(isMainFrame=lambda: True)
    action = SimpleNamespace(request=lambda: request, targetFrame=lambda: frame, sourceFrame=lambda: frame,
                             navigationType=lambda: 0)
    delegate.webView_decidePolicyForNavigationAction_decisionHandler_(worker.view, action, reply)
    event = worker.messages[-1]
    assert event['origin'] == 'https://second.test'
    assert event['exact']['path'] == '/pay'
    reply.assert_not_called()
    worker.handle_network_cap({'op': 'network_cap_decision', 'check': event['check'], 'refusal': 'Cap'})
    worker.decide.assert_not_called()
    reply.assert_called_once_with(0)


SCRIPT_HARNESS = r"""
const {webcrypto} = require('node:crypto');
Object.defineProperty(globalThis, 'crypto', {value: webcrypto});
globalThis.document = {baseURI: 'https://opener.test/'};
globalThis.Document = class {};
globalThis.ProgressEvent = Event;
globalThis.Navigator = class { sendBeacon() { throw Error('used native beacon'); } };
globalThis.XMLHttpRequest = class extends EventTarget {
    open() {
        this.readyState = 1;
        this.responseType = '';
        this.dispatchEvent(new Event('readystatechange'));
    }
    send() { throw Error('used native XHR'); }
};
const requests = [], sends = [], pending = [];
const nativeGetter = name => Object.getOwnPropertyDescriptor(Request.prototype, name).get;
const nativeURL = nativeGetter('url'), nativeMethod = nativeGetter('method'), nativeRedirect = nativeGetter('redirect');
const nativeText = Request.prototype.text;
globalThis.fetch = async (request, options) => {
    sends.push({url: nativeURL.call(request), redirect: options?.redirect ?? nativeRedirect.call(request),
                method: nativeMethod.call(request), body: await nativeText.call(request), keepalive: request.keepalive});
    return {type: options?.redirect === 'manual' ? 'opaqueredirect' : 'basic', status: STATUS};
};
globalThis.webkit = {messageHandlers: {stillNetworkCap: {
    postMessage(record) {
        if (record.frame) return Promise.resolve('manual');
        requests.push(record);
        return new Promise((resolve, reject) => pending.push({resolve, reject}));
    }
}}};
"""


@pytest.mark.parametrize('status, release_beacon', [(307, False), (308, True)])
def test_webkit_fetch_xhr_and_beacon_guard_and_never_follow_manual_redirects(status, release_beacon):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is required for the page-script fixture')
    harness = SCRIPT_HARNESS + NETWORK_SCRIPT + r"""
(async () => {
    const wait = async predicate => {
        while (!predicate()) await new Promise(resolve => setTimeout(resolve, 1));
    };
    const f = fetch('https://opener.test/fetch', {method: 'POST', body: 'same'});
    await wait(() => pending.length === 1);
    const x = new XMLHttpRequest();
    x.open('PATCH', '/xhr');
    const xError = new Promise(resolve => x.addEventListener('error', resolve, {once: true}));
    x.send('same');
    await wait(() => pending.length === 2);
    const beacon = new Navigator().sendBeacon('/beacon', 'different');
    await wait(() => pending.length === 3);
    const before = sends.length;
    if (RELEASE_BEACON) pending[2].resolve('manual');
    else pending[2].reject(new Error('cap'));
    pending[1].resolve('manual');
    pending[0].resolve('manual');
    await xError;
    await f;
    if (RELEASE_BEACON) await wait(() => sends.length === 3);
    console.log(JSON.stringify({before, requests, sends, beacon}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    script = harness.replace('STATUS', str(status)).replace('RELEASE_BEACON', json.dumps(release_beacon))
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data['before'] == 0 and data['beacon'] is True
    assert [record['method'] for record in data['requests']] == ['POST', 'PATCH', 'POST']
    assert data['requests'][0]['digest'] == data['requests'][1]['digest'] != data['requests'][2]['digest']
    expected = {('https://opener.test/fetch', 'manual', 'same'), ('https://opener.test/xhr', 'manual', 'same')}
    if release_beacon:
        expected.add(('https://opener.test/beacon', 'manual', 'different'))
    assert {(row['url'], row['redirect'], row['body']) for row in data['sends']} == expected


def test_webkit_original_request_fields_and_bytes_survive_until_exact_release():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is required for the page-script fixture')
    script = SCRIPT_HARNESS.replace('STATUS', '307') + NETWORK_SCRIPT + r"""
(async () => {
    const form = new FormData();
    form.append('amount', '10');
    const request = new Request('https://opener.test/original?q=10', {
        method: 'POST', body: form, keepalive: true
    });
    const original = await request.clone().text();
    form.set('amount', '20');
    const result = fetch(request);
    Object.defineProperty(Request.prototype, 'url', {get: () => 'https://opener.test/other'});
    Object.defineProperty(Request.prototype, 'method', {get: () => 'GET'});
    Object.defineProperty(Request.prototype, 'redirect', {get: () => 'error'});
    while (!pending.length) await new Promise(resolve => setTimeout(resolve, 1));
    const before = sends.length;
    pending[0].resolve('manual');
    await result;
    console.log(JSON.stringify({before, requests, sends, original}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data['before'] == 0
    assert data['requests'] == [{'method': 'POST', 'url': 'https://opener.test/original?q=10',
                                 'digest': sha256(data['original'].encode()).hexdigest()}]
    assert data['sends'] == [{'method': 'POST', 'url': 'https://opener.test/original?q=10',
                              'redirect': 'manual', 'body': data['original'], 'keepalive': True}]
    assert '\r\n10\r\n' in data['original']


def test_webkit_xhr_checks_the_method_used_by_native_open_even_during_readystatechange():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is required for the page-script fixture')
    script = SCRIPT_HARNESS + NETWORK_SCRIPT + r"""
(async () => {
    const x = new XMLHttpRequest();
    x.open('GET', '/read');
    let conversions = 0;
    x.addEventListener('readystatechange', () => x.send(new Blob(['original'])), {once: true});
    x.open({toString: () => ++conversions === 1 ? 'POST' : 'GET'}, '/write');
    while (!pending.length) await new Promise(resolve => setTimeout(resolve, 1));
    const refused = new Promise(resolve => x.addEventListener('error', resolve, {once: true}));
    pending[0].reject(new Error('cap'));
    await refused;
    console.log(JSON.stringify({conversions, requests, sends}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data['conversions'] == 1
    assert data['requests'] == [{'method': 'POST', 'url': 'https://opener.test/write',
                                 'digest': sha256(b'original').hexdigest()}]
    assert data['sends'] == []


def test_webkit_beacon_waits_for_the_bridge_without_page_promise_then():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is required for the page-script fixture')
    script = SCRIPT_HARNESS.replace('STATUS', '307') + NETWORK_SCRIPT + r"""
(async () => {
    const then = Promise.prototype.then;
    Promise.prototype.then = () => { throw new Error('page replaced then'); };
    let queued;
    try {
        queued = new Navigator().sendBeacon('/beacon', 'body');
    } finally {
        Promise.prototype.then = then;
    }
    while (!pending.length) await new Promise(resolve => setTimeout(resolve, 1));
    const before = sends.length;
    pending[0].resolve('manual');
    while (!sends.length) await new Promise(resolve => setTimeout(resolve, 1));
    console.log(JSON.stringify({queued, before, sends}));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data['queued'] is True and data['before'] == 0
    assert data['sends'] == [{'method': 'POST', 'url': 'https://opener.test/beacon',
                              'redirect': 'manual', 'body': 'body', 'keepalive': True}]
