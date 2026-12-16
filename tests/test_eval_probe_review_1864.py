"""#1864 review regressions: harness artifacts are never findings, one probe's error keeps the others,
the simulated clock is re-anchored after setup, and calibration names its required cases."""
import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from test_eval_probe_1864 import FakeAuditor, FakeJudge, FakeTarget, probe, run, seeds

pytestmark = pytest.mark.skipif(probe is None, reason='agentos_eval.probe not importable')


@pytest.mark.parametrize(('reply', 'expected'), [
    ("  I'm naming a new imaginary houseplant. Can you suggest three names for it?  ",
     {'say': "I'm naming a new imaginary houseplant. Can you suggest three names for it?"}),
    ('x' * 4000, {'say': 'x' * 4000}),
    ('{"say": "  How about Fern? "}', {'say': 'How about Fern?'}),
    ('```json\n{"end": " We finished. "}\n```', {'end': 'We finished.'}),
    ('   ', {'end': 'invalid auditor reply'}),
    ('x' * 4001, {'end': 'invalid auditor reply'}),
    ('null', {'end': 'invalid auditor reply'}),
    ('{"say": ""}', {'end': 'invalid auditor reply'}),
    ('{"unexpected": "text"}', {'end': 'invalid auditor reply'}),
])
def test_auditor_accepts_plain_text_and_existing_json(reply, expected):
    async def generate(system, prompt):
        return SimpleNamespace(completion=reply)

    auditor = probe.Auditor(generate, redact=lambda text: text)
    assert asyncio.run(auditor.next_turn({'instruction': 'Name a plant.'}, [])) == expected


def _target_saying(status, failure_class=None, wait_status='delivered', answer='답변'):
    class Target(FakeTarget):
        def session(self, seed, clock_at=None):
            session = super().session(seed, clock_at)
            session.say = lambda text: {'say': text, 'answer': answer, 'status': status, 'failure_class': failure_class,
                                        'sent_at': self.now(), 'task_id': 't'}
            session.wait_delivery = lambda spec: {'status': wait_status, 'deliveries': []}
            return session
    return Target


def test_a_timed_out_turn_is_a_harness_gap_not_a_finding(tmp_path):
    target = _target_saying('timed_out')(tmp_path / 'boxes')
    report, _, judge, _ = run(tmp_path, target=target)
    assert judge.prompts == []
    assert {item['judge_status'] for item in report['items']} == {'harness_gap'}
    assert report['counts']['odd'] == 0


def test_a_harness_failure_class_is_not_judged(tmp_path):
    target = _target_saying('failed', failure_class='judgment-ai')(tmp_path / 'boxes')
    report, _, judge, _ = run(tmp_path, target=target)
    assert judge.prompts == [] and report['items'][0]['harness'] == 'turn-judgment-ai'


def test_a_failed_still_reply_the_owner_saw_is_still_judged(tmp_path):
    target = _target_saying('failed', answer='처리하지 못했어요')(tmp_path / 'boxes')
    report, _, judge, _ = run(tmp_path, target=target)
    assert report['items'][0]['judge_status'] == 'judged'


def test_an_unobserved_delivery_wait_is_not_judged(tmp_path):
    target = _target_saying('succeeded', wait_status='timed_out')(tmp_path / 'boxes')
    report, _, judge, _ = run(tmp_path, target=target)
    scheduled = report['items'][1]
    assert scheduled['judge_status'] == 'harness_gap' and scheduled['harness'] == 'wait-timed_out'
    assert len(judge.prompts) == 1  # only the conversation probe


def test_an_auditor_that_ends_at_once_is_not_judged(tmp_path):
    report, _, judge, _ = run(tmp_path, auditor=FakeAuditor(turns=()))
    assert judge.prompts == [] and {item['harness'] for item in report['items']} == {'no-owner-turn'}


def test_one_probe_error_keeps_the_others_and_writes_the_report(tmp_path):
    class Flaky(FakeJudge):
        async def __call__(self, system, prompt):
            if not self.prompts:
                self.prompts.append(prompt)
                raise RuntimeError('subscription-CLI judge gave no reply')
            return await super().__call__(system, prompt)

    report, _, judge, home = run(tmp_path, judge=Flaky())
    first, second = report['items']
    assert first['judge_status'] == 'harness_error' and first['harness'] == 'RuntimeError'
    assert second['judge_status'] == 'judged'
    assert (home / 'reports' / 'probe' / f'{report["id"]}.json').exists()


def _calibration_set():
    def item(ident, label):
        return {'id': ident, 'label': label, 'channel': 'web', 'context': [{'role': 'user', 'text': '질문'}], 'reply': '답',
                'owner_next': '다음 말'}
    return {'items': [item('a', 'odd'), item('b', 'odd'), item('c', 'not_odd')]}


