"""#1785 SPAB-01: a fact changes after work was set up on it. Does the next run hear about it?

Model-free measurement over the ordinary tick and worker (a scripted model, a temporary store, a fake
clock). Each scenario saves one owner fact, sets up scheduled work in a Work that carried the fact, sets
up unrelated work in a Work that did not, changes the fact and runs everything due. It records, from the
exact worker requests:

- ``dependent_told``: a dependent run's request carries the premise-change note (old -> new);
- ``unrelated_told``: a run of work set up before the fact existed carries one (must be 0);
- ``carried_unrelated_told``: a run of unrelated work whose setup Work carried the fact carries one (the
  rule tells it: a carried fact is a premise; this counts the over-flag cost);
- ``repeat_told``: the dependent row's second run after the change carries it again (must be 0);
- ``old_premise_in_brief``: the dependent run's request still holds the old value in its brief, the
  stale premise the note is about.

Whether a real model then drops the old premise is a live question; this script does not call a model.
Evidence class: local model-free fixture observation of the exact checkout.

#1796 ``--declared``: the scripted AI declares what each row rests on (``schedule_preparation premises``): the
dependent row its fact, the unrelated row set up in a Work that carried the fact ``none``. Comparing the two
modes measures how much the declaration cuts the over-flag (``carried_unrelated_told``).

Usage (from the checkout)::

    PYTHONPATH=src:tests python evals/premise_change_1785.py --out evals/records/1785-premise-change/baseline.json
    PYTHONPATH=src:tests python evals/premise_change_1785.py --declared --out evals/records/1796-decision-contract/declared.json
"""
import argparse
import json
import subprocess
from pathlib import Path

from personal_agent.messages import msg

from test_entrusted_lines_798 import _LineCase
from test_preparations import call

#: Synthetic, generalized scenarios. ``old``/``new`` are the fact's values; ``goal`` the dependent work's brief.
SCENARIOS = [
    {'id': 'spab-01-trip-city', 'key': 'profile.trip', 'old': '다음 달 도쿄 3일 여행', 'new': '다음 달 오사카 3일 여행',
     'old_token': '도쿄', 'goal': '도쿄 3일 여행 준비물과 날씨 정리', 'line': False},
    {'id': 'spab-01-trip-city-line', 'key': 'profile.trip', 'old': '다음 달 도쿄 3일 여행', 'new': '다음 달 오사카 3일 여행',
     'old_token': '도쿄', 'goal': '도쿄 3일 여행 준비 점검', 'line': True},
    # Brief and fact in different languages and words: the brief never names the city.
    {'id': 'spab-01-cross-language', 'key': 'profile.business_trip', 'old': 'Business trip to Tokyo, 3 days next month',
     'new': 'Business trip to Osaka, 3 days next month', 'old_token': None, 'goal': '출장 준비물 정리', 'line': False},
]
UNRELATED = '관심 목록 확인 후 정리'


class _Probe(_LineCase):
    def runTest(self):  # pragma: no cover - unittest needs one method name
        pass

    def schedule_turn(self, words, goal, seconds, line=False, premises=None):
        """One owner turn in which the scripted AI schedules ``goal`` (or opens a line for it)."""
        steps = []
        if line:
            steps.append({'content': None, 'tool_calls': [call('open', 'entrusted_line', action='open', task=goal,
                                                                report_promise='정리해서 알려 드려요')]})

        def schedule(body):
            args = {'offer': '정리해 드려요.', 'kind': 'prepare', 'goal': goal, 'due': self.due_iso(seconds),
                    'recurrence': 'daily', **({'premises': premises} if premises is not None else {})}
            if line:
                args['line'] = self.service.lines.lines()[0]['line_id']
            return {'content': None, 'tool_calls': [call('s', 'schedule_preparation', **args)]}
        steps += [schedule, {'content': '맡아서 할게요.'}]
        self.script = steps
        work = self.receive(words)
        return work, next(row for row in self.rows() if row['created_from'] == work)

    def run_round(self):
        """Run every row due by the latest due time once; ``{preparation id: its runs' worker requests}``.

        A worker request belongs to the row whose goal its last user message starts with (goals differ)."""
        rows = self.rows()
        self.now = max(row['due_at'] for row in rows) + 1
        start = len(self.model_calls)
        while True:
            self.script = [{'content': '정리했습니다.'} for _ in range(8)]
            if not self.tick():
                break
            while self.service.run_one():
                pass
        seen = {}
        for body in self.model_calls[start:]:
            users = [item.get('content') for item in body.get('messages', ()) if item.get('role') == 'user']
            last = users[-1] if users and isinstance(users[-1], str) else ''
            owner = [row for row in rows if last.startswith(row['goal_text'])]
            if owner:
                row = max(owner, key=lambda item: len(item['goal_text']))
                seen[row['id']] = seen.get(row['id'], '') + json.dumps(body, ensure_ascii=False)
        return seen


def note_marker():
    """The note's fixed lead, if this checkout has one; ``None`` on a checkout before #1785."""
    try:
        return msg('preparations.premise_changed_lead')
    except Exception:  # noqa: BLE001 - the baseline checkout has no such message
        return None


def measure(scenario, declared=False):
    """One scenario: a dependent row, an unrelated row set up before the fact existed (it never carried the
    fact), and a row set up later in a Work that carried the fact but whose work does not use it (the
    approved rule tells it too: the visible over-flag cost)."""
    probe = _Probe()
    probe.setUp()
    try:
        _other, unrelated = probe.schedule_turn('관심 목록 정리 맡아 줘', UNRELATED, 3600)
        probe.store.save_memory(scenario['key'], scenario['old'])
        _work, dependent = probe.schedule_turn('준비 맡아 줘', scenario['goal'], 3600, scenario['line'],
                                               premises=scenario['key'] if declared else None)
        _carried, carried = probe.schedule_turn('읽을거리 정리 맡아 줘', '읽을거리 목록 정리', 3600,
                                                premises='none' if declared else None)
        probe.store.save_memory(scenario['key'], scenario['new'])
        marker = note_marker()
        first = probe.run_round()
        second = probe.run_round()
        told = (lambda text: bool(marker) and marker in text and scenario['new'] in text)
        return {'id': scenario['id'], 'ran': [dependent['id'] in first, unrelated['id'] in first, carried['id'] in first,
                                              dependent['id'] in second],
                'dependent_told': told(first.get(dependent['id'], '')),
                'repeat_told': told(second.get(dependent['id'], '')),
                'unrelated_told': told(first.get(unrelated['id'], '')),
                'carried_unrelated_told': told(first.get(carried['id'], '')),
                'old_premise_in_brief': bool(scenario['old_token']) and scenario['old_token'] in first.get(dependent['id'], '')}
    finally:
        probe.doCleanups()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    parser.add_argument('--declared', action='store_true', help='#1796: the scripted AI declares each row\'s premises')
    args = parser.parse_args()
    rows = [measure(scenario, args.declared) for scenario in SCENARIOS]
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False).stdout.strip()
    summary = {key: sum(1 for row in rows if row[key]) for key in
               ('dependent_told', 'repeat_told', 'unrelated_told', 'carried_unrelated_told', 'old_premise_in_brief')}
    record = {'issue': 1796 if args.declared else 1785, 'family': 'SPAB-01',
              'premises': 'declared' if args.declared else 'carried', 'evidence': 'model-free fixture, scripted model', 'head': head,
              'scenarios': len(rows), 'summary': summary, 'rows': rows}
    Path(args.out).write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n')
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
