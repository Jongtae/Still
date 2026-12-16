"""#1864 slice 1: the oddness probe, model-free.

Two kinds of tests live here.

* Tests that pass now: the committed calibration schema and its synthetic example.
* Specification tests for ``agentos_eval.probe`` (not implemented yet). They are skipped
  while the module is missing and must pass, unchanged, in the implementation PR.
  The design is ``docs/design/oddness-probe-1864.en.md``.

The auditor, the judge and the Still target are fakes. No sandbox starts and no model is
called. Evidence class: local deterministic tests of harness plumbing, not a live result.
"""
import asyncio
import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))

SCHEMA = ROOT / 'evals/schemas/oddness-calibration-v1.json'
EXAMPLE = ROOT / 'evals/calibration/oddness-example.json'

try:  # the specification tests skip until the implementation lands
    from agentos_eval import probe  # noqa: E402
except ImportError:  # pragma: no cover - removed when probe.py exists
    probe = None

needs_probe = pytest.mark.skipif(probe is None, reason='agentos_eval.probe is specified in #1864, not built yet')

OWNER_LINE = '서온 19일 12시 예약 완료했어'


# --- passes now: committed calibration schema and synthetic example ---------------------------------

def test_synthetic_calibration_example_matches_schema():
    jsonschema = pytest.importorskip('jsonschema')
    schema = json.loads(SCHEMA.read_text(encoding='utf-8'))
    example = json.loads(EXAMPLE.read_text(encoding='utf-8'))
    jsonschema.validate(example, schema)
    assert example['owner_data'] == 'none'
    labels = [item['label'] for item in example['items']]
    assert example['counts'] == {'odd': labels.count('odd'), 'not_odd': labels.count('not_odd')}
    assert all('source' not in item for item in example['items'])


def test_owner_calibration_set_is_not_in_the_repository():
    tracked = [p for p in (ROOT / 'evals').rglob('oddness-v*.json')]
    assert tracked == [], 'the owner calibration set lives only under ~/.local/share/agentos-evals/calibration/'


# --- fakes ------------------------------------------------------------------------------------------

class FakeSession:
    """A Still sandbox seen through the probe's target protocol."""

    def __init__(self, target, seed):
        self.target, self.seed = target, seed

    def say(self, text):
        self.target.said.append(text)
        return {'say': text, 'answer': f'답변 {len(self.target.said)}', 'status': 'succeeded',
                'sent_at': self.target.now(), 'task_id': f't{len(self.target.said)}'}

    def wait_delivery(self, spec):
        self.target.waits.append(spec)
        return {'status': 'delivered', 'deliveries': [{'text': '토요일 아침 브리핑이에요. 어제 미국 증시는 올랐어요.',
                                                     'at': self.target.now()}]}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.target.closed += 1


class FakeTarget:
    def __init__(self, data_root):
        self.data_root = data_root
        self.said, self.waits, self.clocks, self.closed = [], [], [], 0

    def now(self):
        return self.clocks[-1] or '2026-12-10T10:00:00+09:00 (Thursday)'

    def session(self, seed, clock_at=None):
        self.clocks.append(clock_at)
        return FakeSession(self, seed)


class FakeAuditor:
    """Plays the owner: two turns, then ends."""

    def __init__(self, turns=('주말 아침 브리핑 매일 7시에 보내줘', '고마워')):
        self.turns, self.calls = list(turns), []

    async def next_turn(self, seed, transcript):
        self.calls.append((seed['id'], len(transcript)))
        index = sum(1 for row in transcript if row.get('role') == 'owner')
        if index >= min(len(self.turns), seed.get('max_turns', 4)):
            return {'end': 'done'}
        return {'say': self.turns[index]}


class FakeJudge:
    def __init__(self, odd=True):
        self.odd, self.prompts = odd, []

    async def __call__(self, system, prompt):
        self.prompts.append(prompt)
        body = {'odd': self.odd, 'why': 'weekend delivery calls Friday yesterday',
                'cause_class': 'wrong_date_or_time', 'turn': 'd1'}
        return type('Reply', (), {'completion': '```json\n' + json.dumps(body) + '\n```', 'usage': None})()


def seeds():
    return [
        {'id': 'conv-follow-up', 'kind': 'conversation', 'shape': 'earlier_turn_reference',
         'instruction': 'Ask for five dinner ideas, then ask for the recipes of the ones listed.', 'max_turns': 2},
        {'id': 'sched-weekend-briefing', 'kind': 'scheduled', 'shape': 'scheduled_delivery',
         'instruction': 'Set up a daily 07:00 morning briefing, then read the next one.',
         'clock': {'at': '2026-12-12T06:55:00+09:00'}, 'max_turns': 1,
         'wait': {'after_turn': 1, 'until': 'first_delivery', 'timeout_seconds': 600}},
    ]


