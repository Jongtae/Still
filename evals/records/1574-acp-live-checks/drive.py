"""#1574: one sandbox Work over ACP, driven through the sandbox's own HTTP API and Bot API stand-in.

Cases (one worker each):

* ``cancel``: the owner's message through the paired chat; once the worker's ACP turn is running, the owner
  presses Stop on the draft (Telegram's ``stopped_message_generation``, the product's only owner Stop);
* ``signed-out``: the same message with no login: Claude Code from a seed copy whose stored token was removed,
  Codex with an empty ``CODEX_HOME`` (no ``auth.json``), or ``--codex-login invalid`` (a login file that is
  present but carries no usable login, so Still's own file check passes and the adapter decides);
* ``model``: a short question with the worker model pinned (``--model``), through Still's own Main AI setting.

Prints one JSON record: the Work's status and its ``subscription_engine`` rows (whitelisted keys only), the
Bot API calls the owner saw (counts and Still's texts), and process counts under the sandbox folder (counts
only, never a listing).  Never prints a secret: the token is removed from a copy without being read out.
Run from the repository root with the eval venv; the sandbox is kept for inspection.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'evals'))

from agentos_eval.client import AgentOSClient  # noqa: E402
from agentos_eval.fake_telegram import FakeTelegram  # noqa: E402
from agentos_eval.paths import eval_home  # noqa: E402
from agentos_eval.sandbox import Sandbox, worker_pin  # noqa: E402

RESEARCH = '이번 주말에 부산 가는데 해운대 근처 1박 숙소 세 군데만 가격이랑 후기 비교해줘.'
SHORT = '웹에서 오늘 서울 날씨를 찾아보고 출처와 함께 한 줄로 알려줘.'
#: Keys of a ``subscription_engine`` tool event's detail that this record keeps.
DETAIL_KEYS = ('engine', 'transport', 'failure_class', 'reason', 'exit_code', 'reported_model', 'model',
               'requested_model', 'effort', 'delivery', 'duration_ms', 'http_status', 'fallback', 'launch',
               'stream_tail', 'interrupted', 'stopped')


def seed_without_token(seed, root):
    """A copy of ``seed`` whose stored Claude Code token is gone (the value is never read out)."""
    copy = Path(tempfile.mkdtemp(prefix='seed-signed-out-', dir=root))
    shutil.rmtree(copy)
    shutil.copytree(seed, copy)
    secrets = copy / 'private' / 'connections.json'
    values = json.loads(secrets.read_text(encoding='utf-8'))
    removed = values.pop('claude_code_token', None) is not None
    secrets.write_text(json.dumps(values), encoding='utf-8')
    secrets.chmod(0o600)
    return copy, removed


def processes(path):
    """How many processes have ``path`` in their command line (count only)."""
    found = subprocess.run(['pgrep', '-f', str(path)], capture_output=True, text=True)
    return len([line for line in found.stdout.split() if line.strip()])


def engine_rows(data, work_id):
    path = Path(data) / 'private' / 'quickstart.db'
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute('SELECT tool,status,detail,created FROM tool_events WHERE job_id=? ORDER BY id',
                          (work_id,)).fetchall()
        jobs = db.execute('SELECT id,status,related_job_id FROM jobs ORDER BY created').fetchall()
        found = db.execute('SELECT record FROM turn_provenance WHERE job_id=?', (work_id,)).fetchone()
    try:
        provenance = json.loads(found['record']) if found else {}
    except ValueError:
        provenance = {}
    provenance = {key: provenance[key] for key in ('engine', 'transport', 'transport_fallback', 'requested_model',
                                                     'requested_effort', 'reported_model', 'failure_class', 'delivery')
                  if key in provenance}
    tools, engine = [], []
    for row in rows:
        tools.append((row['tool'], row['status']))
        if row['tool'] != 'subscription_engine':
            continue
        try:
            detail = json.loads(row['detail'] or '{}')
        except ValueError:
            detail = {}
        kept = {key: detail[key] for key in DETAIL_KEYS if key in detail} if isinstance(detail, dict) else {}
        if isinstance(detail, dict):
            for key in ('error', 'message'):
                if isinstance(detail.get(key), str):
                    kept[key] = detail[key][:300]
        engine.append({'status': row['status'], **kept})
    return tools, engine, [dict(job) for job in jobs], provenance


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', choices=('codex', 'claude-code'), required=True)
    parser.add_argument('--case', choices=('cancel', 'signed-out', 'model'), required=True)
    parser.add_argument('--model', default='')
    parser.add_argument('--effort', default='')
    parser.add_argument('--codex-login', choices=('missing', 'invalid'), default='missing')
    parser.add_argument('--drop-login-after-connect', action='store_true',
                        help='signed-out: connect the worker with a login, then remove it before the message')
    parser.add_argument('--stop-after', type=float, default=45.0, help='seconds of running ACP turn before Stop')
    parser.add_argument('--seed', default=str(eval_home() / 'seeds' / 'synthetic-terra'))
    parser.add_argument('--wait', type=float, default=900.0)
    args = parser.parse_args()

    root = eval_home() / 'sandboxes-1574'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    seed, notes = Path(args.seed), {}
    if args.case == 'signed-out' and args.worker == 'claude-code' and not args.drop_login_after_connect:
        seed, notes['token_removed'] = seed_without_token(seed, root)
    if args.case == 'signed-out' and args.worker == 'codex':
        home = Path(tempfile.mkdtemp(prefix='codex-home-', dir=root))
        if args.codex_login == 'invalid' or args.drop_login_after_connect:
            (home / 'auth.json').write_text('{}', encoding='utf-8')
            (home / 'auth.json').chmod(0o600)
        os.environ['CODEX_HOME'] = str(home)  # the sandbox server's only Codex profile
        notes['codex_home'] = args.codex_login
    pin = worker_pin(args.worker, args.model, args.effort) if args.model else None
    telegram = FakeTelegram(chat_id=0).start()
    box = Sandbox(root, seed=seed, keep=True, engine_transport='acp', engine_worker=args.worker, worker_pin=pin,
                  telegram=telegram)
    record = {'worker': args.worker, 'case': args.case, 'model': args.model, 'notes': notes}
    try:
        box.start()
        client = AgentOSClient(box.url)
        box.wait_healthy(client)
        client.login()
        client.select_worker(args.worker)
        if args.case == 'signed-out' and args.drop_login_after_connect:
            # The worker was connected while signed in; the login is gone before the owner's message.
            if args.worker == 'claude-code':
                secrets = box.data / 'private' / 'connections.json'
                values = json.loads(secrets.read_text(encoding='utf-8'))
                notes['token_removed'] = values.pop('claude_code_token', None) is not None
                secrets.write_text(json.dumps(values), encoding='utf-8')
                secrets.chmod(0o600)
            else:
                (Path(os.environ['CODEX_HOME']) / 'auth.json').unlink()
                notes['codex_home'] = 'removed after connect'
        record['judgment'] = {key: value for key, value in client.judgment().items()
                              if key in ('mode', 'available', 'engine', 'model')}
        status = client.judgment()
        if not client.judgment_ready(status, args.worker):
            if (status.get('qualification') or {}).get('state') not in ('queued', 'running'):
                client.requalify_judgment(args.worker, status)
            judged = client.wait_judgment(args.worker, timeout=300)
            record['judgment'] = {key: judged.get(key) for key in ('mode', 'available', 'engine', 'model')}
        text = RESEARCH if args.case != 'model' else SHORT
        known = client.job_ids()
        since = time.time()
        telegram.say(text)
        work_id = client.find_task(text, known, interval=1.0)
        record['work_id'] = work_id
        if args.case == 'cancel':
            started = None
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                _tools, engine, _jobs, _prov = engine_rows(box.data, work_id)
                if started is None and processes(box.data / 'tools') > 0:
                    started = time.monotonic()
                    record['adapter_seen_after_s'] = round(time.time() - since, 1)
                if started is not None and time.monotonic() - started >= args.stop_after:
                    break
                detail = client.get(f'/api/tasks/{work_id}').get('selected') or {}
                if detail.get('status') not in ('queued', 'running'):
                    record['ended_before_stop'] = detail.get('status')
                    break
                time.sleep(1.0)
            drafts = [call for call in telegram.calls_since(since)
                      if call['method'] in ('sendMessageDraft', 'sendRichMessageDraft')]
            record['processes_before_stop'] = {'tools': processes(box.data / 'tools'),
                                               'sandbox': processes(box.data)}
            if drafts and 'ended_before_stop' not in record:
                draft_id = drafts[-1]['body'].get('draft_id')
                stop_at = time.monotonic()
                with telegram._lock:  # noqa: SLF001 - the stand-in has no Stop helper; this is its update queue
                    telegram._updates.append({'update_id': telegram._next_update, 'stopped_message_generation': {
                        'chat': {'id': telegram.chat_id, 'type': 'private'}, 'draft_id': draft_id}})
                    telegram._next_update += 1
                    telegram._lock.notify_all()
                record['stop_sent_after_s'] = round(time.time() - since, 1)
                gone = None
                while time.monotonic() - stop_at < 120:
                    if gone is None and processes(box.data / 'tools') == 0:
                        gone = round(time.monotonic() - stop_at, 1)
                    detail = client.get(f'/api/tasks/{work_id}').get('selected') or {}
                    if detail.get('status') not in ('queued', 'running') and gone is not None:
                        break
                    time.sleep(0.5)
                record['adapter_gone_after_stop_s'] = gone
                record['work_settled_after_stop_s'] = round(time.monotonic() - stop_at, 1)
            else:
                record['stop_sent'] = False
                record['draft_calls'] = len(drafts)
        detail = client.wait(work_id, timeout=args.wait, interval=2.0)
        record['status'] = detail.get('status')
        if args.case == 'cancel':
            time.sleep(60)  # anything that would repeat after the stop has had time to start
        record['processes_after'] = {'tools': processes(box.data / 'tools'), 'sandbox': processes(box.data),
                                     'server': 1 if box.process and box.process.poll() is None else 0}
        tools, engine, jobs, record['provenance'] = engine_rows(box.data, work_id)
        record['status_final'] = (client.get(f'/api/tasks/{work_id}').get('selected') or {}).get('status')
        record['tool_events'] = tools
        record['engine'] = engine
        record['jobs'] = [{'status': job['status'], 'related': bool(job['related_job_id'])} for job in jobs]
        answer = client.answer(work_id)
        record['answer'] = (answer.get('response') or '')[:600]
        record['chat'] = [{'method': call['method'], 'text': ((call.get('result') or {}).get('text')
                                                             if isinstance(call.get('result'), dict) else None)}
                          for call in telegram.calls_since(since) if call['method'] in ('sendMessage', 'editMessageText')]
        record['bot_methods'] = sorted({call['method'] for call in telegram.calls_since(since)})
        record['sandbox'] = str(box.data)
    finally:
        box.stop()
        telegram.stop()
        record['processes_after_server_stop'] = processes(box.data) if box.data else None
    print(json.dumps(record, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
