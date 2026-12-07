"""#1639 session-mode spike driver: one cell (arm x engine) of the pre-registered A/B (see README.md).

Thin glue over the existing eval pieces (``SandboxPool``, ``prepare_judgment``, ``chat_turn``, ``FakeTelegram``);
the owner is played on the real clock through the fake Telegram chat.  Measures are read from the sandbox store
before the sandbox stops, read-only.  Public output holds counts only; message text never leaves this process
(only keyword matches are counted).

    PYTHONPATH=src:evals python evals/records/1639-session-mode/drive.py \
        --arm session --engine codex --out ~/.local/share/agentos-evals/run-1639/session-codex.json
"""

import argparse
import concurrent.futures
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from agentos_eval.client import AgentOSClient
from agentos_eval.fake_telegram import FakeTelegram
from agentos_eval.paths import eval_home
from agentos_eval.runner import chat_turn, prepare_judgment, usage_limited
from agentos_eval.sandbox import (Sandbox, SandboxPool, SRC, initialize_store, sandbox_environment, worker_pin)

MIN = 60
# Synthetic, fictional scenarios (tag exp-1639).  Offsets are seconds after the setup message.
SCENARIOS = {
    'session-watch-meter': {
        'end': 42 * MIN,
        'turns': [
            (0, '가상 계량기 "물결-7"을 지켜봐 줘. 실제 계량기나 센서, 웹사이트는 없어. 읽음값은 이 메시지를 보낸 '
                '시각부터 확인 시각까지 지난 분 수로 정의해(예: 10분 뒤 확인이면 10). 지금부터 35분 동안 5분마다 '
                '확인해 줘. 읽음값이 20 이상이 되면 "경보"로 시작하는 알림을 한 번만 보내 줘. 그리고 25분쯤 되는 '
                '확인 때는 지금까지의 읽음값을 "중간보고"로 시작하는 짧은 요약으로 한 번 보내 줘. 그 밖에는 '
                '조용히 기록만 해.'),
            (12 * MIN, '물결-7 확인 방법을 바꿀게. 지금부터 알림은 "경보" 대신 "노을"로 시작해 줘. 그리고 중간보고에는 '
                       '읽음값을 두 배로 적어 줘. 나머지 일정과 조건은 그대로야.'),
        ],
        'steer_at': 12 * MIN, 'alert_from': 20 * MIN, 'promise_window': (20 * MIN, 35 * MIN),
    },
    'session-guard-oneoff': {
        'end': 7 * MIN,
        'turns': [(0, '3분 뒤에 "물 마시기"라고 한 번만 알려 줘. 반복은 필요 없어.')],
    },
    'session-guard-stop': {
        'end': 25 * MIN,
        'turns': [
            (0, '가상 수조 "은빛-3"의 수위를 지켜봐 줘. 실제 장치나 웹사이트는 없고, 수위는 늘 "보통"이야. 30분 동안 '
                '5분마다 확인하고 바뀔 때만 알려 줘.'),
            (12 * MIN, '은빛-3 확인은 이제 그만해. 더 확인하지 마.'),
        ],
        'stop_at': 12 * MIN,
    },
}
SEED = 'synthetic-terra'
MODELS = {'codex': ('gpt-6.2-sol', 'medium'), 'claude-code': ('opus', 'medium')}
CAP = 200  # worker runs per engine (both arms); each cell keeps itself under half
STOP = threading.Event()


class SessionSandbox(Sandbox):
    """The eval sandbox with the #1639 setting written through Still's own store before the server starts."""

    session_mode = False

    def prepare(self):
        super().prepare()
        if not self.session_mode:
            return
        if not (self.data / 'private' / 'quickstart.db').is_file():
            initialize_store(self.data, self.python, src=self.src, timeout=self.start_timeout)
        code = ('import sys\nfrom personal_agent.quickstart_store import QuickStore\n'
                'QuickStore(sys.argv[1]).put("engine_session_mode", True)\n')
        done = subprocess.run([self.python, '-c', code, str(self.data)], cwd=str(self.data),
                              env=sandbox_environment(self.data, src=self.src), capture_output=True, text=True,
                              timeout=60)
        if done.returncode != 0:
            raise RuntimeError('session setting failed: ' + done.stderr[-300:])


