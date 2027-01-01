"""Process-local clocks, credentials and broker redirects for the twin."""
from contextlib import contextmanager
import fcntl
import json
import os
import sys
import threading
import time
from pathlib import Path

from ..config import HERE, LIVE_STORE
from ..profiles import load_profile

TWIN_DIR = Path(os.environ['TWIN_DIR']) if 'TWIN_DIR' in os.environ else None
RT = Path(os.environ['TWIN_RT']) if 'TWIN_RT' in os.environ else None
INSTALLED_MODE = None


def _clock():
    config = json.loads((TWIN_DIR / 'clock.json').read_text())
    import time_machine
    owner = None
    if os.environ.get('TWIN_MODE') == 'server':
        RT.mkdir(mode=0o700, parents=True, exist_ok=True)
        owner = (RT / 'owner.lock').open('a')
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            owner.close()
            owner = None
    real = _real()
    offset_file = RT / 'offset'
    if offset_file.exists():
        destination = real + float(offset_file.read_text() or 0)
    else:
        destination = float(config['start'])
    traveller = time_machine.travel(destination, tick=True)
    coordinates = traveller.start()
    jump_file = TWIN_DIR / 'jump'
    def publish():
        tmp = offset_file.with_suffix('.tmp')
        tmp.write_text(repr(time.time() - _real()))
        tmp.replace(offset_file)

    def loop():
        while True:
            try:
                if owner is not None and jump_file.exists():
                    target = float(jump_file.read_text())
                    if target > time.time():
                        coordinates.move_to(target)
                    publish()
                    jump_file.unlink()
                elif owner is not None:
                    publish()
                elif offset_file.exists():
                    target = _real() + float(offset_file.read_text() or 0)
                    if abs(target - time.time()) > 1:
                        coordinates.move_to(target)
            except Exception:  # noqa: BLE001
                pass
            _sleep(0.5)
    if owner is not None:
        publish()
    threading.Thread(target=loop, daemon=True, name='twin-clock').start()


_sleep = time.sleep


def _real():
    import time_machine
    return time_machine.escape_hatch.time.time() if time_machine.escape_hatch.is_travelling() else time.time()


def _keys():
    from personal_agent import browser_jar
    path = TWIN_DIR / 'keys.json'
    @contextmanager
    def keys():
        with (TWIN_DIR / 'keys.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield json.loads(path.read_text()) if path.exists() else {}

    def get(self):
        with keys() as data:
            value = data.get(f'{self.service}|{self.account}')
        return value.encode() if value else None

    def create(self):
        import base64

        with keys() as data:
            name = f'{self.service}|{self.account}'
            if name not in data:
                data[name] = base64.urlsafe_b64encode(os.urandom(32)).decode()
                tmp = path.with_suffix('.tmp')
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, 'w') as handle:
                    json.dump(data, handle)
                tmp.replace(path)
            return data[name].encode()
    for key_type in (browser_jar.KeychainKey, browser_jar.SecretServiceKey):
        key_type.get = get
        key_type.create = create
        key_type.delete = lambda self: False


def _launch(argv):
    """Every ``python -I [-S] REST`` in argv (a limit launcher execs an inner one) -> ``... twin_launch.py REST``."""
    out, i = [], 0
    while i < len(argv):
        item = str(argv[i])
        out.append(argv[i])
        i += 1
        if 'python' in os.path.basename(item) and i < len(argv) and argv[i] == '-I':
            while i < len(argv) and argv[i] in ('-I', '-S', '-E', '-s', '-B', '-u'):
                out.append(argv[i])
                i += 1
            out.append(str(RT / 'twin_launch.py'))
    return out


