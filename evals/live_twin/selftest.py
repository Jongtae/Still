"""Offline checks for a recorded day, including TLS over a socket pair."""
from contextlib import closing
from datetime import datetime
import fcntl
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import select
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time

from .config import CHECKOUT, HERE, KST, WINDOW, data_dir, inside, kst, load_day, readonly
from .profiles import load_profile
from .replay import owner_inputs, prepare_runtime
from .sample_windows import relevant_runs, scheduled_runs
from .sim.server import Broker, handle, session_open


def test_broker(root, profile, record, certs, at):
    assert record.endpoints and record.balance
    broker = Broker(profile, profile.Ledger(record, root / 'state.json'), root / 'broker.jsonl')
    before = datetime.fromtimestamp(at, KST)
    balance = next(route for route in profile.ENDPOINTS if route.kind == 'balance')
    status, data = broker.request(balance.method, balance.path, {}, {}, '', 'test', before)
    assert status == 200 and data['rt_cd'] == '0'
    for intervals in profile.SESSIONS.values():
        for opens, closes in intervals:
            assert session_open(intervals, before.replace(hour=int(opens[:2]), minute=int(opens[2:4]), second=0))
            if not any(start == closes for start, _ in intervals):
                assert not session_open(intervals, before.replace(hour=int(closes[:2]), minute=int(closes[2:4]), second=0))
    print(f'Broker balance and market hours passed with {len(record.endpoints)} recorded request categories')

    offset = root / 'offset'
    offset.write_text(str(before.timestamp() - time.time()))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(certs / 'server.pem', certs / 'server.key')
    server_socket, client_socket = socket.socketpair()
    errors = []

    def serve():
        try:
            with server_context.wrap_socket(server_socket, server_side=True) as conn:
                handle(broker, offset)(conn, ('127.0.0.1', 0), None)
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    context = ssl.create_default_context(cafile=certs / 'ca.pem')
    with client_socket, context.wrap_socket(client_socket, server_hostname=profile.HOST) as tls:
        conn = HTTPSConnection(profile.HOST, context=context)
        conn.sock = tls
        conn.request(balance.method, balance.path)
        response = conn.getresponse()
        assert response.status == 200 and json.load(response)['rt_cd'] == '0'
    worker.join(timeout=5)
    assert not errors and not worker.is_alive(), errors
    print('Local CA, broker hostname and HTTPS balance request passed over a socket pair')


