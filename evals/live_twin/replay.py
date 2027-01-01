"""Replay a sampled window on a fresh twin, using only evidence from the live copy."""
from contextlib import closing, contextmanager, ExitStack
import fcntl
import json
import shutil
import os
import re
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

from personal_agent.work_status import TERMINAL
from personal_agent.protective_orders import cancel_claims

from .config import CHECKOUT, HERE, WINDOW, data_dir, inside, kst, load_day, readonly, runtime_dir, short_time
from evals.agentos_eval.report import content_digest, file_digest, folder_digest

from .acceptance import check_expectation, simulator_digest, source_commit
from .profiles import load_profile
from .sample_windows import relevant_runs, scheduled_runs
from .seed import payment_autonomy_at

#: Seconds one judgment qualification may take (``evals.agentos_eval.cli``: a fresh one took about 410 s).
JUDGMENT_TIMEOUT = 900
#: How long an already due row or an unsent reply may hold the clock.
SETTLE_SECONDS = 120
#: How long after the start the clock runs in real time.
SETUP_SECONDS = 30


def owner_inputs(live, day, start, end, operations):
    with closing(readonly(live, capture=True)) as db:
        _, autonomy_changes = payment_autonomy_at(db, start)
        events = [(at, 'settings_payment_autonomy', mode) for at, mode in autonomy_changes if at < end]
        events.extend((r[0], 'say', r[1]) for r in db.execute(
            "SELECT created,message FROM jobs WHERE owner_typed=1 AND created>=? AND created<? ORDER BY created,id",
            (start, end)))
        db.row_factory = sqlite3.Row
        # Explicit command stops come from Settings. Only seeded commands retain
        # their captured IDs. Other command revocations can come from replayed Work.
        for row in db.execute(
            "SELECT * FROM owner_roots WHERE "
            "(via='owner-settings' AND created_at>=? AND created_at<?) OR "
            "(revoked_at>=? AND revoked_at<? AND "
            "(via='owner-settings' OR (kind='command' AND revoked_reason='owner-stopped' AND created_at<?))) "
            "ORDER BY created_at,id", (start, end, start, end, start),
        ):
            record = dict(row)
            if start <= record['created_at'] < end:
                events.append((record['created_at'], 'settings_root',
                               dict(record, revoked_at=None, revoked_reason=None)))
            revoked_at = record['revoked_at']
            if revoked_at is not None and start <= revoked_at < end:
                events.append((revoked_at, 'settings_root_revoked',
                               {key: record[key] for key in ('id', 'revoked_at', 'revoked_reason')}))
    for operation in operations:
        at = kst(day, operation['at'])
        if start <= at < end:
            events.append((at, 'op', operation['op']))
    return sorted(events, key=lambda e: e[0])


def scripted_inputs(day, start, end, says):
    """What the owner types in a window that asks what would have happened: none of the recorded inputs."""
    events = [(kst(day, item['at']), 'say', item['text']) for item in says]
    if any(not start <= at < end for at, _, _ in events):
        raise ValueError('a scripted message falls outside its window')
    return sorted(events, key=lambda e: e[0])