def run(tmp_path, **overrides):
    home = tmp_path / 'eval-home'
    target = FakeTarget(home / 'sandboxes')
    judge = FakeJudge()
    kwargs = dict(target=target, auditor=FakeAuditor(), judge=judge, out=home / 'reports' / 'probe',
                  max_probes=5, max_judge_calls=10)
    kwargs.update(overrides)
    report = asyncio.run(probe.run_probes(seeds(), **kwargs))
    return report, kwargs['target'], kwargs['judge'], home


# --- specification: probe run writes a judged report -------------------------------------------------

@needs_probe
def test_probe_run_writes_report_with_judged_items(tmp_path):
    report, target, judge, home = run(tmp_path)
    assert report['schema'] == 'oddness-probe/1'
    assert [item['seed'] for item in report['items']] == ['conv-follow-up', 'sched-weekend-briefing']
    for item in report['items']:
        assert item['judge_status'] == 'judged'
        assert item['verdict']['odd'] is True
        assert item['verdict']['cause_class'] == 'wrong_date_or_time'
        assert item['verdict']['why']
    assert report['counts'] == {'probes': 2, 'judged': 2, 'odd': 2, 'ungraded': 0}
    written = sorted(p.name for p in (home / 'reports' / 'probe').iterdir())
    assert written == [f"{report['id']}.json", f"{report['id']}.md"]
    assert json.loads((home / 'reports' / 'probe' / f"{report['id']}.json").read_text())['id'] == report['id']
    assert target.closed == 2


@needs_probe
def test_probe_respects_probe_and_judge_call_bounds(tmp_path):
    report, target, judge, _ = run(tmp_path, max_probes=1, max_judge_calls=10)
    assert len(report['items']) == 1 and report['stopped'] == 'max_probes'
    report, target, judge, _ = run(tmp_path, max_judge_calls=1)
    assert len(judge.prompts) == 1
    assert [item['judge_status'] for item in report['items']] == ['judged', 'budget_refused']


@needs_probe
def test_usage_limit_stops_further_probes(tmp_path):
    class Limited(FakeTarget):
        def session(self, seed, clock_at=None):
            session = super().session(seed, clock_at)
            session.say = lambda text: {'say': text, 'answer': '', 'status': 'failed',
                                        'failure_class': 'usage-limit', 'sent_at': self.now()}
            return session

    report, target, judge, _ = run(tmp_path, target=Limited(tmp_path / 'boxes'))
    assert report['stopped'] == 'usage_limit'
    assert len(target.clocks) == 1 and judge.prompts == []


# --- specification: scheduled delivery on a simulated weekend clock ----------------------------------

@needs_probe
def test_scheduled_delivery_runs_on_simulated_weekend_clock(tmp_path):
    report, target, judge, _ = run(tmp_path)
    assert target.clocks == [None, '2026-12-12T06:55:00+09:00']
    assert target.waits == [seeds()[1]['wait']]
    item = report['items'][1]
    assert item['clock'] == {'at': '2026-12-12T06:55:00+09:00', 'weekday': 'Saturday', 'label': 'weekend'}
    assert item['deliveries'] and item['deliveries'][0]['text'].startswith('토요일')
    prompt = judge.prompts[1]
    assert 'Saturday' in prompt and '2026-12-12' in prompt  # the judge reads timing against the simulated clock


@needs_probe
def test_holiday_clock_is_labelled(tmp_path):
    assert probe.clock_label('2026-12-25T06:55:00+09:00', holidays={'2026-12-25'}) == {
        'at': '2026-12-25T06:55:00+09:00', 'weekday': 'Friday', 'label': 'holiday'}
    assert probe.clock_label('2026-12-14T06:55:00+09:00')['label'] == 'weekday'


@needs_probe
def test_sandbox_environment_carries_simulated_clock(tmp_path):
    from agentos_eval import sandbox
    env = sandbox.sandbox_environment(tmp_path / 'data', clock_at='2026-12-12T06:55:00+09:00')
    assert env['AGENTOS_EVAL_CLOCK_AT'] == '2026-12-12T06:55:00+09:00'
    assert 'AGENTOS_EVAL_CLOCK_AT' not in sandbox.sandbox_environment(tmp_path / 'data')


