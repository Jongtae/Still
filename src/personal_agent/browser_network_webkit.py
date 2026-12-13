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
    const call = Function.prototype.call.bind(Function.prototype.call);
    const getter = (prototype, name) => Object.getOwnPropertyDescriptor(prototype, name).get;
    const requestURL = getter(Request.prototype, 'url'), requestMethod = getter(Request.prototype, 'method');
    const requestBody = getter(Request.prototype, 'body'), requestSignal = getter(Request.prototype, 'signal');
    const requestRedirect = getter(Request.prototype, 'redirect'), urlHref = getter(URL.prototype, 'href');
    const aborted = getter(AbortSignal.prototype, 'aborted');
    const clone = Request.prototype.clone, getReader = ReadableStream.prototype.getReader;
    const read = ReadableStreamDefaultReader.prototype.read, cancel = ReadableStreamDefaultReader.prototype.cancel;
    const Bytes = Uint8Array, View = DataView, setBytes = Bytes.prototype.set;
    const typedArray = Object.getPrototypeOf(Bytes.prototype);
    const byteLength = getter(typedArray, 'byteLength'), buffer = getter(typedArray, 'buffer');
    const mapGet = WeakMap.prototype.get, mapSet = WeakMap.prototype.set, mapDelete = WeakMap.prototype.delete;
    const stringify = String, upperCase = String.prototype.toUpperCase;
    let held = false, pushed = false;
    // Updates are a conservative hint. Only a native verdict can permit a send.
    Object.defineProperty(globalThis, '__stillNetworkCapState', {value: value => {
        pushed = true;
        held = value === true;
    }});
    post?.({frame: true}).then(state => { if (!pushed) held = state === 'manual'; }).catch(() => {});

    async function digest(request) {
        if (!call(requestBody, request))
            return 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';
        if (!hash) return null;
        const reader = call(getReader, call(requestBody, call(clone, request)));
        const bytes = new Bytes(1024 * 1024);
        let size = 0;
        try {
            while (true) {
                const {value, done} = await call(read, reader);
                if (done) break;
                const length = call(byteLength, value);
                if (size + length > call(byteLength, bytes)) return null;
                call(setBytes, bytes, value, size);
                size += length;
            }
            const result = new Bytes(await hash('SHA-256', new View(call(buffer, bytes), 0, size)));
            const digits = '0123456789abcdef';
            let hex = '';
            for (let i = 0; i < 32; i++) hex += digits[result[i] >> 4] + digits[result[i] & 15];
            return hex;
        } finally {
            call(cancel, reader).catch(() => {});
        }
    }

    async function allow(request, identifiable = true) {
        const bodyDigest = identifiable ? await digest(request) : null;
        if (call(aborted, call(requestSignal, request))) throw new DOMException('Browser write aborted', 'AbortError');
        const verdict = await post({url: call(requestURL, request), method: call(requestMethod, request), digest: bodyDigest});
        if (verdict !== 'allow' && verdict !== 'manual') throw new TypeError('Browser network write refused');
        return verdict === 'manual' || held;
    }

    function dispatch(request, manual) {
        // Retain the original method, URL, headers, credentials, signal and body.
        // A manual response is opaque. There is no safe redirect target to replay.
        if (call(aborted, call(requestSignal, request))) throw new DOMException('Browser write aborted', 'AbortError');
        return manual && call(requestRedirect, request) !== 'error' ? fetch(request, {redirect: 'manual'}) : fetch(request);
    }

    globalThis.fetch = async function(input, init) {
        const request = new Request(input, init);
        return dispatch(request, call(requestMethod, request) !== 'GET' && await allow(request));
    };

    Navigator.prototype.sendBeacon = function(url, body) {
        const request = new Request(new URL(url, document.baseURI), {
            method: 'POST', body, credentials: 'include', keepalive: true
        });
        // The synchronous return means queued for the guard. The native beacon
        // path survives when the Work's policy allows following redirects.
        (async () => {
            try {
                if (await allow(request)) await dispatch(request, true);
                else call(beacon, this, call(requestURL, request), body);
            } catch (_) {
                // The synchronous API cannot report a later network refusal.
            }
        })();
        return true;
    };

    const states = new WeakMap();
    xhr.open = function(method, url, async = true, ...credentials) {
        call(mapGet, states, this)?.cancel?.();
        call(mapGet, states, this)?.clear?.();
        const verb = stringify(method);
        const destination = call(urlHref, new URL(url, document.baseURI));
        const asynchronous = !!async;
        // Native open can synchronously fire readystatechange, whose page handler can call send.
        const next = {verb, destination, asynchronous, credentials, headers: new Headers()};
        call(mapSet, states, this, next);
        try {
            return call(open, this, verb, destination, asynchronous, ...credentials);
        } catch (error) {
            if (call(mapGet, states, this) === next) call(mapDelete, states, this);
            throw error;
        }
    };
    xhr.setRequestHeader = function(name, value) {
        const state = call(mapGet, states, this);
        if (state?.cancel) throw new DOMException('SENDING', 'InvalidStateError');
        const result = header.call(this, name, value);
        state?.headers.append(name, value);
        return result;
    };
    xhr.abort = function() {
        const state = call(mapGet, states, this);
        if (state?.cancel) {
            state.cancel('abort');
            return;
        }
        return abort.call(this);
    };
    xhr.send = function(body = null) {
        const state = call(mapGet, states, this);
        if (!state) throw new DOMException('XMLHttpRequest must be opened through the guard', 'InvalidStateError');
        if (call(upperCase, state.verb) === 'GET') return call(send, this, body);
        if (!state.asynchronous || this.readyState !== 1 || state.cancel)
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
                body: call(upperCase, state.verb) === 'HEAD' ? null : body, signal: controller.signal,
                credentials: this.withCredentials ? 'include' : 'same-origin'});
            const manual = await allow(request, supported);
            if (controller.signal.aborted) return;
            if (!manual) {
                clearTimeout(timer);
                state.cancel = null;
                call(send, this, body);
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