class Twin:
    def __init__(self, data):
        self.path = Path(data) / 'private' / 'quickstart.db'

    def busy(self, begin):
        with closing(readonly(self.path)) as db:
            marks = ','.join('?' for _ in TERMINAL)
            jobs = db.execute(f"SELECT count(*) FROM jobs WHERE status NOT IN ({marks}) AND created>=?",
                              (*TERMINAL, begin)).fetchone()[0]
            rows = db.execute("SELECT count(*) FROM preparations WHERE state='running'").fetchone()[0]
        return jobs + rows

    def unsettled(self, begin, now):
        """Rows already due that have not started and replies not sent yet; the clock must not pass them."""
        with closing(readonly(self.path)) as db:
            due = db.execute("SELECT count(*) FROM preparations WHERE state='scheduled' "
                             "AND coalesce(check_next_at,due_at)<=?", (now,)).fetchone()[0]
            replies = db.execute("SELECT count(*) FROM jobs WHERE created>=? AND response IS NOT NULL "
                                 "AND channel LIKE 'telegram:%' AND coalesce(delivery,'')<>'sent'", (begin,)).fetchone()[0]
        return due + replies

    def next_due(self, now):
        with closing(readonly(self.path)) as db:
            # #2006: a check due right now runs again after its interval, so the clock never passes more than one run.
            return db.execute(
                "SELECT min(at) FROM (SELECT coalesce(CASE WHEN check_next_at<=:now THEN :now+every_seconds "
                "ELSE check_next_at END,due_at) AS at FROM preparations WHERE state='scheduled') WHERE at>:now", {'now': now}
            ).fetchone()[0]

    def owner_event(self, kind, value, now):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            if kind == 'settings_payment_autonomy':
                db.execute("UPDATE config SET value=? WHERE key='payment_autonomy'", (json.dumps(value),))
                return value
            if kind == 'settings_root':
                columns = ','.join(value)
                marks = ','.join('?' for _ in value)
                db.execute(f'INSERT OR REPLACE INTO owner_roots({columns}) VALUES({marks})', tuple(value.values()))
                return {'id': value['id'][:8]}
            if kind == 'settings_root_revoked':
                changed = db.execute('UPDATE owner_roots SET revoked_at=?, revoked_reason=? '
                                     'WHERE id=? AND revoked_at IS NULL',
                                     (value['revoked_at'], value['revoked_reason'], value['id'])).rowcount
                if changed:
                    cancel_claims(db, root_id=value['id'])
                return {'id': value['id'][:8], 'reason': value['revoked_reason'], 'rows': changed}
            db.execute("UPDATE owner_roots SET revoked_at=?, revoked_reason='row-cancelled' "
                       "WHERE kind='command' AND revoked_at IS NULL AND id IN "
                       "(SELECT root_id FROM preparations WHERE state IN ('scheduled','proposed'))", (now,))
            n = db.execute("UPDATE preparations SET state='cancelled',updated_at=? "
                           "WHERE state IN ('scheduled','proposed')", (now,)).rowcount
            return {'rows': n}

    def first_runs(self, start, end, sample):
        with closing(readonly(self.path)) as db:
            return relevant_runs(scheduled_runs(db, start, end), start, sample)


def twin_now(rt):
    try:
        return time.time() + float((rt / 'offset').read_text())
    except (OSError, ValueError):
        return None


def jump(control, target):
    tmp = control / 'jump.tmp'
    tmp.write_text(repr(target))
    tmp.replace(control / 'jump')


def box_name():
    """#2057: ``STILL_TWIN_BOX`` names a second box so two days replay at once; each needs its own ``STILL_TWIN_RT``."""
    name = os.environ.get('STILL_TWIN_BOX') or 'still-twin-box'
    if not re.fullmatch(r'still-twin-box(-[a-z0-9]+)?', name):
        raise ValueError('STILL_TWIN_BOX must be still-twin-box or still-twin-box-<name>')
    return name