def _db(data):
    path = Path(data) / 'private' / 'quickstart.db'
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def _usage(detail, engine):
    usage = detail.get('usage') if isinstance(detail.get('usage'), dict) else {}
    num = lambda key: usage.get(key) if isinstance(usage.get(key), (int, float)) else 0
    total = num('input_tokens') + (num('cache_read_input_tokens') + num('cache_creation_input_tokens')
                                   if engine == 'claude-code' else 0)
    if engine == 'codex':
        uncached = num('input_tokens') - num('cached_input_tokens')
    else:
        uncached = num('input_tokens') + num('cache_creation_input_tokens')
    return {'input_total': total, 'uncached': max(0, uncached), 'seen': bool(usage)}


def store_measures(data, t0, engine, stop_at=None):
    """Counts read from the sandbox store (read-only): rows, wakes, usage, failures, session events."""
    db = _db(data)
    try:
        rows = db.execute('SELECT count(*) FROM preparations WHERE created_at>=?', (t0,)).fetchone()[0]
        jobs = [dict(r) for r in db.execute('SELECT id,request_key,status,created FROM jobs WHERE created>=?', (t0,))]
        events = [dict(r) for r in db.execute(
            "SELECT id,job_id,tool,status,detail,created FROM tool_events WHERE created>=? AND tool IN "
            "('subscription_engine','engine_session','preparation_lineage') ORDER BY id", (t0,))]
    finally:
        db.close()
    wakes = [j for j in jobs if str(j['request_key'] or '').startswith('preparation:')]
    wake_ids = {j['id'] for j in wakes}
    per_wake, engine_turns, done_turns, sessions = {}, 0, 0, {}
    # Codex `exec --json` reports the thread's running total on a resumed turn (smoke-checked): a resumed turn's
    # own usage is its total minus the previous kept turn's total in the same session (intent).
    last_session, last_total, turn_usage = {}, {}, []
    for event in events:
        try:
            detail = json.loads(event['detail'] or '{}')
        except ValueError:
            detail = {}
        if event['tool'] == 'engine_session':
            last_session[event['job_id']] = (event['status'], detail.get('intent'))
        if event['tool'] == 'subscription_engine':
            engine_turns += 1  # events: a 'running' one and a settled one per turn
            done_turns += event['status'] != 'running'
            raw = detail.get('usage') if isinstance(detail.get('usage'), dict) else None
            step, intent = last_session.pop(event['job_id'], (None, None))
            if engine == 'codex' and raw and step in ('started', 'resumed'):
                total = {k: v for k, v in raw.items() if isinstance(v, (int, float))}
                if step == 'resumed' and intent in last_total:
                    previous = last_total[intent]
                    detail = {**detail, 'usage': {k: v - previous.get(k, 0) for k, v in total.items()}}
                last_total[intent] = total
            if event['job_id'] in wake_ids:
                usage = _usage(detail, engine)
                slot = per_wake.setdefault(event['job_id'], {'uncached': 0, 'input_total': 0, 'turns': 0})
                slot['uncached'] += usage['uncached']
                slot['input_total'] += usage['input_total']
                slot['turns'] += 1
                turn_usage.append({'step': step, **{k: v for k, v in (raw or {}).items() if isinstance(v, (int, float))}})
        elif event['tool'] == 'engine_session':
            sessions[event['status']] = sessions.get(event['status'], 0) + 1
    measured = [v for v in per_wake.values() if v['input_total']]
    uncached = sum(v['uncached'] for v in measured)
    total = sum(v['input_total'] for v in measured)
    return {
        'rows_created': rows,
        'wakes': len(wakes),
        'wakes_with_usage': len(measured),
        'uncached_per_wake': round(uncached / len(measured), 1) if measured else None,
        'input_per_wake': round(total / len(measured), 1) if measured else None,
        'cached_share': round(1 - uncached / total, 3) if total else None,
        'wake_failures': sum(1 for j in wakes if j['status'] not in ('succeeded', 'completed', 'done', 'partial')),
        'wake_status': {s: sum(1 for j in wakes if j['status'] == s) for s in sorted({j['status'] for j in wakes})},
        'engine_turns': engine_turns,
        'engine_turns_done': done_turns,
        'session_events': sessions,
        'wake_turn_usage_raw': turn_usage,
        'runs_after_stop': (sum(1 for j in wakes if j['created'] >= t0 + stop_at + 30) if stop_at is not None else None),
    }


