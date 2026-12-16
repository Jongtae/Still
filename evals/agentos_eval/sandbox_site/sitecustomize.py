"""Sandbox-only import guard: no PyObjC, so no WebKit window can reach the owner's screen.

A browser-world run (#1122) sets ``AGENTOS_EVAL_BROWSER_ORIGINS`` instead: PyObjC
stays available so the embedded browser runs (headless for Work), and Still's
test-only exact-origin allowance is given those loopback origins and nothing
else (``eval_browser_reach.py``).  An origin other than ``127.0.0.1:<port>``
stops the sandbox.

The eval launcher puts this folder first on ``PYTHONPATH`` of every sandbox
Still process (and the browser worker inherits it).  Still already treats
missing PyObjC as "embedded browser unavailable"
(``browser_session.webkit_unavailable_reason``), so the sandbox runs its
normal code path without a window.  Not used by the owner's live server.
"""
import sys

BLOCKED = frozenset({'objc', 'AppKit', 'WebKit', 'Foundation', 'Cocoa', 'Quartz', 'PyObjCTools'})


class _NoPyObjC:
    @staticmethod
    def find_spec(name, path=None, target=None):
        if name.split('.', 1)[0] in BLOCKED:
            raise ImportError(f'{name} is disabled in Still eval sandboxes')
        return None


import os as _os

_BROWSER_ORIGINS = _os.environ.get('AGENTOS_EVAL_BROWSER_ORIGINS', '')
if not _BROWSER_ORIGINS:
    sys.meta_path.insert(0, _NoPyObjC())


# Eval-only: with AGENTOS_EVAL_TELEGRAM_ROOT set, the sandbox's Bot API calls go to the
# eval's loopback stand-in (``agentos_eval.fake_telegram``) instead of api.telegram.org.
# Only a loopback root is accepted; the sandbox's bot token is made up as well.

_TELEGRAM_ROOT = _os.environ.get('AGENTOS_EVAL_TELEGRAM_ROOT', '')
_TELEGRAM_MODULE = 'personal_agent.conversation_handoff'


def _loopback(root):
    from urllib.parse import urlsplit
    parts = urlsplit(root)
    return parts.scheme == 'http' and parts.hostname == '127.0.0.1' and not parts.path.strip('/')


class _TelegramRoot:
    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != _TELEGRAM_MODULE:
            return None
        import importlib.machinery
        for finder in sys.meta_path:
            if finder is _TelegramRoot or isinstance(finder, (_NoPyObjC, _TelegramRoot)):
                continue
            spec = getattr(finder, 'find_spec', lambda *a: None)(name, path, target)
            if spec is not None and spec.loader is not None:
                original = spec.loader.exec_module

                def exec_module(module, original=original):
                    original(module)
                    module.TELEGRAM_API_ROOT = _TELEGRAM_ROOT
                    module.TELEGRAM_FILE_ROOT = _TELEGRAM_ROOT + '/file'
                spec.loader.exec_module = exec_module
                return spec
        return None


if _TELEGRAM_ROOT:
    if not _loopback(_TELEGRAM_ROOT):
        # ``site`` only warns about an exception raised here, so the sandbox stops itself instead.
        sys.stderr.write('AGENTOS_EVAL_TELEGRAM_ROOT must be an http://127.0.0.1:<port> root\n')
        _os._exit(2)
    sys.meta_path.insert(0, _TelegramRoot())