def test_clock(root, start):
    root.mkdir()
    clock = root / 'clock.json'
    clock.write_text(json.dumps({'start': start}))
    source = 'from evals.live_twin.boot import twin_boot\nimport sys,time\nfor line in sys.stdin:\n print(time.time(),flush=True)'
    env = {**os.environ, 'TWIN_DIR': str(root), 'TWIN_RT': str(root),
           'TWIN_MODE': 'server', 'PYTHONPATH': os.pathsep.join((str(CHECKOUT), str(CHECKOUT / 'src')))}
    owner = subprocess.Popen([sys.executable, '-c', source], env=env, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    follower = None

    def now(process):
        process.stdin.write('\n')
        process.stdin.flush()
        return float(process.stdout.readline())

    try:
        assert abs(now(owner) - start) < 2
        with (root / 'owner.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError('clock owner did not hold the lock')
        follower = subprocess.Popen([sys.executable, '-c', source], env=env, text=True,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert abs(now(follower) - start) < 2
        target = start + 300
        (root / 'jump.tmp').write_text(str(target))
        (root / 'jump.tmp').replace(root / 'jump')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (root / 'jump').exists():
            time.sleep(0.05)
        time.sleep(0.6)
        assert abs(now(owner) - target) < 2 and abs(now(follower) - target) < 2
        prepare_runtime(root)
        code_time = subprocess.check_output(
            [sys.executable, '-I', '-S', str(root / 'twin_launch.py'), '-c', 'import time; print(time.time())'],
            env=env, text=True, timeout=5,
        )
        assert abs(float(code_time) - target) < 5
    finally:
        for process in (owner, follower):
            if process:
                process.terminate()
                process.wait(timeout=5)
    with (root / 'owner.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print('Clock ownership, follower, isolated Python, forward jump and lock release passed')


def test_preload(profile):
    subprocess.run(['node', '-e', """
const assert = require('node:assert/strict')
const tls = require('node:tls')
const https = require('node:https')
const dns = require('node:dns')
tls.connect = options => options
https.request = options => options
dns.lookup = () => { throw new Error('unexpected DNS resolution') }
require(process.argv[1])
const host = process.argv[2]
assert.deepEqual(tls.connect({host, servername: host, port: 9443}), {
  host: '127.0.0.1', servername: host, port: 12345, lookup: undefined
})
assert.equal(tls.connect({host: '8.8.4.4', port: 9443}).host, '127.0.0.1')
assert.equal(https.request({hostname: host}).headers['X-Twin-Work'], 'selftest')
dns.lookup(host, {all: true}, (err, records) => {
  assert.equal(err, null)
  assert.deepEqual(records, [{address: '8.8.4.4', family: 4}])
})
""", str(HERE / 'preload.cjs'), profile.HOST], check=True, env={
        **os.environ, 'TWIN_REDIRECT_SUFFIX': profile.SUFFIX, 'TWIN_REDIRECT_PORT': '12345',
        'TWIN_WORK_ID': 'selftest',
    })
    print('Node preload redirected the broker host and tagged its request with no DNS lookup')


def test_seed_and_slot(seed, root, live_path, day, start, sample, operations, profile):
    root.mkdir()
    target = root / 'store'
    shutil.copytree(seed / 'private', target / 'private')
    with closing(readonly(live_path, capture=True)) as live, closing(
        sqlite3.connect(target / 'private' / 'quickstart.db')
    ) as db:
        assert all(db.execute(f'SELECT count(*) FROM {table} WHERE {column}>=?', (start,)).fetchone()[0] == 0
                   for table, column in [('jobs', 'created'), ('owner_roots', 'created_at'),
                                         ('line_decisions', 'made_at'), ('tool_events', 'created')])
        if sample.get('row_ids'):
            runs = relevant_runs(scheduled_runs(live, start, start + WINDOW), start, sample)
            if runs:
                due, state = db.execute('SELECT due_at,state FROM preparations WHERE id=?', (runs[0][3],)).fetchone()
                assert (due, state) == (runs[0][1], 'scheduled')
        assert db.execute("SELECT count(*) FROM owner_roots WHERE revoked_at>=?", (start,)).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM config WHERE key IN ('ai_connections','ai_mcp_servers','api_keys')").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM config WHERE key IN ('slack','imessage','telegram') "
                          "AND json_extract(value,'$.enabled')=1").fetchone()[0] == 0
        assert all(start <= item[0] < start + WINDOW for item in owner_inputs(live_path, day, start, start + WINDOW, operations))
    child = '''
import sys
from personal_agent.quickstart_store import QuickStore
from personal_agent.api_requests import SLOTS_KEY
from personal_agent.api_credentials import ApiCredentials
from evals.live_twin.boot.twin_boot import save_fake_slot
from evals.live_twin.profiles import load_profile
profile = load_profile(sys.argv[2])
store = QuickStore(sys.argv[1])
old = store.config(SLOTS_KEY)[profile.SLOT]
save_fake_slot(store, profile)
new = store.config(SLOTS_KEY)[profile.SLOT]
assert all(old.get(key) == new.get(key) for key in ('hosts','fields','reads','ledger_reads','order_fields','money'))
assert new['credential_ref'] != old['credential_ref']
assert set(ApiCredentials(store).read(profile.SLOT, new)) == {f['name'] for f in old['fields']}
'''
    subprocess.run([sys.executable, '-c', child, str(target), profile.NAME], check=True, env={
        **os.environ, 'TWIN_MODE': 'keys', 'TWIN_DIR': str(root), 'TWIN_RT': str(root), 'PYTHONPATH': os.pathsep.join((str(CHECKOUT), str(CHECKOUT / 'src')))
    })
    print('Seed cutoff, restored due time, disabled connectors and encrypted fake broker slot passed')


def test_skill_catalogues(root, live_path, data_dir_path, day, catalogues):
    from personal_agent.quickstart_store import QuickStore
    from personal_agent.skills import SkillLibrary

    def offline(*args, **kwargs):
        raise AssertionError('skill catalogue tried to use the network')

    with closing(readonly(live_path, capture=True)) as live:
        for index, check in enumerate(catalogues):
            sample = f'catalogue-{index}'
            seed = inside(data_dir_path, check['seed'])
            cutoff = check['at']
            start = kst(day, cutoff)
            assert json.loads((seed / 'SEED.json').read_text())['start'] == start
            # Compare independently with the closest recorded catalogue on each
            # available side of the cutoff. S0 has no earlier capture that day.
            observations = []
            for op, order in [('<', 'DESC'), ('>=', 'ASC')]:
                row = live.execute(f"""
                    SELECT json_extract(record,'$.skills') FROM turn_provenance
                    WHERE created {op} ? AND created >= ? AND created < ?
                      AND json_type(record,'$.skills')='array'
                    ORDER BY created {order} LIMIT 1
                """, (start, kst(day, '00:00:00'), kst(day, '23:59:59') + 1)).fetchone()
                if row:
                    observations.append(json.loads(row[0]))
            assert observations, f'{sample} has no recorded catalogue'

            target = root / sample
            (target / 'private').mkdir(parents=True)
            shutil.copy2(seed / 'private' / 'quickstart.db', target / 'private' / 'quickstart.db')
            shutil.copytree(seed / 'plugins', target / 'plugins')
            library = SkillLibrary(QuickStore(target), transport=offline)
            binding = library.binding()
            assert binding is not None
            refs = binding.refs()
            assert all(refs == expected for expected in observations), f'{sample} skill refs differ from live'
            for entry in binding.entries.values():
                if not entry.get('reference'):
                    library.read(entry, 'SKILL.md', 0)  # Verify pinned content, including resources.
            installed = [entry['skill'] for entry in binding.entries.values() if not entry.get('reference')]
            print(f'{sample} {cutoff} KST: {len(refs)} skill refs match {len(observations)} live observations; '
                  f'{len(installed)} pinned skill trees verified')
    return target, refs


def test_bridge_clock(root, data, refs, skills, at):
    from .boot import twin_boot
    from unittest.mock import patch
    from personal_agent.agent_runtime import WorkLedger
    from personal_agent.bounded_execution import BoundedExecutionAdapter
    from personal_agent import bounded_execution
    from personal_agent.quickstart_store import QuickStore

    root.mkdir()
    run = root / 'worker'
    run.mkdir()
    start = min(at, time.time() - 3600)
    (root / 'clock.json').write_text(json.dumps({'start': start}))
    (root / 'offset').write_text(str(start - time.time()))
    store = QuickStore(data)
    job = 'selftest-skill-clock'
    with store.db() as db:
        db.execute("DELETE FROM config WHERE key='api_slots'")
        db.execute("INSERT INTO jobs(id,status,created) VALUES (?,'running',?)", (job, start))
    ledger = WorkLedger(store, job, wall=lambda: start, fresh=True)
    assert ledger.remaining() > 0
    requested = set(skills)
    skills = [name for ref in refs if (name := ref.partition('@')[0]) in requested
              or name.partition('/')[0] in requested]
    assert len(skills) == len(requested)
    bridge = {'command': sys.executable, 'args': [
        '-m', 'personal_agent.mcp_bridge', '--data', str(data), '--job', job,
        f'--turn-deadline={ledger.deadline}', *[f'--skill={ref}' for ref in refs],
    ]}
    config = run / 'agentos-mcp.json'
    config.write_text(json.dumps({'mcpServers': {'agentos': bridge}}))
    with patch.multiple(twin_boot, TWIN_DIR=root, RT=root), patch.object(
        BoundedExecutionAdapter, 'environment', BoundedExecutionAdapter.environment
    ):
        twin_boot._bridge_clock(bounded_execution)
        env = BoundedExecutionAdapter(runtime_root=root).environment('selftest', '', run)
    env['PYTHONPATH'] = str(Path(env['PYTHONPATH']).resolve())
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    wrapped = json.loads(config.read_text())['mcpServers']['agentos']
    assert wrapped['command'] == sys.executable and wrapped['args'][0] == str(HERE / 'boot' / 'bridge.py')

    def call(spec, selected):
        command = [spec['command'], *spec['args']]
        with subprocess.Popen(command, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            replies = []
            for i, skill in enumerate(selected, 1):
                request = {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call',
                           'params': {'name': 'skill_load', 'arguments': {'skill': skill}}}
                proc.stdin.write(json.dumps(request) + '\n')
                proc.stdin.flush()
                if not select.select([proc.stdout], [], [], 10)[0]:
                    proc.stdin.close()  # Let the bridge exit normally on EOF.
                    raise AssertionError('skill_load timed out on stdio')
                replies.append(json.loads(proc.stdout.readline()))
            proc.stdin.close()
        assert proc.returncode == 0
        return replies

    bare = call(bridge, skills[:1])[0]
    assert bare['result']['isError']
    loaded = call(wrapped, skills)
    assert all('result' in reply and not reply['result'].get('isError') for reply in loaded)
    with store.db() as db:
        events = db.execute("""
            SELECT status, created, json_extract(detail,'$.code'), json_extract(detail,'$.evidence.skill')
            FROM tool_events WHERE job_id=? AND tool='skill_load' AND status IN ('failed','succeeded')
            ORDER BY id
        """, (job,)).fetchall()
    assert [(status, code, skill) for status, _, code, skill in events] == [
        ('failed', 'deadline_exceeded', None), *[('succeeded', None, skill) for skill in skills],
    ]
    assert all(start <= event['created'] < start + 30 for event in events[1:])
    print('Stdio MCP bridge reproduced the wall-clock deadline and loaded the recorded skills on the twin clock')


def run(args):
    data = data_dir(args.data)
    manifest = load_day(data, args.day)
    profile = load_profile(manifest['profile'])
    spec = manifest.get('selftest', {})
    sample = manifest.get('windows', {}).get(spec.get('window'), {})
    live = args.live.expanduser().resolve()
    with tempfile.TemporaryDirectory(prefix='twin-selftest-', dir=data) as folder:
        root = Path(folder)
        if not args.skills_only:
            seed = inside(data, args.seed)
            start = json.loads((seed / 'SEED.json').read_text())['start']
            test_broker(root, profile, profile.load_record(live, args.day, manifest, data, cutoff=start),
                        inside(data, manifest.get('certs', 'certs')), start)
            test_preload(profile)
            test_clock(root / 'clock-test', start)
            test_seed_and_slot(seed, root / 'slot-test', live, args.day, start, sample,
                               manifest.get('operations', []), profile)
        if catalogues := spec.get('catalogues'):
            store, refs = test_skill_catalogues(root, live, data, args.day, catalogues)
            if skills := spec.get('bridge_skills'):
                test_bridge_clock(root / 'bridge-test', store, refs, skills, kst(args.day, catalogues[-1]['at']))
        elif args.skills_only:
            raise ValueError('the day manifest has no skill catalogue checks')


def configure(parser):
    parser.add_argument('day')
    parser.add_argument('live', type=Path, help='Read-only database capture')
    parser.add_argument('seed', type=Path, help='Seed folder under --data')
    parser.add_argument('--skills-only', action='store_true', help='Run only catalogue and stdio bridge checks')
    parser.set_defaults(run=run)