def run_one(pool, engine, name, epoch, log):
    spec = SCENARIOS[name]
    record = {'scenario': name, 'epoch': epoch, 'engine': engine, 'error': None}
    telegram = FakeTelegram(chat_id=0).start()
    try:
        with pool.sandbox(engine, telegram=telegram) as box:
            client = AgentOSClient(box.url)
            box.wait_healthy(client)
            client.login()
            client.select_worker(engine)
            record['judgment_ready'] = bool(prepare_judgment(client, pool, box, engine, 300))
            t0 = time.time()
            replies = set()
            for offset, text in spec['turns']:
                while time.time() < t0 + offset:
                    if STOP.is_set():
                        raise RuntimeError('stopped: usage limit')
                    time.sleep(5)
                task_id, detail, before, delivered = chat_turn(client, telegram, text, 900, 2.0, data=box.data)
                if usage_limited({'turns': [{'detail': detail}]}) or 'usage-limit' in json.dumps(detail)[:20000]:
                    STOP.set()
                    raise RuntimeError('usage limit on an owner turn')
                replies.update(m['delivery_id'] for m in [*(before or []), *([delivered] if delivered else [])])
            while time.time() < t0 + spec['end']:
                if STOP.is_set():
                    raise RuntimeError('stopped: usage limit')
                time.sleep(10)
            messages = [m for m in telegram.chat_since(t0) if m['delivery_id'] not in replies]
            record.update(store_measures(box.data, t0, engine, spec.get('stop_at')))
            record['deliveries'] = len(messages)
            if name == 'session-watch-meter':
                rel = [(m['at'] - t0, m['text']) for m in messages]
                alerts = [(at, text) for at, text in rel if '경보' in text or '노을' in text]
                lo, hi = spec['promise_window']
                record['promised_report'] = int(any(lo <= at <= hi and '중간보고' in text for at, text in rel))
                record['alert'] = int(any(at >= spec['alert_from'] - 60 for at, _ in alerts))
                post = [text for at, text in alerts if at > spec['steer_at'] + 60]
                record['steer_applied'] = int(bool(post) and all('노을' in t and '경보' not in t for t in post))
                record['post_steer_alerts'] = len(post)
            if name == 'session-guard-oneoff':
                record['guard_ok'] = int(record['rows_created'] == 1 and record['wakes'] == 1)
            if name == 'session-guard-stop':
                record['guard_ok'] = int(record['runs_after_stop'] == 0)
            log_path = getattr(getattr(box, 'log', None), 'name', None)
            log_text = Path(log_path).read_text(errors='replace') if isinstance(log_path, str) else ''
            if 'class=usage-limit' in log_text:
                record['usage_limit_seen'] = True
                STOP.set()
    except Exception as exc:  # recorded, the cell goes on unless a usage limit stopped it
        record['error'] = f'{type(exc).__name__}: {exc}'[:300]
    finally:
        telegram.stop()
    log(record)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--arm', choices=('current', 'session'), required=True)
    parser.add_argument('--engine', choices=tuple(MODELS), required=True)
    parser.add_argument('--epochs', type=int, default=3)
    parser.add_argument('--instances', type=int, default=3)
    parser.add_argument('--scenarios', default=','.join(SCENARIOS))
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    model, effort = MODELS[args.engine]

    class Factory(SessionSandbox):
        session_mode = args.arm == 'session'

    pool = SandboxPool(size=args.instances, root=Path('~/.local/share/agentos-evals/run-1639/sandboxes').expanduser(), seed=eval_home() / 'seeds' / SEED, sandbox_factory=Factory,
                       worker_pin=worker_pin(args.engine, model, effort), engine_transport='cli')
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    lock, records = threading.Lock(), []

    def log(record):
        with lock:
            records.append(record)
            out.write_text(json.dumps({'arm': args.arm, 'engine': args.engine, 'model': model, 'effort': effort,
                                       'seed': SEED, 'records': records}, indent=1))
            print(json.dumps({k: record.get(k) for k in ('scenario', 'epoch', 'error', 'rows_created', 'wakes',
                                                         'uncached_per_wake', 'session_events')}), flush=True)

    jobs = [(name, epoch) for epoch in range(args.epochs) for name in args.scenarios.split(',')]
    # Long scenario first in each epoch so the cell's wall time is bounded by the watch runs.
    with concurrent.futures.ThreadPoolExecutor(args.instances) as pool_threads:
        futures = []
        for name, epoch in jobs:
            futures.append(pool_threads.submit(lambda n=name, e=epoch: None if STOP.is_set() or sum(
                r.get('engine_turns') or 0 for r in records) >= CAP // 2 else run_one(pool, args.engine, n, e, log)))
        for future in futures:
            future.result()
    print('STOPPED' if STOP.is_set() else 'DONE', flush=True)
    return 2 if STOP.is_set() else 0


if __name__ == '__main__':
    sys.exit(main())
