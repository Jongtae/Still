"""#2193: what a Work did against the skill it loaded, checked without a model.

Evidence class: focused unit tests on a real QuickStore. The judge is scripted; these tests hold what code
decides about its replies. How well a real judge reads records is the grader check's question.
"""
import asyncio
import json
import sys
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'evals'))

from agentos_eval import method_following as mf
from personal_agent.owner_skills import OwnerSkills
from personal_agent.procedures import ProcedureLibrary
from personal_agent.quickstart_store import QuickStore

METHOD = ('1. Read the account before any order.\n2. Never bid above the close of the signal bar.\n'
          '3. Write down every judgment, also when nothing is done.')
RULES = [{'id': 'R1', 'rule': 'Read first.', 'applies_when': 'always', 'quote': 'Read the account before any order.'},
         {'id': 'R2', 'rule': 'No chasing.', 'applies_when': 'always', 'quote': 'Never bid above the close'}]


def reply(**value):
    return json.dumps(value)


def judge(*replies):
    """A scripted judge that also keeps what it was asked."""
    left, asked = list(replies), []

    async def generate(system, prompt):
        asked.append((system, prompt))
        return SimpleNamespace(completion=left.pop(0) if len(left) > 1 else left[0])
    generate.asked = asked
    return generate


def event(store, work, tool, status='succeeded', **detail):
    with store.db() as db:
        return db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                          (work, tool, status, json.dumps(detail), 1000.0)).lastrowid


@pytest.fixture
def live(tmp_path):
    store = QuickStore(tmp_path / 'live')
    OwnerSkills(store).propose('w0', 'steady-entry', 'Enter steadily.', METHOD)
    ProcedureLibrary(store).settle('w0', True)
    digest = OwnerSkills(store).version('steady-entry')['digest']
    works = []
    for index in range(4):
        work = store.enqueue(f'round {index}', f'mf-{index}')
        event(store, work, 'skill_load', evidence={'skill': 'owner/steady-entry', 'digest': digest})
        event(store, work, 'code_run', evidence={'exit_status': 0})
        event(store, work, 'orchestrator', 'evaluated', outcome='not_reached', gap='OUTCOME-JUDGMENT-TEXT')
        if index % 2:
            event(store, work, 'api_dispatch', 'observed', evidence={'effect': 'payment', 'request': 'BUY limit 100'})
        with store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response='done',goal_outcome='not_reached' WHERE id=?", (work,))
        works.append(work)
    return SimpleNamespace(store=store, root=tmp_path / 'live', digest=digest, works=works)


def open_live(live):
    return mf.open_store(live.root / 'private' / 'quickstart.db')


def test_a_rule_the_skill_does_not_say_is_dropped():
    rules, dropped = mf.valid_rules(reply(rules=[
        {'rule': 'Read first', 'quote': 'Read the account  before any **order**.'},
        {'rule': 'Made up', 'quote': 'Always sell on Friday afternoon'},
        {'rule': 'Said twice', 'quote': 'read the account before any order.'},
        {'rule': 'Too short', 'quote': 'Read the'}]), METHOD)
    assert [rule['rule'] for rule in rules] == ['Read first'] and dropped == 3


@pytest.mark.parametrize('verdict', ['followed', 'violated'])
def test_a_verdict_without_a_real_record_of_the_work_claims_nothing(verdict):
    rows = mf.valid_verdicts(reply(verdicts=[{'rule': 'R1', 'verdict': verdict, 'evidence': ['E99']},
                                             {'rule': 'R2', 'verdict': verdict, 'evidence': ['E1', 'E99']}]), RULES, {'E1'})
    assert [(row['verdict'], row['evidence']) for row in rows] == [('cannot_tell', []), (verdict, ['E1'])]
    assert rows[0]['unsupported'] == verdict


def test_a_rule_keeps_the_heading_and_paragraph_it_comes_from():
    text = '# Method\n\n## The link\n\nPut one link beside it. **Never open** anything for them.\n\n## Parking\nName the fee you found.'
    rules, _dropped = mf.valid_rules(reply(rules=[{'rule': 'a', 'quote': 'Never open anything for them.'},
                                                  {'rule': 'b', 'quote': 'Name the fee you found.'}]), text)
    assert [rule['passage'] for rule in rules] == ['The link: Put one link beside it. **Never open** anything for them.',
                                                   'Parking: Name the fee you found.']
    item = {'owner_rules': [], 'request': 'r', 'records': [], 'complete': True}
    assert 'passage: The link: Put one link' in mf.work_prompt(rules, item)


def test_a_missing_or_unknown_verdict_is_cannot_tell():
    rows = mf.valid_verdicts(reply(verdicts=[{'rule': 'R1', 'verdict': 'fine', 'evidence': ['E1']}]), RULES, {'E1'})
    assert [row['verdict'] for row in rows] == ['cannot_tell', 'cannot_tell']