class _FirstLine:
    """The runner's stdin: its first line (the sandbox config) gets the twin clock on the code's PYTHONPATH."""

    def __init__(self, stream):
        self._stream, self._done = stream, False

    def write(self, text):
        if not self._done:
            self._done = True
            config = json.loads(text)
            config['env'] = {**config.get('env', {}), 'PYTHONPATH': str(RT / 'tm'), 'TWIN_RT': str(RT)}
            config['allowRead'] = [*config.get('allowRead', ()), str(RT)]
            config['argv'] = _launch(config.get('argv') or [])
            text = json.dumps(config) + '\n'
        return self._stream.write(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _code_runs():
    from personal_agent import code_run
    sim = json.loads((TWIN_DIR / 'sim.json').read_text())
    original_session = code_run.CodeRunner._session

    def session(self, node, runtime, workdir, argv, policy, roots, *args, **kwargs):
        real_popen = self.popen

        def popen(argv_, **kw):
            if str(argv_[-1]).endswith('runner.mjs'):
                env = dict(kw.get('env') or {})
                env.update({'NODE_OPTIONS': '--require ' + json.dumps(str(HERE / 'preload.cjs')),
                            'TWIN_REDIRECT_SUFFIX': sim['suffix'], 'TWIN_REDIRECT_PORT': str(sim['port']),
                            'NODE_EXTRA_CA_CERTS': sim['ca'], 'TWIN_WORK_ID': str(self.work_id)})
                kw['env'] = env
                process = real_popen(argv_, **kw)
                process.stdin = _FirstLine(process.stdin)
                return process
            return real_popen(argv_, **kw)
        self.popen = popen
        try:
            return original_session(self, node, runtime, workdir, argv, policy, roots, *args, **kwargs)
        finally:
            self.popen = real_popen
    code_run.CodeRunner._session = session


def save_fake_slot(store, profile):
    from personal_agent import api_requests
    from personal_agent.api_credentials import ApiCredentials

    name = profile.SLOT
    slot = store.config(api_requests.SLOTS_KEY, {})[name]
    fake = profile.FAKE_FIELDS
    assert all(field['use'] == 'in_code' for field in slot['fields'])
    code = {key: slot[key] for key in ('fields', 'reads', 'ledger_reads', 'order_fields') if key in slot}
    kwargs = {key: slot[key] for key in ('header', 'scheme', 'max_age_seconds', 'note', 'money') if key in slot}
    if slot.get('subject'):
        kwargs.update(subject_field=slot['subject']['field'], subject_value=slot['subject']['value'])
    api_requests.save_slot(store, name, slot['hosts'], fake, encrypted=True, code=code, **kwargs)
    saved = api_requests.slots(store)[name]
    if ApiCredentials(store).read(name, saved) != fake:
        raise RuntimeError('twin could not read its fake broker slot')


def _api_transport(module):
    import http.client
    import socket
    import ssl
    from urllib.parse import urlsplit

    sim = json.loads((TWIN_DIR / 'sim.json').read_text())
    context = ssl.create_default_context(cafile=sim['ca'])
    original = module.ApiRequests.__init__

    def init(self, store, work_id, **kwargs):
        transport = kwargs.get('transport') or module.http_request

        def send(method, url, headers, body, timeout):
            target = urlsplit(url)
            host = (target.hostname or '').rstrip('.')
            if host != sim['suffix'] and not host.endswith('.' + sim['suffix']):
                return transport(method, url, headers, body, timeout)
            # Keep hostname verification on the original HTTPS name, never resolve it.
            connection = http.client.HTTPSConnection(host, context=context, timeout=timeout)
            try:
                with socket.create_connection(('127.0.0.1', sim['port']), timeout) as raw:
                    connection.sock = context.wrap_socket(raw, server_hostname=host)
                    headers = {**headers, 'X-Twin-Work': str(work_id)}
                    path = target.path or '/'
                    if target.query:
                        path += '?' + target.query
                    connection.request(method, path, body, headers)
                    response = connection.getresponse()
                    return (response.status, {k.lower(): v for k, v in response.getheaders()},
                            response.read(module.MAX_RESPONSE_BYTES + 1))
            finally:
                connection.close()

        return original(self, store, work_id, **{**kwargs, 'transport': send})

    module.ApiRequests.__init__ = init


def _preparation_audit(module):
    original = module.PreparationsService.preparation_run_fact
    audit = Path(os.environ['TWIN_AUDIT'])

    def fact(self, job):
        result = original(self, job)
        payment = next((line for line in result.splitlines() if line.startswith(('결제:', 'Payment:', 'Payments:', '決済:', '付款：'))), None)
        if (job.get('request_key') or '').startswith('preparation:'):
            entry = {'job_id': job['id'], 'at': time.time(), 'payment': payment}
            with audit.open('a') as log:
                log.write(json.dumps(entry, ensure_ascii=False) + '\n')
        return result

    module.PreparationsService.preparation_run_fact = fact


class RecordedCalendar:
    """The owner's calendar as it stood at the twin's clock: an event shows once it was created, until it was removed."""

    def __init__(self, path):
        self.path = Path(path)

    def query(self, owner, start, end, timezone):
        from personal_agent.google_calendar import _instant
        now, first, last = time.time(), _instant(start, timezone), _instant(end, timezone)
        rows = []
        for event in json.loads(self.path.read_text()):
            if event.get('created', 0) > now or event.get('removed', float('inf')) <= now:
                continue
            if _instant(event['start'], timezone) < last and _instant(event['end'], timezone) > first:
                rows.append({'id': event['id'], 'etag': '', 'summary': event['summary'], 'start': event['start'],
                             'end': event['end'], 'location': event.get('location', ''), 'status': 'confirmed',
                             'calendar': event.get('calendar', ''), 'calendar_primary': bool(event.get('primary'))})
        rows.sort(key=lambda row: _instant(row['start'], timezone))
        return {'events': rows, 'window': {'start': start, 'end': end, 'timezone': timezone},
                'evidence': {'operation': 'calendar-query', 'calendar': 'shown', 'skipped_calendars': [],
                             'calendars': sorted({row['calendar'] for row in rows}), 'complete': True,
                             'truncated': False, 'result_count': len(rows), 'effect': 'none'}}


def _calendar(module):
    path = TWIN_DIR / 'calendar.json'
    if path.is_file():
        module.GoogleConnections.calendar_for_owner = lambda self, owner_id: RecordedCalendar(path)


def _gate_audit(module):
    original = module.PaymentAuthority.effect_root
    audit = Path(os.environ['TWIN_AUDIT']).with_name('gate.jsonl')
    profile = load_profile(json.loads((TWIN_DIR / 'sim.json').read_text())['profile'])

    def effect_root(self, job, binding, **kwargs):
        result = original(self, job, binding, **kwargs)
        if kwargs.get('capability') == profile.SLOT:
            entry = {'job_id': job['id'], 'at': time.time(),
                     'result': result.get('refused') or (
                         'owner_typed' if result.get('owner_typed') else
                         'root_covers_action' if result.get('object') else 'no_root')}
            with audit.open('a') as log:
                log.write(json.dumps(entry, ensure_ascii=False) + '\n')
        return result

    module.PaymentAuthority.effect_root = effect_root


def _at_boot(module):
    original = module.configured_service

    def configured(store, environ=None):
        expected = Path(os.environ['TWIN_DATA']).resolve()
        if store.private.parent.resolve() != expected or expected == LIVE_STORE or LIVE_STORE in expected.parents:
            raise RuntimeError('twin server data folder mismatch')
        save_fake_slot(store, load_profile(json.loads((TWIN_DIR / 'sim.json').read_text())['profile']))
        return original(store, environ)

    module.configured_service = configured


def _bridge_clock(module):
    original = module.BoundedExecutionAdapter.environment
    launcher = HERE / 'boot' / 'bridge.py'

    def environment(self, engine_id, binary, run_dir, *args, **kwargs):
        env = original(self, engine_id, binary, run_dir, *args, **kwargs)
        # The adapter writes this before preparing the worker environment. Both
        # the CLI path and the ACP session then read the same command and args.
        config = Path(run_dir) / 'agentos-mcp.json'
        if config.is_file():
            spec = json.loads(config.read_text(encoding='utf-8'))
            bridge = spec['mcpServers']['agentos']
            if bridge['args'][:2] == ['-m', 'personal_agent.mcp_bridge']:
                bridge['args'] = [str(launcher), str(TWIN_DIR), str(RT), *bridge['args']]
                config.write_text(json.dumps(spec, ensure_ascii=False), encoding='utf-8')
        return env

    module.BoundedExecutionAdapter.environment = environment


#: The Codex CLI writes the wall-clock date into the model's context (``<current_date>``), outside the twin
#: clock. A replay of an earlier day then reads its own rounds as after the fact and refuses to act on signals.
CODEX_TWIN_DATE = ('-c', 'include_environment_context_time=false')


def codex_argv(argv):
    """A Codex launch without the wall-clock date; Still's own turn context states the twin time."""
    if isinstance(argv, (list, tuple)) and argv and os.path.basename(str(argv[0])) == 'codex':
        return [argv[0], *CODEX_TWIN_DATE, *argv[1:]]
    return argv


def _codex_date():
    import subprocess
    original = subprocess.Popen.__init__

    def init(self, args, *rest, **kwargs):
        original(self, codex_argv(args), *rest, **kwargs)
    subprocess.Popen.__init__ = init


def _codex_acp_date(module):
    """The ACP route's Codex reads the turn's own ``config.toml``, not the command line: the same key there."""
    original = module.acp_codex_config

    def acp_codex_config(*args, **kwargs):
        return [*original(*args, **kwargs), CODEX_TWIN_DATE[1]]
    module.acp_codex_config = acp_codex_config


def _bounded_execution(module):
    _bridge_clock(module)
    _codex_acp_date(module)


def install():
    global INSTALLED_MODE
    mode = os.environ.get('TWIN_MODE')
    if os.environ.get('TWIN_DISABLE') == '1' or mode not in ('server', 'follower', 'keys'):
        return
    if mode != 'keys':
        _clock()
    _keys()
    if mode == 'server':
        _codex_date()
    hooks = {}
    if mode == 'server':
        hooks.update({
            'personal_agent.bounded_execution': _bounded_execution,
            'personal_agent.code_run': lambda module: _code_runs(),
            'personal_agent.api_requests': _api_transport,
            'personal_agent.preparations_service': _preparation_audit,
            'personal_agent.payment_authority': _gate_audit,
            'personal_agent.google_connections': _calendar,
        })
        # quickstart is executed as __main__ by runpy, which only fetches code from
        # its loader. The launcher imports it normally so this hook runs first.
        hooks['personal_agent.quickstart'] = _at_boot

    class _After:
        @staticmethod
        def find_spec(name, path=None, target=None):
            if name in hooks:
                for finder in sys.meta_path:
                    if finder is _After:
                        continue
                    spec = getattr(finder, 'find_spec', lambda *a: None)(name, path, target)
                    if spec is not None and spec.loader is not None:
                        original = spec.loader.exec_module

                        def exec_module(module, original=original, name=name):
                            original(module)
                            hooks[name](module)
                        spec.loader.exec_module = exec_module
                        return spec
            return None
    sys.meta_path.insert(0, _After)
    INSTALLED_MODE = mode


install()
