(() => {
    'use strict';

    // Event protocol from telegram.org/js/telegram-web-app.js (Last-Modified 2026-11-09).
    // Upstream SHA-256: baa788a6f686f4238db1b82ce8e76470930af7411b18b521ebb95a2c1480a267
    function postEvent(eventType, eventData = '') {
        if (window.TelegramWebviewProxy !== undefined) {
            window.TelegramWebviewProxy.postEvent(eventType, JSON.stringify(eventData));
        } else if (window.external && 'notify' in window.external) {
            window.external.notify(JSON.stringify({ eventType, eventData }));
        } else if (window.parent !== window) {
            window.parent.postMessage(JSON.stringify({ eventType, eventData }), 'https://web.telegram.org');
        } else {
            return false;
        }
        return true;
    }

    function sendData(data) {
        const size = new TextEncoder().encode(data).byteLength;
        return size > 0 && size <= 4096 && postEvent('web_app_data_send', { data });
    }

    const args = new URLSearchParams(window.location.search).getAll('s');
    if (args.length !== 1 || !/^[A-Za-z0-9_-]+$/.test(args[0])) return;
    let spec;
    try {
        const bytes = Uint8Array.from(atob(args[0].replace(/-/g, '+').replace(/_/g, '/')),
            char => char.charCodeAt(0));
        spec = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
    } catch {
        return;
    }
    if (spec?.v !== 2 || !Array.isArray(spec.fields)) return;

    const text = spec.text;
    document.documentElement.lang = spec.lang;
    document.title = document.getElementById('title').textContent = spec.title;
    const status = document.getElementById('status');
    try {
        if (!postEvent('web_app_ready') || !postEvent('web_app_expand') || !globalThis.crypto?.subtle) {
            status.textContent = text.no_bridge;
            return;
        }
    } catch {
        status.textContent = text.no_bridge;
        return;
    }

    const save = document.getElementById('save');
    const unknown = document.getElementById('unknown');
    const fields = document.getElementById('fields');
    const inputs = spec.fields.map(({ name, label, help, example, url, show }, index) => {
        const row = document.createElement('div');
        row.className = 'field';
        const title = document.createElement('label');
        title.textContent = label;
        title.htmlFor = 'f' + index;
        row.append(title);
        const input = document.createElement('input');
        input.id = 'f' + index;
        const described = [];
        const note = (suffix, value) => {
            const line = document.createElement('p');
            line.id = input.id + suffix;
            line.textContent = value;
            described.push(line.id);
            row.append(line);
        };
        if (help) note('h', help);
        if (example) note('e', text.example + ': ' + example);
        // The address comes from the confirmed draft and never carries anything typed here.
        if (typeof url === 'string' && /^https:\/\/[^/?#@]+(\/[^?#]*)?$/.test(url)) {
            const open = document.createElement('button');
            open.type = 'button';
            open.className = 'link';
            open.textContent = text.open + ' (' + url.split('/')[2] + ')';
            open.onclick = () => postEvent('web_app_open_link', { url });
            row.append(open);
        }
        input.type = show === true ? 'text' : 'password';
        input.autocomplete = 'off';
        input.autocapitalize = 'off';
        input.spellcheck = false;
        if (described.length) input.setAttribute('aria-describedby', described.join(' '));
        row.append(input);
        fields.append(row);
        return [name, input];
    });

    // A signal names the draft only; no typed value goes with it.
    const signal = action => {
        for (const [, input] of inputs) input.value = '';
        if (!sendData('still-input:' + action + ':' + spec.draft)) status.textContent = text.no_bridge;
    };
    const expired = () => Date.now() >= spec.exp * 1000;
    const close = () => {
        for (const [, input] of inputs) {
            input.value = '';
            input.disabled = true;
        }
        status.textContent = text.expired;
        save.textContent = text.reopen;
        save.disabled = false;
        save.onclick = () => signal('reopen');
    };
    unknown.textContent = text.unknown;
    unknown.hidden = false;
    unknown.onclick = () => signal('help');
    save.textContent = text.save;
    save.hidden = false;
    save.onclick = async () => {
        if (expired()) {
            close();
            return;
        }
        save.disabled = true;
        status.textContent = '';
        const body = Object.fromEntries(inputs.map(([name, input]) => [name, input.value]));
        try {
            const plaintext = JSON.stringify(body);
            // Even before encryption, this much plaintext cannot fit in a Telegram submission.
            if (new TextEncoder().encode(plaintext).byteLength > 4096) {
                status.textContent = text.too_long;
                return;
            }
            const token = await globalThis.stillSeal(spec.k, spec.kid, plaintext);
            if (new TextEncoder().encode(token).byteLength > 4096) {
                status.textContent = text.too_long;
                return;
            }
            for (const [, input] of inputs) input.value = '';
            if (sendData(token)) return;
            status.textContent = text.no_bridge;
        } catch {
            status.textContent = text.no_bridge;
        } finally {
            if (status.textContent) save.disabled = false;
        }
    };
    // A phone suspends timers while the page is in the background, so its return is checked too.
    if (expired()) close();
    else {
        setTimeout(() => { if (expired()) close(); }, spec.exp * 1000 - Date.now() + 500);
        document.addEventListener('visibilitychange', () => { if (!document.hidden && expired()) close(); });
    }
})();