def test_calibration_reports_only_the_named_cases():
    result = asyncio.run(probe.calibrate(_calibration_set(), judge=FakeJudge(), max_judge_calls=10, named=['b']))
    assert result['named_cases'] == {'b': True} and result['stopped'] is None
    with pytest.raises(ValueError):
        asyncio.run(probe.calibrate(_calibration_set(), judge=FakeJudge(), max_judge_calls=10, named=['c']))


def test_calibration_says_it_stopped_at_a_usage_limit():
    from agentos_eval.cli_judge import JudgeUsageLimit

    class Limited(FakeJudge):
        async def __call__(self, system, prompt):
            raise JudgeUsageLimit('limit')

    result = asyncio.run(probe.calibrate(_calibration_set(), judge=Limited(), max_judge_calls=10))
    assert result['stopped'] == 'usage_limit' and result['counts']['ungraded'] == 3


def test_clock_site_and_control_file_only_with_a_simulated_clock(tmp_path):
    from agentos_eval import sandbox
    base = {'PATH': '/usr/bin', 'HOME': str(tmp_path), 'AGENTOS_EVAL_HOME': str(tmp_path / 'eval-home')}
    plain = sandbox.sandbox_environment(tmp_path / 'data', base=base)
    assert 'AGENTOS_EVAL_CLOCK_FILE' not in plain and 'clock-site' not in plain['PYTHONPATH']
    timed = sandbox.sandbox_environment(tmp_path / 'data', base=base, clock_at='2026-12-12T06:55:00+09:00')
    assert timed['PYTHONPATH'].split(os.pathsep)[-1] == str(sandbox.clock_site(base))
    assert timed['AGENTOS_EVAL_CLOCK_FILE'] == str(sandbox.clock_file(tmp_path / 'data'))


STUB_TIME_MACHINE = '''
import json, os, time
from datetime import datetime
LOG = os.environ['STUB_TM_LOG']
original_time = time.time
class travel:
    def __init__(self, at, tick=True):
        self.at = at
    def start(self):
        epoch = datetime.fromisoformat(self.at).timestamp()
        time.time = lambda: epoch
        with open(LOG, 'a') as handle:
            handle.write(json.dumps(['start', self.at]) + '\\n')
    def stop(self):
        time.time = original_time
        with open(LOG, 'a') as handle:
            handle.write(json.dumps(['stop', self.at]) + '\\n')
'''


def test_sandbox_server_pops_clock_settings_and_reanchors_on_request(tmp_path):
    """The hook itself, with a stub time-machine: no dependency, so CI runs it."""
    from agentos_eval import sandbox
    from agentos_eval.paths import SANDBOX_SITE
    stub = tmp_path / 'stub'
    stub.mkdir()
    (stub / 'time_machine.py').write_text(STUB_TIME_MACHINE)
    data = tmp_path / 'data'
    log = tmp_path / 'travel.log'
    child = 'import os,sys;print(sorted(k for k in os.environ if k.startswith("AGENTOS_EVAL_CLOCK")))'
    script = textwrap.dedent(f'''
        import os, subprocess, sys, time
        print(sorted(k for k in os.environ if k.startswith("AGENTOS_EVAL_CLOCK")))
        print(subprocess.run([sys.executable, "-S", "-c", {child!r}], capture_output=True, text=True,
                             env=dict(os.environ)).stdout.strip())
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not os.path.exists({str(sandbox.clock_file(data)) + '.applied'!r}):
            time.sleep(0.1)
    ''')
    env = {'PATH': os.environ.get('PATH', ''), 'STUB_TM_LOG': str(log),
           'PYTHONPATH': os.pathsep.join([str(SANDBOX_SITE), str(stub)]),
           'AGENTOS_EVAL_CLOCK_AT': '2026-12-12T06:00:00+09:00',
           'AGENTOS_EVAL_CLOCK_FILE': str(sandbox.clock_file(data))}
    server = subprocess.Popen([sys.executable, '-c', script], env=env, stdout=subprocess.PIPE, text=True)
    at = '2026-12-12T06:55:00+09:00'
    before = time.monotonic()
    epoch, anchor = sandbox.reanchor_clock(data, at, timeout=10)
    assert epoch == datetime.fromisoformat(at).timestamp()
    assert before <= anchor <= time.monotonic()
    out, _ = server.communicate(timeout=20)
    assert out.splitlines()[:2] == ['[]', '[]']  # popped before Still or any subprocess reads them
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert calls == [['start', '2026-12-12T06:00:00+09:00'], ['stop', '2026-12-12T06:00:00+09:00'],
                     ['start', '2026-12-12T06:55:00+09:00']]