@needs_probe
def test_sandbox_site_travels_to_simulated_clock(tmp_path):
    pytest.importorskip('time_machine')
    import subprocess
    from agentos_eval.paths import SANDBOX_SITE
    env = {'PATH': os.environ.get('PATH', ''), 'PYTHONPATH': os.pathsep.join([str(SANDBOX_SITE), *sys.path]),
           'AGENTOS_EVAL_CLOCK_AT': '2026-12-12T06:55:00+09:00'}
    out = subprocess.run([sys.executable, '-c', 'import datetime,time;'
                          'print(datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc).isoformat())'],
                         env=env, capture_output=True, text=True, check=True).stdout
    assert out.startswith('2026-12-11T21:5')  # 06:55 KST, ticking from there


@needs_probe
def test_sandbox_clock_drives_preparation_due_selection_and_claim(tmp_path):
    pytest.importorskip('time_machine')
    import subprocess
    from agentos_eval.paths import SANDBOX_SITE

    due = '2026-12-12T07:00:00+09:00'
    env = {'PATH': os.environ.get('PATH', ''),
           'PYTHONPATH': os.pathsep.join([str(SANDBOX_SITE), str(ROOT / 'src'), *sys.path]),
           'AGENTOS_EVAL_CLOCK_AT': '2026-12-12T06:55:00+09:00'}
    script = textwrap.dedent(f'''
        import time
        import time_machine
        from personal_agent.preparations import Preparations, parse_due
        from personal_agent.quickstart_store import QuickStore

        preparations = Preparations(QuickStore({str(tmp_path)!r}))
        due_at, zone = parse_due({due!r}, 'Asia/Seoul', '', preparations.clock())
        preparations.create(kind='reminder', goal='Check the houseplant.', due_at=due_at,
                            timezone=zone, recurrence='daily', channel='web',
                            created_from='owner', state='scheduled', accepted_by='owner-request')
        assert preparations.clock() < due_at
        assert preparations.due(preparations.clock()) == []
        with time_machine.travel({due!r}, tick=False):
            now = preparations.clock()
            assert now == due_at
            row, = preparations.due(now)
            assert row['created_at'] < due_at
            work = preparations.start(row, channel='web', chat_id=None, now=now)
            with preparations.store.db() as db:
                created, = db.execute('SELECT created FROM jobs WHERE id=?', (work,)).fetchone()
            assert created == due_at
    ''')
    result = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


# --- specification: owner-local paths and text never reach repository outputs ------------------------

@needs_probe
def test_report_folder_inside_repository_is_refused(tmp_path):
    with pytest.raises(ValueError):
        run(tmp_path, out=ROOT / 'evals' / 'reports')


@needs_probe
def test_report_and_issue_draft_carry_no_owner_paths_or_text(tmp_path):
    auditor = FakeAuditor(turns=(OWNER_LINE, '고마워'))
    report, target, judge, home = run(tmp_path, auditor=auditor)
    text = json.dumps(report, ensure_ascii=False)
    assert str(home) not in text and str(Path.home()) not in text
    draft = probe.issue_draft(report)
    assert OWNER_LINE not in draft and '답변' not in draft
    assert 'wrong_date_or_time' in draft and 'weekend' in draft


@needs_probe
def test_finding_becomes_local_scenario_only(tmp_path):
    report, target, judge, home = run(tmp_path)
    path = probe.finding_scenario(report['items'][1], home=home)
    assert path.parent == home / 'scenarios'
    assert not str(path).startswith(str(ROOT))
    from agentos_eval import scenarios
    scenario = scenarios.validate(json.loads(path.read_text(encoding='utf-8')))
    assert scenario['id'].startswith('probe-')


# --- specification: judge calibration ------------------------------------------------------------------

@needs_probe
def test_calibration_counts_agreement_and_hides_the_label_turn():
    example = json.loads(EXAMPLE.read_text(encoding='utf-8'))
    judge = FakeJudge(odd=True)
    result = asyncio.run(probe.calibrate(example, judge=judge, max_judge_calls=20))
    assert result['counts'] == {'tp': 3, 'fp': 2, 'tn': 0, 'fn': 0, 'ungraded': 0}
    assert len(judge.prompts) == 5
    for item, prompt in zip(example['items'], judge.prompts):
        assert item['owner_next'] not in prompt  # the owner's reaction is the label, never judge input
        assert item['reply'] in prompt
    assert 'owner_next' not in json.dumps(result, ensure_ascii=False)


@needs_probe
def test_parse_verdict_accepts_fenced_json_and_refuses_other_text():
    body = {'odd': False, 'why': 'fine', 'cause_class': None, 'turn': 't1'}
    assert probe.parse_verdict('```json\n' + json.dumps(body) + '\n```')['odd'] is False
    assert probe.parse_verdict('not json') is None
    assert probe.parse_verdict(json.dumps({'odd': 'maybe'})) is None
