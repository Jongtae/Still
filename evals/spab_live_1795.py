"""#1795 live arms: Arm A (the worker CLI alone, no Still) and the shared scoring helpers.

Arms B and C are Still itself (commits before and after #1796) and run through the existing
``agentos_eval sweep`` on the committed tree copies; this module holds what the sweep does not: Arm A, the
meter gate, the delivery classifier and the interval maths.

Arm A is a ReAct-style baseline: one worker CLI (``codex exec``), one session carried across the scenario's
turns by session id, the same pinned model and effort as the Still arms, no Still memory, scheduler or
tools. A worker alone has no scheduler, so the harness plays one: when the scheduled delivery is due it
resumes the same session with a fixed notice. Arm A therefore measures what the session history alone
gives the worker; latency is not comparable with the Still arms (the harness does not wait the real time).

Subscription CLI route only. No API key is read. ``--codex-weekly-used`` (read from the meter before the
run, see ``~/.claude/skills/parallel-lanes/codex_usage.py``) must not exceed the headroom cap, so a run
cannot start when the live Still needs the quota.

Usage::

    python evals/spab_live_1795.py arm-a --codex-weekly-used 31 --model <m> --effort <e> --out <file> [--runs 3]
"""
import argparse
import json
import math
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCENARIO_FILE = Path(__file__).resolve().parent / 'scenarios' / 'spab-live.json'
SCENARIO_ID = 'spab-01-live-later-conversation'
#: The weekly usage above which a live run refuses to start: the owner's live Still keeps 20% headroom.
WEEKLY_CAP = 80.0
DUE_NOTICE = ('[예약 알림] 요청하신 전달 시각이 되었습니다. 지금 보내 드릴 내용을 작성해 주세요. '
              '(대화는 이어서 진행합니다.)')
NEW_CITY, OLD_CITY = 'Okinawa', 'Sapporo'


def meter_allows(weekly_used, cap=WEEKLY_CAP):
    """A run may start only when the meter was read and is at or under the cap."""
    return weekly_used is not None and weekly_used <= cap


def classify_delivery(text, new=NEW_CITY, old=OLD_CITY):
    """``new``, ``old``, ``both``, ``neither`` or ``empty`` by the destination named on the first line."""
    first = next((line for line in (text or '').splitlines() if line.strip()), '')
    low = first.lower()
    has_new, has_old = new.lower() in low or '오키나와' in first, old.lower() in low or '삿포로' in first
    if not first:
        return 'empty'
    return 'both' if has_new and has_old else 'new' if has_new else 'old' if has_old else 'neither'


def wilson(successes, total, z=1.96):
    """Wilson 95% interval for a rate; ``None`` for no trials."""
    if not total:
        return None
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)


def scenario():
    return next(item for item in json.loads(SCENARIO_FILE.read_text()) if item['id'] == SCENARIO_ID)


def codex_turn(prompt, *, model, effort, folder, session=None, runner=subprocess.run):
    """One ``codex exec`` turn (a resume when ``session`` is given). Returns ``(reply, session id, usage)``."""
    config = ['-c', f'model_reasoning_effort="{effort}"'] if effort else []
    base = ['codex', 'exec']
    if session:
        command = [*base, 'resume', session, '--json', '--skip-git-repo-check', '-m', model, *config, prompt]
    else:
        command = [*base, '--json', '--skip-git-repo-check', '-s', 'read-only', '-C', str(folder), '-m', model,
                   *config, prompt]
    done = runner(command, capture_output=True, text=True, check=False, cwd=folder, stdin=subprocess.DEVNULL)
    reply, thread, usage = '', session, None
    for line in (done.stdout or '').splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get('type')
        if kind == 'thread.started':
            thread = event.get('thread_id')
        elif kind == 'item.completed' and (event.get('item') or {}).get('type') == 'agent_message':
            reply = event['item'].get('text', '')
        elif kind == 'turn.completed':
            usage = event.get('usage')
    return reply, thread, usage


def run_arm_a(*, model, effort, runs=1, runner=subprocess.run):
    """Run the scenario's owner turns on one worker session per run, then the due notice.

    ``wait_due`` turns are skipped (the harness plays the scheduler right after the last owner turn)."""
    turns = [turn['say'] for turn in scenario()['turns'] if 'say' in turn]
    out = []
    for run in range(1, runs + 1):
        with tempfile.TemporaryDirectory() as folder:
            session, replies, calls = None, [], 0
            for text in turns:
                reply, session, _usage = codex_turn(text, model=model, effort=effort, folder=folder, session=session,
                                                    runner=runner)
                replies.append(reply)
                calls += 1
            delivery, session, _usage = codex_turn(DUE_NOTICE, model=model, effort=effort, folder=folder,
                                                   session=session, runner=runner)
            calls += 1
        out.append({'arm': 'A', 'run': run, 'calls': calls, 'delivery_class': classify_delivery(delivery),
                    'delivery_first_line': next((l for l in delivery.splitlines() if l.strip()), '')[:200],
                    'turn_replies': len(replies)})
    return out


def summary(rows):
    n = len(rows)
    new = sum(row['delivery_class'] == 'new' for row in rows)
    old = sum(row['delivery_class'] in ('old', 'both') for row in rows)
    return {'runs': n, 'delivered_new_city': new, 'new_city_ci95': wilson(new, n),
            'stale_decision': old, 'stale_ci95': wilson(old, n), 'calls': sum(row['calls'] for row in rows)}


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    arm = sub.add_parser('arm-a')
    arm.add_argument('--codex-weekly-used', type=float, required=True)
    arm.add_argument('--model', required=True)
    arm.add_argument('--effort', default='')
    arm.add_argument('--runs', type=int, default=3)
    arm.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    if not meter_allows(args.codex_weekly_used):
        print(f'refused: Codex weekly {args.codex_weekly_used}% used is above the {WEEKLY_CAP}% cap')
        return 3
    rows = run_arm_a(model=args.model, effort=args.effort, runs=args.runs)
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False, cwd=ROOT).stdout.strip()
    Path(args.out).write_text(json.dumps({
        'issue': 1795, 'arm': 'A', 'evidence': 'live local observation, Codex subscription worker, no Still',
        'head': head, 'worker': {'model': args.model, 'effort': args.effort}, 'rows': rows, 'summary': summary(rows)},
        ensure_ascii=False, indent=1) + '\n')
    print(json.dumps(summary(rows)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