class _BrowserReach:
    """After ``personal_agent.browser_session`` loads, give its test-only allowance the world's origins."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != 'personal_agent.browser_session':
            return None
        for finder in sys.meta_path:
            if isinstance(finder, (_NoPyObjC, _TelegramRoot, _BrowserReach)) or finder in (_TelegramRoot, _BrowserReach):
                continue
            spec = getattr(finder, 'find_spec', lambda *a: None)(name, path, target)
            if spec is not None and spec.loader is not None:
                original = spec.loader.exec_module

                def exec_module(module, original=original):
                    original(module)
                    import eval_browser_reach
                    eval_browser_reach.apply(module, _ORIGINS)
                spec.loader.exec_module = exec_module
                return spec
        return None


if _BROWSER_ORIGINS:
    try:
        import eval_browser_reach as _reach
        _ORIGINS = _reach.parse(_BROWSER_ORIGINS)
    except ValueError as exc:
        sys.stderr.write(f'{exc}\n')
        _os._exit(2)
    sys.meta_path.insert(0, _BrowserReach())


_WORKER_PIN = _os.environ.get('AGENTOS_EVAL_WORKER_PIN', '')


class _PinnedWorker:
    """#1296: after ``personal_agent.orchestrator`` loads, hold its worker catalogue to the sweep's pin."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != 'personal_agent.orchestrator':
            return None
        for finder in sys.meta_path:
            if finder is _PinnedWorker or isinstance(finder, _NoPyObjC):
                continue
            spec = getattr(finder, 'find_spec', lambda *a: None)(name, path, target)
            if spec is not None and spec.loader is not None:
                original = spec.loader.exec_module

                def exec_module(module, original=original):
                    original(module)
                    import eval_worker_pin
                    eval_worker_pin.apply(module, _PIN)
                spec.loader.exec_module = exec_module
                return spec
        return None


if _WORKER_PIN:
    try:
        import eval_worker_pin as _pin_module
        _PIN = _pin_module.parse(_WORKER_PIN)
    except ValueError as exc:
        sys.stderr.write(f'{exc}\n')
        _os._exit(2)
    sys.meta_path.insert(0, _PinnedWorker)


# Pop the setting before Still launches subprocesses so only this Python
# server travels. The worker CLI and external services keep their own clocks.
_EVAL_CLOCK_AT = _os.environ.pop('AGENTOS_EVAL_CLOCK_AT', None)
_EVAL_CLOCK_FILE = _os.environ.pop('AGENTOS_EVAL_CLOCK_FILE', None)


def _follow_clock_file(time_machine, traveller, path):
    """#1864: re-anchor this server's clock when the probe writes a new time (after its setup)."""
    import json
    import time as _real_time_module
    seen = None
    while True:
        try:
            with open(path) as handle:
                request = json.load(handle)
        except (OSError, ValueError):
            request = None
        if isinstance(request, dict) and request.get('token') != seen and isinstance(request.get('at'), str):
            seen = request['token']
            try:
                traveller.stop()
                traveller = time_machine.travel(request['at'], tick=True)
                traveller.start()
                # Sample the travelled clock in the server so Telegram capture shares its time origin.
                monotonic = _real_time_module.monotonic()
                epoch = _real_time_module.time()
                with open(path + '.applied', 'w') as handle:
                    json.dump({'token': seen, 'epoch': epoch, 'monotonic': monotonic}, handle)
            except (TypeError, ValueError) as exc:
                sys.stderr.write(f'Invalid simulated clock re-anchor: {exc}\n')
        _real_time_module.sleep(0.2)


if _EVAL_CLOCK_AT is not None:
    try:
        import time_machine as _time_machine
        _traveller = _time_machine.travel(_EVAL_CLOCK_AT, tick=True)
        _traveller.start()
        if _EVAL_CLOCK_FILE:
            import threading as _threading
            _threading.Thread(target=_follow_clock_file, args=(_time_machine, _traveller, _EVAL_CLOCK_FILE),
                              name='eval-clock', daemon=True).start()
    except ImportError:
        sys.stderr.write('AGENTOS_EVAL_CLOCK_AT requires time-machine in the sandbox server Python\n')
        _os._exit(2)
    except (TypeError, ValueError) as exc:
        sys.stderr.write(f'Invalid AGENTOS_EVAL_CLOCK_AT: {exc}\n')
        _os._exit(2)
