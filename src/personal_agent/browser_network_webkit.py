"""WKWebView page-world guard for script transports without native policy callbacks."""

NETWORK_HANDLER = 'stillNetworkCap'
NETWORK_STATE_SCRIPT = 'globalThis.__stillNetworkCapState?.(held);'

NETWORK_SCRIPT = r"""
(() => {
    if (globalThis.__stillNetworkCapState) return;
    const bridge = globalThis.webkit?.messageHandlers?.stillNetworkCap;
    const post = bridge?.postMessage.bind(bridge);
    const fetch = globalThis.fetch.bind(globalThis);
    const Request = globalThis.Request, URL = globalThis.URL;
    const Headers = globalThis.Headers, AbortController = globalThis.AbortController;
    const hash = globalThis.crypto?.subtle?.digest.bind(globalThis.crypto.subtle);
    const xhr = globalThis.XMLHttpRequest.prototype;
    const open = xhr.open, send = xhr.send, abort = xhr.abort, header = xhr.setRequestHeader;
    const beacon = Navigator.prototype.sendBeacon;
    let held = false;
    // Updates are a conservative hint. Only a native verdict can permit a send.
    Object.defineProperty(globalThis, '__stillNetworkCapState', {value: value => { held = value === true; }});
    post?.({frame: true}).then(state => { held = state === 'manual'; }).catch(() => {});

    async function digest(request) {
        if (!request.body)
            return 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';
        if (!hash) return null;
        const reader = request.clone().body.getReader();
        const bytes = new Uint8Array(1024 * 1024);
        let size = 0;
        try {
            while (true) {
                const {value, done} = await reader.read();
                if (done) break;
                if (size + value.byteLength > bytes.byteLength) return null;
                bytes.set(value, size);
                size += value.byteLength;
            }
            return Array.from(new Uint8Array(await hash('SHA-256', bytes.subarray(0, size))),
                              byte => byte.toString(16).padStart(2, '0')).join('');
        } finally {
            reader.cancel().catch(() => {});
        }
    }

    async function allow(request, identifiable = true) {
        const bodyDigest = identifiable ? await digest(request) : null;
        if (request.signal.aborted) throw new DOMException('Browser write aborted', 'AbortError');
        const verdict = await post({url: request.url, method: request.method, digest: bodyDigest});
        if (verdict !== 'allow' && verdict !== 'manual') throw new TypeError('Browser network write refused');
        return verdict === 'manual' || held;
    }

    function dispatch(request, manual) {
        // Retain the original method, URL, headers, credentials, signal and body.
        // A manual response is opaque. There is no safe redirect target to replay.
        if (request.signal.aborted) throw new DOMException('Browser write aborted', 'AbortError');
        return manual && request.redirect !== 'error' ? fetch(request, {redirect: 'manual'}) : fetch(request);
    }

    globalThis.fetch = async function(input, init) {
        const request = new Request(input, init);
        return dispatch(request, request.method !== 'GET' && await allow(request));
    };

    Navigator.prototype.sendBeacon = function(url, body) {
        const request = new Request(new URL(url, document.baseURI), {
            method: 'POST', body, credentials: 'include', keepalive: true
        });
        // The synchronous return means queued for the guard. The native beacon
        // path survives when the Work's policy allows following redirects.
        allow(request).then(manual => {
            if (manual) return dispatch(request, true);
            beacon.call(this, request.url, body);
        }).catch(() => {});
        return true;
    };

    const states = new WeakMap();
    xhr.open = function(method, url, async = true, ...credentials) {
        states.get(this)?.cancel?.();
        states.get(this)?.clear?.();
        const destination = new URL(url, document.baseURI);
        const verb = String(method);
        const result = open.call(this, method, destination.href, async, ...credentials);
        states.set(this, {verb, destination, async, credentials, headers: new Headers()});
        return result;
    };
    xhr.setRequestHeader = function(name, value) {
        const state = states.get(this);
        if (state?.cancel) throw new DOMException('SENDING', 'InvalidStateError');
        const result = header.call(this, name, value);
        state?.headers.append(name, value);
        return result;
    };
    xhr.abort = function() {
        const state = states.get(this);
        if (state?.cancel) {
            state.cancel('abort');
            return;
        }
        return abort.call(this);
    };
    xhr.send = function(body = null) {
        const state = states.get(this);
        if (!state || state.verb.toUpperCase() === 'GET') return send.call(this, body);
        if (!state.async || this.readyState !== 1 || state.cancel)
            throw new DOMException('A synchronous or already pending write cannot be held', 'InvalidStateError');

        const controller = new AbortController();
        const type = this.responseType;
        const supported = ['', 'text', 'json', 'blob', 'arraybuffer'].includes(type)
            && !state.credentials.some(value => value != null) && !(body instanceof Document);
        const fields = {};
        let response = null;
        let timer;
        const fire = (event, progress = false) => this.dispatchEvent(progress ? new ProgressEvent(event) : new Event(event));
        const expose = () => {
            response = null;
            Object.assign(fields, {readyState: 1, response: null, responseText: '', responseURL: '',
                                   responseXML: null, status: 0, statusText: ''});
            for (const key of Object.keys(fields))
                Object.defineProperty(this, key, {configurable: true, get: () => fields[key]});
            Object.defineProperties(this, {
                getResponseHeader: {configurable: true, value: name => response?.headers.get(name) ?? null},
                getAllResponseHeaders: {configurable: true, value: () =>
                    response ? Array.from(response.headers, ([key, value]) => key + ': ' + value + '\r\n').join('') : ''}
            });
        };
        const finish = event => {
            clearTimeout(timer);
            state.cancel = null;
            expose();
            fields.readyState = 4;
            fire('readystatechange');
            fire(event, true);
            fire('loadend', true);
        };
        state.cancel = event => {
            controller.abort();
            clearTimeout(timer);
            if (event) finish(event);
        };
        state.clear = () => {
            for (const key of [...Object.keys(fields), 'getResponseHeader', 'getAllResponseHeaders']) delete this[key];
        };
        if (this.timeout) timer = setTimeout(() => state.cancel('timeout'), this.timeout);
        (async () => {
            const request = new Request(state.destination, {method: state.verb, headers: state.headers,
                body: state.verb.toUpperCase() === 'HEAD' ? null : body, signal: controller.signal,
                credentials: this.withCredentials ? 'include' : 'same-origin'});
            const manual = await allow(request, supported);
            if (controller.signal.aborted) return;
            if (!manual) {
                clearTimeout(timer);
                state.cancel = null;
                send.call(this, body);
                return;
            }
            // Native XMLHttpRequest has no redirect mode. For supported writes
            // use the same guarded Request and expose its final response on XHR.
            if (!supported)
                throw new TypeError('Unsupported guarded XMLHttpRequest');
            expose();
            fire('loadstart', true);
            const received = await dispatch(request, true);
            if (received.type === 'opaqueredirect') throw new TypeError('Browser write redirect refused');
            const value = type === 'json' ? await received.json().catch(() => null)
                : type === 'blob' ? await received.blob()
                : type === 'arraybuffer' ? await received.arrayBuffer()
                : await received.text();
            if (controller.signal.aborted) return;
            clearTimeout(timer);
            state.cancel = null;
            response = received;
            Object.assign(fields, {readyState: 4, response: value, responseURL: received.url,
                                   status: received.status, statusText: received.statusText});
            if (!type || type === 'text') fields.responseText = value;
            fire('readystatechange');
            fire('load', true);
            fire('loadend', true);
        })().catch(() => {
            if (!controller.signal.aborted) finish('error');
        });
    };
})();
"""