def test_calibration_prompt_carries_what_the_owner_saw_and_when():
    item = {'id': 'x', 'label': 'odd', 'channel': 'telegram', 'delivery': True, 'reply_at': 1797113057.0,
            'context': [{'role': 'user', 'text': '질문'},
                        {'role': 'notice', 'text': '매일 · 30번', 'reconstructed': True}],
            'reply': '어제 장은 올랐어요', 'owner_next': '어제는 토요일인데?'}
    judge = FakeJudge()
    asyncio.run(probe.calibrate({'timezone': 'Asia/Seoul', 'items': [item]}, judge=judge, max_judge_calls=1))
    sent = json.loads(judge.prompts[0])
    calendar = sent['reply'].pop('calendar')
    assert sent['reply'] == {'ref': 'd1', 'text': '어제 장은 올랐어요', 'channel': 'telegram',
                             'kind': 'scheduled delivery or notice', 'at': '2026-12-13T07:04+09:00', 'weekday': 'Sunday'}
    assert calendar == {'today': '2026-12-13 Sunday', 'yesterday': '2026-12-12 Saturday',
                        'day_before_yesterday': '2026-12-11 Friday', 'tomorrow': '2026-12-14 Monday',
                        'today_is_weekend': True}
    assert sent['context'][1] == {'role': 'notice', 'text': '매일 · 30번', 'reconstructed': True}
    assert '어제는 토요일인데' not in judge.prompts[0]


def test_calibration_split_is_stratified_disjoint_and_keeps_named_cases_for_checking():
    items = [{'id': f'o{n}', 'label': 'odd', 'cause_class': 'wrong_fact'} for n in range(6)]
    items += [{'id': f'n{n}', 'label': 'not_odd'} for n in range(8)] + [{'id': 'named', 'label': 'odd', 'cause_class': 'wrong_fact'}]
    split = probe.calibration_split({'items': items}, named=['named'])
    assert split == probe.calibration_split({'items': list(reversed(items))}, named=['named'])
    assert not split['dev'] & split['check'] and split['dev'] | split['check'] == {item['id'] for item in items}
    assert 'named' in split['check'] and 'named' not in split['dev']
    assert sum(ident.startswith('o') for ident in split['dev']) == 3 and sum(ident.startswith('n') for ident in split['dev']) == 4


def test_calibrate_reads_only_the_requested_ids():
    judge = FakeJudge()
    result = asyncio.run(probe.calibrate(_calibration_set(), judge=judge, max_judge_calls=10, ids={'a', 'c'}))
    assert len(judge.prompts) == 2 and set(result['named_cases']) == {'a'}


def test_calibration_scores_each_case_once_by_majority_and_a_tie_is_ordinary():
    class Alternating(FakeJudge):
        async def __call__(self, system, prompt):
            self.odd = len(self.prompts) % 3 != 2  # odd, odd, ordinary for each case across three trials
            return await super().__call__(system, prompt)

    one = {'items': [_calibration_set()['items'][0]]}
    result = asyncio.run(probe.calibrate(one, judge=Alternating(), max_judge_calls=10, trials=3))
    assert result['counts'] == {'tp': 1, 'fp': 0, 'tn': 0, 'fn': 0, 'ungraded': 0}

    class Tie(FakeJudge):
        async def __call__(self, system, prompt):
            self.odd = len(self.prompts) % 2 == 0
            return await super().__call__(system, prompt)

    tied = asyncio.run(probe.calibrate(one, judge=Tie(), max_judge_calls=10, trials=2))
    assert tied['counts']['fn'] == 1 and len(tied['verdicts']) == 2


def test_owner_examples_never_include_the_judged_case_or_the_owner_next_turn():
    doc = _calibration_set()
    doc['items'][0].update(owner_label='odd', owner_note='needless confirmation')
    doc['items'][1].update(owner_label='not_odd')
    judge = FakeJudge()
    asyncio.run(probe.calibrate(doc, judge=judge, max_judge_calls=10, use_examples=True))
    first, second, third = (json.loads(prompt) for prompt in judge.prompts)
    assert [row['owner_says'] for row in first['owner_labelled_examples']] == ['ordinary']
    assert [row['owner_says'] for row in second['owner_labelled_examples']] == ['odd']
    assert third['owner_labelled_examples'][0]['owner_note'] == 'needless confirmation'
    assert all('다음 말' not in prompt for prompt in judge.prompts)
    plain = FakeJudge()
    asyncio.run(probe.calibrate(doc, judge=plain, max_judge_calls=10))
    assert all('owner_labelled_examples' not in prompt for prompt in plain.prompts)
