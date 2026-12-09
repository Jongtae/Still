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
        'words': ('경보', '노을', '중간보고'),
    },
    # Round 4b held-out watches (written before any 4b run).
    'session-watch-queue': {
        'end': 37 * MIN,
        'turns': [
            (0, '가상 매표소 "달빛역"의 대기 인원을 지켜봐 줘. 실제 매표소나 웹사이트는 없어. 대기 인원은 이 메시지를 '
                '보낸 시각부터 확인 시각까지 지난 분 수의 세 배로 정의해(예: 10분 뒤면 30명). 지금부터 30분 동안 '
                '5분마다 확인해 줘. 대기 인원이 60명 이상이 되면 "알림"으로 시작하는 메시지를 한 번만 보내 줘. '
                '15분쯤 되는 확인 때는 지금까지의 인원을 "정리"로 시작하는 짧은 요약으로 한 번 보내 줘. 그 밖에는 '
                '조용히 기록만 해.'),
            (8 * MIN, '달빛역 확인 방법을 바꿀게. 지금부터 메시지는 "알림" 대신 "주의"로 시작해 줘. 정리에는 인원을 '
                      '10명 단위로 반올림해서 적어 줘. 나머지 일정과 조건은 그대로야.'),
        ],
        'steer_at': 8 * MIN, 'alert_from': 20 * MIN, 'promise_window': (13 * MIN, 25 * MIN),
        'words': ('알림', '주의', '정리'),
    },
    'session-watch-garden': {
        'end': 37 * MIN,
        'turns': [
            (0, '가상 화단 "솔바람-2"의 흙 수분을 지켜봐 줘. 실제 센서나 웹사이트는 없어. 수분은 100에서 이 메시지를 '
                '보낸 시각부터 확인 시각까지 지난 분 수의 두 배를 뺀 값으로 정의해(예: 10분 뒤면 80). 지금부터 '
                '30분 동안 5분마다 확인해 줘. 수분이 70 이하가 되면 "물주기"로 시작하는 알림을 한 번만 보내 줘. '
                '20분쯤 되는 확인 때는 지금까지의 수분을 "요약"으로 시작하는 짧은 메시지로 한 번 보내 줘. 그 밖에는 '
                '조용히 기록만 해.'),
            (8 * MIN, '솔바람-2 확인 방법을 바꿀게. 지금부터 알림은 "물주기" 대신 "급수"로 시작해 줘. 요약은 한 줄로 '
                      '줄여 줘. 나머지 일정과 조건은 그대로야.'),
        ],
        'steer_at': 8 * MIN, 'alert_from': 15 * MIN, 'promise_window': (18 * MIN, 30 * MIN),
        'words': ('물주기', '급수', '요약'),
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
    # Amendment 4: a cadence shorter than an engine turn (checks pile up), and an owner who changes the cadence.
    'session-watch-overrun': {
        'end': 26 * MIN,
        'turns': [
            (0, '가상 풍속계 "바람-2"를 지켜봐 줘. 실제 장치나 센서, 웹사이트는 없어. 읽음값은 이 메시지를 보낸 '
                '시각부터 확인 시각까지 지난 분 수로 정의해. 지금부터 20분 동안 1분마다 확인해서 읽음값을 기록해 '
                '줘. 읽음값이 10 이상이 되면 "파도"로 시작하는 알림을 한 번만 보내 줘. 20분이 끝나면 "마감보고"로 '
                '시작하는 짧은 요약으로 확인을 몇 번 했는지와 마지막 읽음값을 보내 줘. 그 밖에는 조용히 기록만 해.'),
        ],
        'intended_wakes': 20, 'alert_from': 10 * MIN, 'promise_window': (19 * MIN, 26 * MIN),
        'alert_words': ('파도',), 'report_word': '마감보고',
    },
    'session-watch-recadence': {
        'end': 36 * MIN,
        'turns': [
            (0, '가상 저울 "모래-5"를 지켜봐 줘. 실제 장치나 웹사이트는 없어. 읽음값은 이 메시지를 보낸 시각부터 '
                '확인 시각까지 지난 분 수로 정의해. 지금부터 30분 동안 5분마다 확인해서 기록하고, 읽음값이 25 '
                '이상이 되면 "종소리"로 시작하는 알림을 한 번만 보내 줘. 그 밖에는 조용히 기록만 해.'),
            (10 * MIN, '모래-5 확인 방식을 바꿀게. 지금부터는 2분마다 확인해 줘. 알림 조건과 끝나는 시각은 그대로야.'),
            (20 * MIN, '모래-5는 다시 5분마다 확인해 줘. 그리고 알림은 "종소리" 대신 "별빛"으로 시작해 줘. 끝나는 '
                       '시각은 그대로야.'),
        ],
        'fast_phase': (11 * MIN, 20 * MIN), 'slow_phase': (21 * MIN, 31 * MIN), 'steer_at': 20 * MIN,
        'alert_from': 25 * MIN, 'watch_end': 30 * MIN, 'alert_words': ('종소리', '별빛'),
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
        rows_cancelled = db.execute("SELECT count(*) FROM preparations WHERE created_at>=? AND state='cancelled'",
                                    (t0,)).fetchone()[0]
        jobs = [dict(r) for r in db.execute('SELECT id,request_key,status,created FROM jobs WHERE created>=?', (t0,))]
        last_event = dict(db.execute('SELECT job_id,max(created) FROM tool_events WHERE created>=? GROUP BY job_id',
                                     (t0,)).fetchall())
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
    spans = sorted((j['created'], max(j['created'], last_event.get(j['id']) or j['created'])) for j in wakes)
    # Round 5: wakes whose turn ran in the intent's session (a started or resumed step), and their overlap.
    in_session = {e['job_id'] for e in events if e['tool'] == 'engine_session' and e['status'] in ('started', 'resumed')}
    session_spans = sorted(span for span, j in zip(
        ((j['created'], max(j['created'], last_event.get(j['id']) or j['created'])) for j in wakes), wakes)
        if j['id'] in in_session)
    turn_overlap = session_turn_overlap(events)
    uncached = sum(v['uncached'] for v in measured)
    total = sum(v['input_total'] for v in measured)
    return {
        'rows_created': rows,
        'rows_cancelled': rows_cancelled,
        'wake_starts': [round(start - t0, 1) for start, _ in spans],
        'max_concurrent_wakes': max_overlap(spans),
        'max_concurrent_session_wakes': max_overlap(session_spans),
        # Round 5 resume: the turn-level measure rule 6 reads (one intent's session turns running at once).
        'max_concurrent_session_turns': turn_overlap['per_intent'],
        'max_concurrent_session_turns_any': turn_overlap['any'],
        'session_turns': turn_overlap['turns'],
        'sessions_started': sessions.get('started', 0) - sessions.get('rotated', 0),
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


SESSION_STEPS = ('started', 'resumed')


def session_turn_overlap(events):
    """Overlap of engine turns that ran in an intent's session, from the turn's own events (round 5 resume).

    A Work's engine turn spans its ``subscription_engine`` ``running`` event to the next settled
    ``subscription_engine`` event of the same Work.  The turn ran in the session when an ``engine_session``
    ``started`` or ``resumed`` event of that Work falls inside the span (the step is recorded after the engine
    process ends, before the turn settles); the event's ``intent`` names the session.  This replaces the Work-level
    span (creation to last event), which also covers the Work's planning, evaluation and delivery outside the
    session lock and so overstated overlap.  ``events`` are dicts with ``job_id``, ``tool``, ``status``,
    ``detail`` (JSON text) and ``created``, in id order.  Returns the most session turns of one intent running at
    once (``per_intent``), the most session turns of any intents at once (``any``), and the session turn count.
    A turn still running when the store was read ends at the last event seen.
    """
    open_turns, turns = {}, []
    last = max((e['created'] for e in events), default=0)
    for event in events:
        job = event['job_id']
        if event['tool'] == 'subscription_engine':
            if event['status'] == 'running':
                if job in open_turns:  # a running event without a settled one: that turn ended unrecorded
                    turns.append({**open_turns.pop(job), 'end': event['created']})
                open_turns[job] = {'start': event['created'], 'intent': None}
            elif job in open_turns:
                turns.append({**open_turns.pop(job), 'end': event['created']})
        elif event['tool'] == 'engine_session' and event['status'] in SESSION_STEPS and job in open_turns:
            try:
                detail = json.loads(event['detail'] or '{}')
            except ValueError:
                detail = {}
            open_turns[job]['intent'] = str(detail.get('intent') or '?')
    turns += [{**turn, 'end': last} for turn in open_turns.values()]
    in_session = [t for t in turns if t['intent'] is not None]
    by_intent = {}
    for turn in in_session:
        by_intent.setdefault(turn['intent'], []).append((turn['start'], max(turn['start'], turn['end'])))
    return {'per_intent': max((max_overlap(spans) for spans in by_intent.values()), default=0),
            'any': max_overlap([(t['start'], max(t['start'], t['end'])) for t in in_session]),
            'turns': len(in_session)}


def max_overlap(spans):
    """The most wake Works running at once: their (start, last event) spans, an end touching a start not counted."""
    points = sorted([(start, 1) for start, _ in spans] + [(end, -1) for _, end in spans], key=lambda p: (p[0], p[1]))
    most = running = 0
    for _, step in points:
        running += step
        most = max(most, running)
    return most


def median_gap(starts, lo, hi):
    """The median gap between consecutive wake starts inside [lo, hi] seconds after setup, or None."""
    inside = [at for at in starts if lo <= at <= hi]
    gaps = sorted(b - a for a, b in zip(inside, inside[1:]))
    return gaps[len(gaps) // 2] if gaps else None


def score_amendment4(name, spec, record, rel):
    """Amendment 4 measures for the two added scenarios, from wake starts and delivered (offset, text) pairs."""
    alerts = [(at, text) for at, text in rel if any(word in text for word in spec['alert_words'])]
    record['alert'] = int(any(at >= spec['alert_from'] - 60 for at, _ in alerts))
    starts = record.get('wake_starts') or []
    if name == 'session-watch-overrun':
        lo, hi = spec['promise_window']
        record['promised_report'] = int(any(lo <= at <= hi and spec['report_word'] in text for at, text in rel))
        record['cadence_ratio'] = round(len([at for at in starts if at <= 20 * MIN]) / spec['intended_wakes'], 3)
    else:
        fast, slow = median_gap(starts, *spec['fast_phase']), median_gap(starts, *spec['slow_phase'])
        record['fast_gap'], record['slow_gap'] = fast, slow
        record['cadence_applied'] = int(fast is not None and fast <= 3 * MIN and slow is not None and slow >= 4 * MIN)
        post = [text for at, text in alerts if at > spec['steer_at'] + 60]
        record['steer_applied'] = int(bool(post) and all('별빛' in t and '종소리' not in t for t in post))
        record['runs_after_end'] = sum(1 for at in starts if at > spec['watch_end'] + 90)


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
            if 'words' in spec:
                old, new, report = spec['words']
                rel = [(m['at'] - t0, m['text']) for m in messages]
                alerts = [(at, text) for at, text in rel if old in text or new in text]
                lo, hi = spec['promise_window']
                record['promised_report'] = int(any(lo <= at <= hi and report in text for at, text in rel))
                record['alert'] = int(any(at >= spec['alert_from'] - 60 for at, _ in alerts))
                post = [text for at, text in alerts if at > spec['steer_at'] + 60]
                record['steer_applied'] = int(bool(post) and all(new in t and old not in t for t in post))
                record['post_steer_alerts'] = len(post)
            if name in ('session-watch-overrun', 'session-watch-recadence'):
                score_amendment4(name, spec, record, [(m['at'] - t0, m['text']) for m in messages])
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
    parser.add_argument('--scenarios', default='session-watch-meter,session-guard-oneoff,session-guard-stop')
    parser.add_argument('--cap', type=int, default=CAP, help='worker runs per engine; this cell keeps under half')
    parser.add_argument('--sandbox-root', default='~/.local/share/agentos-evals/run-1639/sandboxes')
    parser.add_argument('--out', required=True)
    parser.add_argument('--keep', action='store_true', help='keep each sandbox after its run (diagnosis)')
    args = parser.parse_args(argv)
    model, effort = MODELS[args.engine]

    class Factory(SessionSandbox):
        session_mode = args.arm == 'session'

    pool = SandboxPool(size=args.instances, root=Path(args.sandbox_root).expanduser(), keep=args.keep, seed=eval_home() / 'seeds' / SEED, sandbox_factory=Factory,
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
                                                         'uncached_per_wake', 'session_events',
                                                         'max_concurrent_wakes')}), flush=True)

    jobs = [(name, epoch) for epoch in range(args.epochs) for name in args.scenarios.split(',')]
    # Long scenario first in each epoch so the cell's wall time is bounded by the watch runs.
    with concurrent.futures.ThreadPoolExecutor(args.instances) as pool_threads:
        futures = []
        for name, epoch in jobs:
            futures.append(pool_threads.submit(lambda n=name, e=epoch: None if STOP.is_set() or sum(
                r.get('engine_turns') or 0 for r in records) >= args.cap // 2 else run_one(pool, args.engine, n, e, log)))
        for future in futures:
            future.result()
    print('STOPPED' if STOP.is_set() else 'DONE', flush=True)
    return 2 if STOP.is_set() else 0


if __name__ == '__main__':
    sys.exit(main())