def sandbox_root():
    # Keep the slot at a stable path in the per-user macOS temp directory.
    if sys.platform == 'darwin':
        base = subprocess.check_output(['getconf', 'DARWIN_USER_TEMP_DIR'], text=True).strip()
        path = Path(base).resolve() / box_name()
    else:
        path = Path.home().resolve() / f'.{box_name()}'
    if path.is_symlink():
        raise ValueError('twin sandbox root must be a directory')
    path.mkdir(mode=0o700, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError('twin sandbox root must be private')
    return path


@contextmanager
def replay_lock(rt, root):
    with ExitStack() as stack:
        for path in (root / 'replay.lock', rt / 'replay.lock'):
            lock = stack.enter_context(path.open('a'))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (rt / 'owner.lock').open('a') as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def prepare_runtime(rt):
    import time_machine
    import _time_machine

    tm = rt / 'tm'
    tm.mkdir(mode=0o700, exist_ok=True)
    package = Path(time_machine.__file__).parent
    shutil.copytree(package, tm / package.name, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(_time_machine.__file__, tm)
    shutil.copy2(HERE / 'boot/twin_launch.py', rt / 'twin_launch.py')


def wait_port(process, port_file):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        code = process.poll()
        if port_file.exists() and (value := port_file.read_text().strip()):
            ready = json.loads(value)
            if isinstance(ready, dict):
                raise RuntimeError(ready['error'])
            if code is None:
                return ready
        if code is not None:
            raise RuntimeError(f'broker exited with status {code}; see sim.log')
        time.sleep(0.1)
    raise RuntimeError('broker did not publish a port; see sim.log')


def run_events(box, telegram, events, begin, until, sample, note, deadline, rt, control):
    twin = Twin(box.data)
    index, held = 0, None
    while time.monotonic() < deadline:
        if box.process.poll() is not None:
            raise RuntimeError(f'twin server exited with status {box.process.returncode}; see server.log')
        now = twin_now(rt)
        if now is None:
            time.sleep(0.25)
            continue
        if now >= until:
            return 'window_incomplete' if index < len(events) or twin.busy(begin) else 'window_elapsed'
        if sample.get('row_ids') or sample.get('successor_pattern'):
            runs = twin.first_runs(begin, until, sample)
            if (index == len(events) and len(runs) == sample.get('runs', 2)
                    and all(run[2] in TERMINAL for run in runs) and not twin.busy(begin)):
                note('sample_runs_finished', jobs=[run[0][:8] for run in runs])
                return 'sample_runs_finished'
        while index < len(events) and events[index][0] <= now:
            at, kind, value = events[index]
            index += 1
            if kind == 'say':
                message = telegram.say_at(value, at)
                note('owner_says', recorded=short_time(at), telegram_message=message)
            else:
                note(kind, recorded=short_time(at), **twin.owner_event(kind, value, now))
        if twin.busy(begin) or not twin.unsettled(begin, now):
            held = None
        elif held is None:
            held = time.monotonic()
        # A row Still refuses to start must not stop the replay for good.
        if not twin.busy(begin) and (held is None or time.monotonic() - held > SETTLE_SECONDS):
            next_input = events[index][0] if index < len(events) else until
            due = twin.next_due(now)
            # Land before the next tick. Give retries and Telegram polling a
            # short real-time idle period before moving the clock.
            target = min(next_input, due if due is not None else until, until) - 2
            # Still sets up its own rows on its first ticks; a jump before that would pass their first run.
            if target > now + 20 and now >= begin + SETUP_SECONDS:
                time.sleep(3)
                if not twin.busy(begin):
                    jump(control, target)
                    note('jump', to=short_time(target))
                    time.sleep(0.8)
                    continue
        time.sleep(0.5)
    return 'wall_timeout'


def twin_sandbox(sandbox):
    """The eval ``Sandbox`` with the warm ACP adapters, so a worker runs on the live transport from the first Work.

    A fresh slot installs them in the background and runs its first Works over the CLI fallback meanwhile.
    """
    class TwinSandbox(sandbox.Sandbox):
        def prepare(self):
            data = super().prepare()
            if not sandbox.clone_acp_tools(data):
                raise RuntimeError('no warm ACP adapters; run evals.agentos_eval.sandbox.warm_acp_tools first')
            return data

    return TwinSandbox


def judgment_ready(client):
    status = client.judgment()
    open_check = status['qualification'].get('state') in ('queued', 'running')
    return status['available'] and not status['active'].get('requalification_needed') and not open_check


def qualified_judgment(sandbox, client_type, root, rt, seed, cache, note, **options):
    """The judgment rows of a qualified Judgment AI for this slot, made before the recorded clock starts.

    The seed's qualification names the live store's folders, so a fresh twin has none: every plan and judgment of
    the window fell back and its Works ran without a plan, unlike the live ones.  A check takes minutes and cannot
    finish while the replay jumps the clock, so it runs first, on a copy of the seed whose scheduled work is
    cancelled.  The rows are bound to the slot's stable path and reused while they still hold.
    """
    with TemporaryDirectory(prefix='.qualify-', dir=cache.parent) as folder:
        quiet = Path(folder) / 'store'
        shutil.copytree(seed, quiet)
        with closing(sqlite3.connect(quiet / 'private' / 'quickstart.db')) as db, db:
            db.execute("UPDATE preparations SET state='cancelled' WHERE state NOT IN ('done','cancelled')")
        box = twin_sandbox(sandbox)(root, seed=quiet, slot=0, keep=False, start_timeout=180, **options)
        try:
            box.start(json.loads(cache.read_text()) if cache.is_file() else None)
            client = client_type(box.url)
            box.wait_healthy(client)
            client.login()
            # Still may start its own check at boot, which replaces one asked for meanwhile; wait for whichever runs.
            deadline = time.monotonic() + JUDGMENT_TIMEOUT
            for _attempt in range(3):
                status = client.wait_judgment(client.judgment()['main'], timeout=20)
                if judgment_ready(client):
                    break
                note('judgment_check', state=status['qualification'].get('state'))
                if status['qualification'].get('state') not in ('queued', 'running'):
                    client.requalify_judgment(status['main'], status)
                client.wait_judgment(status['main'], timeout=max(1, deadline - time.monotonic()))
            if not judgment_ready(client):
                raise RuntimeError(f"the twin's Judgment AI is not qualified: {client.judgment()['qualification']}")
            rows = box.read_config(sandbox.JUDGMENT_KEYS)
        finally:
            box.stop()
            (rt / 'offset').unlink(missing_ok=True)
    cache.write_text(json.dumps(rows))
    cache.chmod(0o600)
    note('judgment_ready')
    return rows


def snapshot(work, output):
    with closing(readonly(Path(work) / 'private' / 'quickstart.db')) as src, closing(sqlite3.connect(output)) as dst:
        src.backup(dst)


def recorded_inputs(args, sample, manifest, data):
    """One digest of everything the window starts from: capture, seed, day manifest, bars and a carried account."""
    files = [bar['file'] for bar in manifest.get('bars', [])] + [manifest[key] for key in ('calendar',) if manifest.get(key)] + [sample[key] for key in ('broker_state',) if sample.get(key)]
    return content_digest({'capture': file_digest(args.live), 'seed': folder_digest(args.seed), 'day': args.day,
                           'manifest': manifest, 'window': sample,
                           'files': {name: file_digest(inside(data, name)) for name in files}})


def replay(args, begin, until, sample, manifest, data, rt, root):
    from evals.agentos_eval import sandbox
    from evals.agentos_eval.client import AgentOSClient
    from evals.agentos_eval.fake_telegram import FakeTelegram

    pulse = threading.local()

    class RecordedTelegram(FakeTelegram):
        def say_at(self, text, at):
            # This clock override belongs only to the replay thread.
            pulse.at = at
            try:
                return self.say(text)
            finally:
                del pulse.at

    profile = load_profile(manifest['profile'])
    out = args.out
    certs = inside(data, manifest.get('certs', 'certs'))
    events = scripted_inputs(args.day, begin, until, sample['says']) if 'says' in sample else owner_inputs(
        args.live, args.day, begin, until, manifest.get('operations', []))
    out.mkdir(parents=True, mode=0o700)
    control = out / 'control'
    control.mkdir(mode=0o700)
    (control / 'clock.json').write_text(json.dumps({'start': begin}))
    if calendar := manifest.get('calendar'):
        shutil.copy2(inside(data, calendar), control / 'calendar.json')
    if account := sample.get('broker_state'):
        # The account an earlier replay of the same day ended with, so a window can start from a holding.
        shutil.copy2(inside(data, account), out / 'broker-state.json')
    (out / 'broker.jsonl').touch()
    (out / 'briefs.jsonl').touch()

    def note(kind, **fields):
        now = twin_now(rt)
        entry = {'twin': short_time(now) if now is not None else None, 'kind': kind, **fields}
        with (out / 'timeline.jsonl').open('a') as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + '\n')
        print(json.dumps(entry, ensure_ascii=False), flush=True)

    note('window', start=begin, end=until, profile=profile.NAME, source=source_commit(), simulator=simulator_digest(),
         inputs=recorded_inputs(args, sample, manifest, data),
         **({'expect': sample['expect']} if 'expect' in sample else {}))
    (rt / 'offset').unlink(missing_ok=True)
    prepare_runtime(rt)
    fields = {'TWIN_MODE': 'server', 'TWIN_DIR': str(control), 'TWIN_RT': str(rt),
              'TWIN_DATA': str(root / 'slot-0'), 'TWIN_PYTHON': sys.executable,
              'TWIN_AUDIT': str(out / 'briefs.jsonl')}
    passed = sandbox.PASS_ENV
    inherited = {key: os.environ.get(key) for key in (*fields, 'CODEX_HOME', 'TWIN_DISABLE')}
    os.environ.update(fields)
    os.environ.pop('CODEX_HOME', None)
    os.environ.pop('TWIN_DISABLE', None)
    sandbox.PASS_ENV += tuple(fields)
    box = telegram = broker = None
    reason = 'startup_failed'
    try:
        with (out / 'sim.log').open('w') as log:
            broker = subprocess.Popen(
                [sys.executable, '-m', 'evals.live_twin.sim.server', '--port-file', str(out / 'sim.port'),
                 '--clock-offset-file', str(rt / 'offset'), '--state', str(out / 'broker-state.json'),
                 '--log', str(out / 'broker.jsonl'), '--record', str(args.live), '--day', args.day,
                 '--data', str(data), '--certs', str(certs), '--cutoff', str(begin)],
                cwd=CHECKOUT, env={**os.environ, 'PYTHONPATH': str(CHECKOUT / 'src')}, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
        try:
            port = wait_port(broker, out / 'sim.port')
        except RuntimeError as exc:
            note('startup_failed', window=args.window, error=str(exc))
            return reason
        (control / 'sim.json').write_text(json.dumps({'profile': profile.NAME, 'suffix': profile.SUFFIX,
                                                      'port': port, 'ca': str(certs / 'ca.pem')}))
        telegram = RecordedTelegram(chat_id=0, clock=lambda: getattr(pulse, 'at', None) or twin_now(rt) or begin)
        telegram.start()
        server = {'python': str(HERE / 'boot/server'), 'src': CHECKOUT / 'src'}
        try:
            rows = qualified_judgment(sandbox, AgentOSClient, root, rt, args.seed, data / ('judgment.json' if box_name() == 'still-twin-box' else f'judgment-{box_name()}.json'), note, **server)
        except Exception as exc:
            note('startup_failed', window=args.window, error=str(exc)[:300])
            return reason
        box = twin_sandbox(sandbox)(root, seed=args.seed, telegram=telegram, slot=0, keep=True, start_timeout=180, **server)
        deadline = time.monotonic() + 60 * sample.get('wall_minutes', WINDOW // 60)
        box.start(rows)
        box.wait_healthy(AgentOSClient(box.url))
        note('started', cap=short_time(until))
        reason = 'aborted'  # until the window ends, whatever stops it is not a failure to start
        reason = run_events(box, telegram, events, begin, until, sample, note, deadline, rt, control)
        if broker.poll() is not None:
            reason = 'simulator_stopped'  # nothing Still did after that was answered or logged
    finally:
        sandbox.PASS_ENV = passed
        for key, value in inherited.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        # Stop all peers even if retaining an artifact fails.
        with ExitStack() as cleanup:
            if broker:
                cleanup.callback(stop_broker, broker)
            if telegram:
                cleanup.callback(telegram.stop)
            if box:
                cleanup.callback(save_sandbox, box, out)
            if telegram:
                (out / 'telegram.json').write_text(json.dumps(telegram.chat_since(0), ensure_ascii=False))
            note('stopped', reason=reason)
    return reason


def save_sandbox(box, out):
    box.stop()
    if box.data and (box.data / 'private' / 'quickstart.db').exists():
        snapshot(box.data, out / 'twin.db')
        if (box.data / 'server.log').is_file():
            shutil.copy2(box.data / 'server.log', out / 'server.log')
        shutil.rmtree(box.data)


def stop_broker(broker):
    broker.terminate()
    try:
        broker.wait(timeout=5)
    except subprocess.TimeoutExpired:
        broker.kill()
        broker.wait()


def run(args):
    data = data_dir(args.data)
    manifest = load_day(data, args.day)
    args.seed = inside(data, args.seed)
    args.out = inside(data, args.out)
    args.live = args.live.expanduser().resolve()
    sample = manifest.get('windows', {}).get(args.window, {}) if args.window else {}
    if args.window and not sample:
        raise ValueError('unknown recorded window')
    if 'expect' in sample:
        check_expectation(sample['expect'])
    begin = kst(args.day, args.begin or sample['begin'])
    until = begin + 60 * sample.get('minutes', WINDOW // 60)
    if deadline := args.until or sample.get('until'):
        until = min(until, kst(args.day, deadline))
    if until <= begin:
        raise ValueError('window deadline must follow its start')
    with (args.seed / 'SEED.json').open() as handle:
        if json.load(handle)['start'] != begin:
            raise ValueError('seed cutoff and replay start must match')

    def interrupt(*_):
        raise KeyboardInterrupt

    rt = runtime_dir()
    if rt == data or data in rt.parents or rt in data.parents:
        raise ValueError('twin clock runtime and private data must be separate directories')
    root = sandbox_root()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    with replay_lock(rt, root):
        reason = replay(args, begin, until, sample, manifest, data, rt, root)
    return 0 if reason in ('window_elapsed', 'sample_runs_finished') else 2


def configure(parser):
    parser.add_argument('live', type=Path, help='Read-only database capture')
    parser.add_argument('seed', type=Path, help='Seed folder under --data')
    parser.add_argument('day')
    parser.add_argument('out', type=Path, help='New output directory under --data')
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--begin', help='Replay start (HH:MM[:SS] KST)')
    selection.add_argument('--window', help='Select a named window from the day manifest')
    parser.add_argument('--until', help='Optional earlier deadline (HH:MM[:SS] KST)')
    parser.set_defaults(run=run)