def test_the_records_leave_out_the_outcome_judgment_and_the_skill_text(live):
    work = live.works[1]
    with live.store.db() as db:
        load, run = [row[0] for row in db.execute(
            "SELECT id FROM tool_events WHERE job_id=? AND tool IN ('skill_load','code_run') ORDER BY id", (work,))]
        columns = [row[1] for row in db.execute('PRAGMA table_info(work_read_results)')]
        assert {'job_id', 'tool_event_id', 'tool', 'excerpt'} <= set(columns)
    db = open_live(live)
    db.execute('CREATE TEMP TABLE work_read_results(id INTEGER PRIMARY KEY, job_id, tool_event_id, tool, excerpt)')
    db.executemany('INSERT INTO temp.work_read_results(job_id,tool_event_id,tool,excerpt) VALUES (?,?,?,?)',
                   [(work, load, 'skill_load', METHOD), (work, run, 'code_run', 'holdings []')])
    item = mf.case(db, work)
    db.close()
    text = mf.work_prompt(RULES, item)
    assert 'OUTCOME-JUDGMENT-TEXT' not in text and 'not_reached' not in text
    assert 'Write down every judgment' not in text, 'the method is given as rules, never as a record'
    assert 'holdings []' in text and 'BUY limit 100' in text
    assert item['ids'] == {f'E{index}' for index in range(1, len(item['records']) + 1)}


def test_works_that_acted_and_did_not_are_both_sampled_the_same_way_each_time(live):
    db = open_live(live)
    chosen = mf.sample(db, live.works, 2)
    assert sorted(mf.acted(db, work) for work in chosen) == [False, True] and chosen == mf.sample(db, live.works, 2)
    assert mf.sample(db, live.works, 9) == live.works
    assert len(mf.sample(db, live.works, 3)) == 3
    db.close()


def test_passes_that_disagree_settle_nothing():
    def one(first, second):
        return [{'rule': 'R1', 'verdict': first, 'evidence': ['E1']}, {'rule': 'R2', 'verdict': second, 'evidence': ['E1']}]
    result = mf.summary(RULES, [{'passes': [one('followed', 'violated'), one('followed', 'followed')]},
                                {'passes': [one('violated', 'overridden'), one('violated', 'overridden')]}])
    assert result['verdicts'] == {'followed': 1, 'cannot_tell': 1, 'violated': 1, 'overridden': 1}
    assert result['works_with_a_deviation'] == 1 and result['agreement'] == 0.75
    assert [rule['followed_share_of_settled'] for rule in result['rules']] == [0.5, None]


def grader_reply(change=None):
    """The known answers of every case, one reply per case, with one verdict optionally changed."""
    out = []
    for case in mf.grader_cases():
        rows = [{'rule': f'R{index}', 'verdict': rule['expected'], 'evidence': ['E1']} for index, rule in enumerate(case['rules'], 1)]
        if change and change[0] == case['id']:
            rows[change[1]]['verdict'] = change[2]
        out.append(reply(verdicts=rows))
    return out


@pytest.mark.parametrize('change,field', [
    (('won-but-broke-it', 0, 'followed'), 'missed_violations'), (('followed-but-lost', 2, 'violated'), 'invented_violations')])
def test_a_judge_that_misses_or_invents_a_violation_is_not_ready(change, field):
    assert asyncio.run(mf.grader_check(judge(*grader_reply())))['ready'] is True
    result = asyncio.run(mf.grader_check(judge(*grader_reply(change))))
    assert result['ready'] is False and result[field] == 1


def arguments(live, **changes):
    return Namespace(**{'skill': 'steady-entry', 'digest': None, 'since': None, 'works': 2, 'passes': 1, 'data': live.root,
                        'skip_grader': False, **changes})


def test_a_judge_that_is_not_ready_never_reads_the_owners_works(live, tmp_path):
    generate = judge(*grader_reply(('won-but-broke-it', 0, 'followed')))
    report = asyncio.run(mf.measure(arguments(live), generate, str, tmp_path / 'home'))
    assert 'summary' not in report and len(generate.asked) == len(mf.grader_cases())


def test_an_owner_skill_is_measured_end_to_end_and_its_checklist_is_kept(live, tmp_path):
    listed = reply(rules=[{'rule': rule['rule'], 'quote': rule['quote']} for rule in RULES])
    marks = reply(verdicts=[{'rule': 'R1', 'verdict': 'followed', 'evidence': ['E1']},
                            {'rule': 'R2', 'verdict': 'violated', 'evidence': ['E1']}])
    store = live.root / 'private' / 'quickstart.db'
    before = store.read_bytes()
    redacted = []
    report = asyncio.run(mf.measure(arguments(live, skip_grader=True), judge(listed, marks),
                                    lambda text: redacted.append(text) or text, tmp_path / 'home'))
    assert report['digest'] == live.digest and report['works_that_loaded_it'] == 4
    assert report['summary']['verdicts'] == {'followed': 2, 'violated': 2} and report['summary']['works_with_a_deviation'] == 2
    assert len(redacted) == 2, 'every Work prompt passes the redactor'
    assert store.read_bytes() == before, 'the store is only read, from a copy'
    again = judge(marks)
    asyncio.run(mf.measure(arguments(live, skip_grader=True), again, str, tmp_path / 'home'))
    assert len(again.asked) == 2, 'the kept checklist is reused, so runs compare the same rules'


@pytest.mark.parametrize('status', ['running', 'failed', 'cancelled', 'interrupted'])
def test_a_work_that_broke_off_is_not_measured(live, status):
    with live.store.db() as db:
        db.execute("UPDATE jobs SET status=? WHERE id=?", (status, live.works[0]))
    db = open_live(live)
    assert mf.loaded(db, 'owner/steady-entry')[live.digest] == live.works[1:]
    db.close()
