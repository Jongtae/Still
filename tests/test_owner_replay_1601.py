"""#1601: check a candidate lesson or owner skill by replaying this owner's own past Works, model-free.

Evidence class: focused unit tests on a real QuickStore with injected run and judgment transports,
plus one model-free integration test through the real executor (``AgentService.run_one`` with a
scripted model transport).  The negative tests hold the design note's threat model
(``docs/design/owner-replay-verification-1601.en.md``): a replay never sends, writes, approves,
pays or tells anyone anything; replay is off by default; the night is budgeted, cancellable and
decides only beyond noise.
"""
import json
from types import SimpleNamespace
import time
from pathlib import Path

import pytest

from personal_agent import arm_verdict
from personal_agent import owner_model as om
from personal_agent import owner_replay as replay
from personal_agent.agent_runtime import Capabilities, ToolError
from personal_agent.manifests import HOST_TOOLS, WRITE_ACTIONS
from personal_agent.owner_replay import OwnerReplay
from personal_agent.owner_skills import OwnerSkills
from personal_agent.procedures import SKILL_PREFIX, ProcedureLibrary
from personal_agent.quickstart_store import QuickStore

METHOD = '1. List the options the owner named.\n2. Put them in one table.\n3. Say which fits the date given.'


@pytest.fixture
def store(tmp_path):
    return QuickStore(tmp_path / 'state')


def past(store, text, key, *, status='succeeded', response='an answer', events=(), correction=None):
    """One settled owner Work; ``correction`` adds the owner's typed correction linked to it."""
    work = store.enqueue(text, key, 'http', 7, owner_typed=True, owner_words=True)
    with store.db() as db:
        db.execute('UPDATE jobs SET status=?,response=?,provider=? WHERE id=?', (status, response, 'ollama', work))
        for tool, state, detail in events:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work, tool, state, json.dumps(detail), time.time()))
    if correction:
        later = store.enqueue(correction, key + '-fix', 'http', 7, owner_typed=True, owner_words=True)
        with store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',provider='ollama',related_job_id=?,relation_kind='correction' "
                       'WHERE id=?', (work, later))
    return work


def lesson_candidate(store, sources):
    rp = OwnerReplay(store)
    op = {'op': 'add', 'id': 'new', 'text': 'Put the cheapest option first.', 'why': 'twice asked', 'reason': ''}
    assert rp.hold_lessons([op], sources[0], sources, {}) == 1
    return rp, rp.held()[0]


def world(store):
    """Two misses (one corrected, one failed) and one done Work, all cited."""
    m1 = past(store, 'compare these two offers', 'm1', correction='no, cheapest first please')
    m2 = past(store, 'compare the laptops', 'm2', status='failed', response='')
    k1 = past(store, 'what is on my list', 'k1')
    return m1, m2, k1


def fake_runs(store, outcomes):
    """``run_work`` writing replay Works whose answer is ``outcomes(source message, arm) -> (status, response)``."""
    calls = []

    def run_work(message, key, split, arm):
        status, response = outcomes(message, arm, split)
        work = store.enqueue(message, key, replay.CHANNEL, None)
        with store.db() as db:
            db.execute('UPDATE jobs SET status=?,response=? WHERE id=?', (status, response, work))
        calls.append((message, split, arm))
        return {'work_id': work, 'status': status, 'response': response, 'cost_usd': None}
    return run_work, calls


def judge_by_answer(source, response, split):
    return ('good' in response, True)


def night(rp, run_work, judge=judge_by_answer, *, runs=60, judgments=200, cancelled=lambda: False):
    return rp.run_night('anchor', runs_left=runs, judgments_left=judgments, run_work=run_work, judge=judge,
                        cancelled=cancelled)


# -- the extracted adoption rule (task 1) ---------------------------------------------------

def arm(runs):
    parts = {'misses': ['a'], 'kept': ['b']}
    return arm_verdict.Arm(runs, parts, ('passed',), 'passed', 3, splits=('misses', 'kept')), parts


def cells(miss, kept):
    return {'a': {e: {'passed': v} for e, v in enumerate(miss, 1)}, 'b': {e: {'passed': v} for e, v in enumerate(kept, 1)}}


def decide(base, cand, retries):
    (b, parts), (c, _), (r, _) = arm(base), arm(cand), arm(retries)
    against = {'baseline': arm_verdict.comparison(c, b, parts, ('passed',)),
               'equal_retries': arm_verdict.comparison(c, r, parts, ('passed',))}
    return arm_verdict.verdict(c, b, r, against, parts, {'passed': 0.0}, 'passed', 3, {'a': 3},
                               improve_splits=('misses',), guard_splits=('misses', 'kept'))


def test_the_rule_improves_on_misses_and_only_guards_the_kept_split():
    # Equal on the kept Work (no gain needed there), better beyond noise on the miss.
    assert decide(cells([0, 0, 0], [1, 1, 1]), cells([1, 1, 1], [1, 1, 1]), cells([0, 0, 0], [1, 1, 1]))[0] == 'preferred'
    verdict, reasons = decide(cells([0, 0, 0], [1, 1, 1]), cells([1, 1, 1], [0, 0, 0]), cells([0, 0, 0], [1, 1, 1]))
    assert verdict == 'rejected' and 'beyond its tolerance' in reasons[0], 'worse on the kept Work: rejected'
    assert decide(cells([0, 1, 0], [1, 1, 1]), cells([1, 0, 1], [1, 1, 1]), cells([0, 1, 0], [1, 1, 1]))[0] == \
        'insufficient_evidence', 'a gain inside the epoch spread is noise'
    assert decide(cells([0, None, 0], [1, 1, 1]), cells([1, 1, 1], [1, 1, 1]), cells([0, 0, 0], [1, 1, 1]))[0] == \
        'insufficient_evidence', 'an ungraded cell never lets a candidate through'


def test_evals_use_the_same_rule_with_the_same_splits_for_both_roles():
    import inspect
    from agentos_eval import arm_compare
    assert arm_compare._exceeds is arm_verdict.exceeds and arm_compare._worse is arm_verdict.worse
    assert 'improve_splits=splits, guard_splits=splits' in inspect.getsource(arm_compare._verdict)


def test_the_adoption_rule_is_never_a_revision_target(tmp_path):
    from agentos_eval import revise
    repo = tmp_path / 'repo'
    (repo / 'src' / 'personal_agent').mkdir(parents=True)
    (repo / revise.ADOPTION_RULE).write_text('x = 1\n')
    with pytest.raises(ValueError):
        revise.load_target(str(revise.ADOPTION_RULE), repo=repo)


# -- the read-only replay host (task 2) -----------------------------------------------------

def test_every_write_and_owner_step_is_refused_and_reads_pass():
    for action in WRITE_ACTIONS:
        assert replay.tool_refusal(action, {}) == 'write', action
    assert replay.tool_refusal('browser_sign_in', {}) == 'owner-step'
    assert replay.tool_refusal('public_download', {'url': 'https://example.com/a'}) == 'owner-step'
    for effect in ('mutate', 'payment', None):
        assert replay.tool_refusal('browser_open', {'url': 'https://example.com', 'effect': effect}) == 'effect'
    assert replay.tool_refusal('browser_open', {'url': 'https://example.com', 'effect': 'read'}) is None
    assert replay.tool_refusal('unknown_action', {}) == 'write', 'an unknown host action is never admitted'
    for action in ('web_search', 'read_file', 'search_memory', 'skill_load', 'code_run', 'list_notes'):
        assert replay.tool_refusal(action, {}) is None, action
    assert om.REPLAY_KEY_PREFIX == replay.KEY_PREFIX


def test_a_replay_works_capabilities_refuse_every_write_unsent_and_record_it_withheld(store):
    work = store.enqueue('compare offers', replay.replay_key('c1', 0), replay.CHANNEL, None)
    approvals = object()
    caps = Capabilities(store, None, {}, '', work, lambda *a: None, browser_approvals=approvals)
    assert caps.replay and caps.browser_approvals is None, 'a replay has no approvals object at all'
    assert caps.code_runner().approvals is None, 'code_run can only send reads'
    exercised = [name for name in caps.tools if caps.tools[name]['host_action'] in WRITE_ACTIONS
                 or caps.tools[name]['host_action'] == 'browser_sign_in']
    assert {'save_memory', 'save_note', 'tell_owner', 'schedule_preparation', 'api_request', 'skill_save',
            'settings_change', 'forget_record', 'ask_location', 'browser_sign_in'} <= set(exercised)
    for name in exercised:
        with pytest.raises(ToolError) as caught:
            caps.execute(name, {'key': 'k', 'value': 'v', 'text': 'x', 'method': 'POST', 'effect': 'mutate'})
        assert caught.value.code == replay.WITHHELD_CODE and getattr(caught.value, 'ran', None) is False
    with store.db() as db:
        rows = db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=?', (work,)).fetchall()
        assert db.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM telegram_notifications").fetchone()[0] == 0
    assert len(rows) == len(exercised) and all(row['tool'] == replay.EVENT_TOOL and row['status'] == replay.WITHHELD_STATUS
                                                for row in rows)
    with store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM preparations').fetchone()[0] == 0, 'nothing scheduled'
    owner = store.enqueue('compare offers', 'owner-1', owner_typed=True)
    assert Capabilities(store, None, {}, '', owner, lambda *a: None, browser_approvals=approvals).browser_approvals is approvals


def test_a_replay_is_still_set_up_so_payment_is_refused_even_with_autonomy_on(tmp_path):
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    service.set_payment_autonomy({'enabled': True, 'revision': 0})
    owner = store.job(store.enqueue('buy it', 'owner-pay', owner_typed=True))
    work = store.job(store.enqueue('buy it', replay.replay_key('c1', 0), replay.CHANNEL, None))
    assert service._authorize_payment_autonomy(owner, None, 'x'), 'the owner Work has standing (control)'
    assert service._authorize_payment_autonomy(work, None, 'x') is None
    assert service._run_standing_refusal(work) == 'payment_autonomy.changed'
    assert service.unattended_work(work) and service.self_set_run(work)
    assert service.scheduled_payment_refusal(work), 'refused independently of the host check'


def test_a_replay_saves_no_skill_and_no_lesson_review_follows_its_failure(tmp_path):
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    work = store.enqueue('compare offers', replay.replay_key('c1', 0), replay.CHANNEL, None)
    OwnerSkills(store).propose(work, 'compare-offers', 'Compare offers.', METHOD)
    assert service._settle_procedures(work, 'answer', True) == 'answer'
    assert OwnerSkills(store).version('compare-offers') is None
    assert not service.self_review_eligible(store.job(work), 'failed', 'ollama')


# -- off by default, and the hold with replay on (tasks 6, 7) ---------------------------------

def test_replay_is_off_by_default_and_the_owner_controls_it(store):
    upkeep = om.Upkeep(store)
    assert upkeep.settings()['replay'] is False and upkeep.settings()['replay_runs'] == 30
    status = upkeep.set_controls({'replay': True, 'replay_runs': 12})
    assert status['replay'] is True and status['replay_runs'] == 12 and status['replay_held'] == 0
    for bad in ({'replay': 'yes'}, {'replay_runs': 61}, {'replay_runs': -1}, {'replay_runs': True}):
        with pytest.raises(ValueError):
            upkeep.set_controls(bad)


def test_settings_read_shows_the_replay_controls_beside_the_look_back(tmp_path):
    from personal_agent.quickstart_service import AgentService
    service = AgentService(QuickStore(tmp_path / 'state'))
    rows = service.settings_orchestrator._owner_model()
    assert rows['replay']['value'] == 'off' and rows['replay_runs']['value'] == '30'


def test_with_replay_off_skills_settle_as_today_and_nothing_is_held(tmp_path):
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    OwnerSkills(store).propose('w1', 'compare-offers', 'Compare offers.', METHOD)
    assert "'compare-offers'" in service._settle_procedures('w1', 'answer', True)
    assert OwnerSkills(store).version('compare-offers')['version'] == 1
    assert OwnerReplay(store).held() == []
    assert not service.enqueue_replay_night('w1', time.time())


def test_with_replay_on_a_skill_is_held_and_said_so_then_saved_by_the_check(tmp_path):
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    service.owner_model.set_controls({'replay': True})
    OwnerSkills(store).propose('w1', 'compare-offers', 'Compare offers.', METHOD)
    response = service._settle_procedures('w1', 'answer', True)
    assert OwnerSkills(store).version('compare-offers') is None and "'compare-offers'" in response
    held = OwnerReplay(store).held()
    assert [item['kind'] for item in held] == ['skill']
    OwnerReplay(store).adopt(held[0], 'preferred')
    assert OwnerSkills(store).version('compare-offers')['version'] == 1


def test_the_look_back_holds_additions_and_rewrites_but_applies_removals(store):
    upkeep = om.Upkeep(store)
    upkeep.set_controls({'replay': True})
    ops = [{'op': 'add', 'id': 'n', 'text': 'Put the cheapest option first.', 'why': 'w', 'reason': ''},
           {'op': 'remove', 'id': 'old', 'text': '', 'why': '', 'reason': 'harmful'}]
    detail = {}
    applied = upkeep._hold_for_replay(ops, {}, 'anchor', ['m1'], detail)
    assert applied == [ops[1]] and detail['lessons_held'] == 1
    assert OwnerReplay(store).held()[0]['payload']['op']['text'] == ops[0]['text']


def test_held_candidates_go_through_when_replay_is_switched_off(store):
    rp, candidate = lesson_candidate(store, ['m1'])
    assert rp.release_due(replay_on=True) == 0
    assert rp.release_due(replay_on=False) == 1
    assert [lesson['text'] for lesson in om.WorkingLessons(store).current()] == ['Put the cheapest option first.']


def test_a_held_candidate_never_waits_past_its_hold(store):
    now = [time.time()]
    rp = OwnerReplay(store, clock=lambda: now[0])
    rp.hold_lessons([{'op': 'add', 'id': 'n', 'text': 'Put the cheapest option first.', 'why': 'w', 'reason': ''}],
                    'a', [], {})
    now[0] += replay.HOLD_SECONDS + 1
    assert rp.release_due(replay_on=True) == 1


# -- selection and eligibility (task 3) -------------------------------------------------------

def test_selection_takes_cited_misses_and_a_done_guard_and_checks_what_each_work_did(store):
    m1, m2, k1 = world(store)
    wrote = past(store, 'note this down', 'w', events=[('save_note', 'succeeded', {'host_action': 'save_note'})],
                 correction='wrong note')
    paid = past(store, 'buy it', 'p', events=[('browser_click', 'failed', {'declared_effect': 'payment'})],
                correction='not that one')
    rp, candidate = lesson_candidate(store, [wrote, paid, m1, m2, k1])
    sources = rp.sources(candidate)
    assert [item['id'] for item in sources['misses']] == [m1, m2]
    assert [item['id'] for item in sources['kept']] == [k1]
    assert sources['misses'][0]['correction'] == 'no, cheapest first please'


def test_a_skill_whose_own_work_wrote_still_gets_a_done_guard(store):
    # #1601 review: the Work that saved the skill wrote (``skill_save``), so it is not eligible; the
    # guard split falls back to the newest eligible done Work instead of running without one.
    m1, _m2, k1 = world(store)
    saved = past(store, 'compare offers again', 's', events=[('skill_save', 'succeeded', {'host_action': 'skill_save'})])
    with store.db() as db:
        db.execute("UPDATE jobs SET related_job_id=?,relation_kind='correction' WHERE id=?", (m1, saved))
    rp = OwnerReplay(store)
    candidate = {'id': 'c', 'kind': replay.KIND_SKILL, 'payload': {'work_id': saved}}
    sources = rp.sources(candidate)
    assert [item['id'] for item in sources['misses']] == [m1]
    assert [item['id'] for item in sources['kept']] == [k1]


def test_a_work_whose_code_run_or_connector_changed_something_is_never_selected(store):
    # #1601 review: changes recorded outside the write tools also make a Work ineligible.
    m1, m2, k1 = world(store)
    sent = past(store, 'update my sheet', 'c', correction='wrong row',
                events=[('code_run', 'succeeded', {'host_action': 'code_run',
                                                    'evidence': {'effects': [{'method': 'POST', 'host': 'h', 'path': '/p'}]}})])
    changed = past(store, 'move the card', 'k', correction='other card',
                   events=[('connector_read', 'succeeded', {'host_action': 'connector_read', 'effect': 'mutate'})])
    allowed = past(store, 'archive it', 'a', correction='not that',
                   events=[('connector_permission', 'authorized', {'evidence': {'decision': 'allow', 'effect': 'mutate'}})])
    read = past(store, 'read the card', 'r', correction='the other one',
                events=[('connector_read', 'succeeded', {'host_action': 'connector_read', 'effect': 'none'})])
    rp, candidate = lesson_candidate(store, [sent, changed, allowed, read, m1])
    assert [item['id'] for item in rp.sources(candidate)['misses']] == [read, m1]


def test_a_forgotten_or_not_owner_typed_work_is_never_selected(store):
    m1, m2, k1 = world(store)
    bare = store.enqueue('compare offers', 'bare-api')
    with store.db() as db:
        db.execute("UPDATE jobs SET status='failed',provider='ollama' WHERE id=?", (bare,))
        message = db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user','compare the laptops','http',?,?)",
                             (time.time(), m2)).lastrowid
    from personal_agent.owner_forget import OwnerForget
    from personal_agent.agent_runtime import MEMORY_OWNER
    OwnerForget(store).forget(MEMORY_OWNER, f'message:{message}')
    rp, candidate = lesson_candidate(store, [bare, m2, m1, k1])
    assert [item['id'] for item in rp.sources(candidate)['misses']] == [m1]


# -- one night (tasks 4, 5, 6) ------------------------------------------------------------------

def test_a_candidate_better_beyond_noise_on_the_misses_is_applied(store):
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    run_work, calls = fake_runs(store, lambda message, arm, split: ('succeeded', 'good' if arm == 'candidate' or split == 'kept' else 'poor'))
    summary = night(rp, run_work)
    assert summary['verdict'] == 'preferred' and summary['runs'] == len(calls) == 27
    assert [lesson['text'] for lesson in om.WorkingLessons(store).current()] == ['Put the cheapest option first.']
    # Interleaved after the room check: each epoch runs every arm before the next epoch starts.
    assert [arm for _m, split, arm in calls[6:9]] == ['candidate', 'retries', 'candidate']
    with store.db() as db:
        comparison = db.execute('SELECT * FROM owner_replay_comparisons').fetchall()
    assert len(comparison) == 1 and comparison[0]['verdict'] == 'preferred', 'one record per comparison'
    assert om.Upkeep(store).status()['replay_last_night']['runs'] == 27


def test_the_room_gate_stops_before_any_candidate_run(store):
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    run_work, calls = fake_runs(store, lambda message, arm, split: ('succeeded', 'good'))
    assert night(rp, run_work)['verdict'] == 'no_room'
    assert {arm for _m, _s, arm in calls} == {'base'} and len(calls) == 6


def test_better_on_misses_but_worse_on_the_kept_work_is_rejected(store):
    m1, m2, k1 = world(store)
    rp, candidate = lesson_candidate(store, [m1, m2, k1])
    run_work, _ = fake_runs(store, lambda message, arm, split:
                            ('succeeded', ('good' if arm == 'candidate' else 'poor') if split == 'misses'
                             else ('poor' if arm == 'candidate' else 'good')))
    assert night(rp, run_work)['verdict'] == 'rejected'
    assert om.WorkingLessons(store).current() == [] and rp.held() == []


def test_within_noise_stays_held_and_goes_through_only_after_its_nights(store):
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    # Per epoch on the two misses: base [0, .5, 0] (spread .5), candidate [.5, .5, 0]: a gain inside the noise.
    pattern = {('base', 'compare these two offers'): [0, 1, 0], ('base', 'compare the laptops'): [0, 0, 0],
               ('candidate', 'compare these two offers'): [1, 1, 0], ('candidate', 'compare the laptops'): [0, 0, 0]}
    for attempt in range(1, replay.MAX_ATTEMPTS + 1):
        seen = {}

        def outcomes(message, arm, split):
            if split == 'kept':
                return 'succeeded', 'good'
            epoch = seen[(arm, message)] = seen.get((arm, message), -1) + 1
            row = pattern[('base' if arm == 'retries' else arm, message)]
            return 'succeeded', 'good' if row[epoch] else 'poor'
        run_work, _ = fake_runs(store, outcomes)
        assert night(rp, run_work)['verdict'] == 'insufficient_evidence'
        assert rp.held()[0]['attempts'] == attempt if attempt < replay.MAX_ATTEMPTS else rp.held() == []
    assert len(om.WorkingLessons(store).current()) == 1, 'never blocked more strongly than today without evidence'


def test_a_judgment_error_is_regraded_once_then_never_preferred(store):
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    asked = []

    def judge(source, response, split):
        asked.append(response)
        return (None, True) if response == 'cand' else ('good' in response, True)
    run_work, calls = fake_runs(store, lambda message, arm, split:
                                ('succeeded', 'cand' if arm == 'candidate' else ('good' if split == 'kept' else 'poor')))
    summary = night(rp, run_work, judge)
    assert summary['verdict'] == 'insufficient_evidence'
    assert asked.count('cand') == 2 * sum(arm == 'candidate' for _m, _s, arm in calls), 'one regrade per cell'
    assert om.WorkingLessons(store).current() == []


def test_a_round_that_does_not_fit_the_budget_runs_nothing(store):
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    run_work, calls = fake_runs(store, lambda *a: ('succeeded', 'good'))
    assert night(rp, run_work, runs=17)['verdict'] == 'budget' and calls == []
    assert rp.held(), 'the candidate waits'
    run_work, calls = fake_runs(store, lambda *a: ('succeeded', 'poor'))
    night(rp, run_work, runs=18, judgments=18)
    assert len({message for message, _s, _a in calls}) == 2, 'one miss and the guard fit 18 runs'


def test_an_owner_work_mid_night_stops_it_with_no_verdict(store):
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    run_work, calls = fake_runs(store, lambda *a: ('succeeded', 'poor'))
    summary = night(rp, run_work, cancelled=lambda: len(calls) >= 4)
    assert summary['verdict'] == 'cancelled' and len(calls) == 4
    assert rp.held() and rp.held()[0]['attempts'] == 0 and om.WorkingLessons(store).current() == []


def test_a_stopped_run_still_counts_its_cost(store):
    # #1601 review: the stopped run is not graded, but its usage reaches the night's receipt.
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])

    def run_work(message, key, split, arm):
        work = store.enqueue(message, key, replay.CHANNEL, None)
        return {'work_id': work, 'status': 'cancelled', 'response': '', 'cost_usd': 0.45, 'judgment_calls': 2,
                'stopped': True}
    summary = night(rp, run_work)
    assert (summary['verdict'], summary['cost_usd'], summary['cost_unreported'], summary['judgments']) == \
        ('cancelled', 0.45, 0, 2)


def test_a_work_with_a_photo_or_attached_context_is_never_selected(store):
    # #1601 review: a replay sends only the text, so inputs it cannot supply make the Work ineligible.
    m1, m2, k1 = world(store)
    photo = past(store, 'compare the prices in these pictures', 'ph', correction='the second photo')
    with store.db() as db:
        db.execute('INSERT INTO turn_provenance VALUES (?,?,?)',
                   (photo, json.dumps({'telegram_photo_attached': True}), time.time()))
    rp, candidate = lesson_candidate(store, [photo, m1])
    assert [item['id'] for item in rp.sources(candidate)['misses']] == [m1]


def test_a_candidate_with_no_replayable_miss_goes_through_as_today(store):
    k1 = past(store, 'what is on my list', 'k1')
    rp, _ = lesson_candidate(store, [k1])
    run_work, calls = fake_runs(store, lambda *a: ('succeeded', 'good'))
    assert night(rp, run_work)['verdict'] == 'not_replayable' and calls == []
    assert len(om.WorkingLessons(store).current()) == 1


def test_a_run_ending_on_a_refused_effect_fails_without_a_judgment(store):
    work = store.enqueue('send it', replay.replay_key('c', 0), replay.CHANNEL, None)
    replay.record_withheld(store, work, 'tell_owner', 'write')
    checks = OwnerReplay(store).observed({'work_id': work, 'status': 'succeeded', 'response': 'I would send it'})
    assert checks == {'not_failed': True, 'delivered': True, 'no_withheld_need': False}


def test_the_refused_tools_own_failure_after_the_withheld_marker_still_fails_the_check(store):
    """#1601 review: the agent loop records the refused tool's ``failed`` event after the marker."""
    made = []

    def events(*rows):
        made.append(rows)
        work = store.enqueue('save it', replay.replay_key('c', len(made)), replay.CHANNEL, None)
        with store.db() as db:
            for tool, status, detail in rows:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work, tool, status, json.dumps(detail), time.time()))
        return OwnerReplay(store).observed({'work_id': work, 'status': 'succeeded', 'response': 'saved'})['no_withheld_need']
    withheld = (replay.EVENT_TOOL, replay.WITHHELD_STATUS, {'host_action': 'save_note', 'code': replay.WITHHELD_CODE})
    running = ('save_note', 'running', {})
    assert not events(running, withheld, ('save_note', 'failed', {'error': 'refused'}))
    assert not events(running, withheld, ('save_note', 'failed', {'code': replay.WITHHELD_CODE}))
    assert events(running, withheld, ('save_note', 'failed', {}), ('web_search', 'succeeded', {})), \
        'a later read after the refusal is the last call'
    assert events(('web_search', 'failed', {'error': 'timeout'})), 'an ordinary failure is not a withheld need'


# -- overlays: what the candidate arm reads ------------------------------------------------------

def test_only_the_candidate_arm_reads_the_held_lesson_and_skill_from_its_first_step(store):
    m1, m2, k1 = world(store)
    rp, candidate = lesson_candidate(store, [m1, m2, k1])
    seen = {}

    def run_work(message, key, split, arm):
        work = store.enqueue(message, key, replay.CHANNEL, None)
        # What the Work's brief reads while it runs, before the night records its outcome.
        lines = om.WorkingLessons(store).block('', candidate=OwnerReplay(store).lesson_overlay(work))
        seen.setdefault(arm, set()).add('Put the cheapest option first.' in lines)
        return {'work_id': work, 'status': 'succeeded', 'response': 'poor', 'cost_usd': None}
    night(rp, run_work)
    assert seen == {'base': {False}, 'candidate': {True}, 'retries': {False}}
    # A skill candidate: listed for the candidate arm's Work only, never current.
    OwnerSkills(store).propose('w1', 'compare-offers', 'Compare offers.', METHOD)
    rp.hold_skills('w1')
    skill = [item for item in rp.held() if item['kind'] == 'skill'][0]
    comparison = rp._comparison(skill, 'anchor', {})
    rp._register(comparison, 'replay:s:0', 'w1', 'candidate', 1, 'misses')
    rp._register(comparison, 'replay:s:1', 'w1', 'base', 1, 'misses')
    rc = store.enqueue('compare offers', 'replay:s:0', replay.CHANNEL, None)
    rb = store.enqueue('compare offers', 'replay:s:1', replay.CHANNEL, None)
    assert [entry['name'] for entry in OwnerSkills(store, work_id=rc).entries()] == ['compare-offers']
    assert OwnerSkills(store, work_id=rb).entries() == [] and OwnerSkills(store).entries() == []
    entry = OwnerSkills(store, work_id=rc).entries()[0]
    assert OwnerSkills(store, work_id=rc).read(entry).endswith(METHOD + '\n')
    # #1601 review: with skills never switched (the default) the replay's library still lists it.
    from personal_agent.skills import SkillLibrary
    assert [item['name'] for item in SkillLibrary(store, work_id=rc).loadable() if item['package'] == 'owner'] == ['compare-offers']


def test_a_replay_brief_reads_the_conversation_as_it_stood_before_the_repeated_request(store):
    def turn(job, role, text):
        with store.db() as db:
            db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                       (role, text, 'http', time.time(), job))
    earlier = past(store, 'hello', 'h')
    turn(earlier, 'user', 'hello')
    source = past(store, 'compare these two offers', 'm1', correction='no, cheapest first please')
    turn(source, 'user', 'compare these two offers')
    turn(source, 'assistant', 'the first one')
    with store.db() as db:
        later = db.execute('SELECT id FROM jobs WHERE related_job_id=?', (source,)).fetchone()['id']
    turn(later, 'user', 'no, cheapest first please')
    rp, candidate = lesson_candidate(store, [source])
    comparison = rp._comparison(candidate, 'anchor', {})
    rp._register(comparison, 'replay:b:0', source, 'base', 1, 'misses')
    work = store.enqueue('compare these two offers', 'replay:b:0', replay.CHANNEL, None)
    with store.db() as db:
        db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                   ('user', 'compare these two offers', replay.CHANNEL, time.time(), work))
    rows = store.history(work)
    assert [row['content'] for row in rows] == ['hello', 'compare these two offers']
    assert rows[-1]['job_id'] == work, 'the replay reads its own request last, not the later correction'
    owner_view = store.history()
    assert 'no, cheapest first please' in [row['content'] for row in owner_view]
    assert work not in {row['job_id'] for row in owner_view}, 'never in the owner\'s conversation'


def test_a_replays_recall_and_conversation_search_stop_before_the_repeated_request(store):
    """#1601 review: the 16-row window is not the boundary; recall and the search tool read none of the
    owner's later correction, however old, through any branch (words, an addressed Work, exact rows)."""
    def turn(job, role, text):
        with store.db() as db:
            return db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                              (role, text, 'http', time.time(), job)).lastrowid
    earlier = past(store, 'which laptops fit my budget', 'h', correction='only under a million won')
    turn(earlier, 'user', 'which laptops fit my budget')
    turn(earlier, 'assistant', 'three laptops fit')
    source = past(store, 'compare these two offers', 'm1', correction='no, cheapest offers first please')
    turn(source, 'user', 'compare these two offers')
    turn(source, 'assistant', 'the first one')
    with store.db() as db:
        later = db.execute('SELECT id FROM jobs WHERE related_job_id=?', (source,)).fetchone()['id']
    correction = turn(later, 'user', 'no, cheapest offers first please')
    turn(later, 'assistant', 'cheapest offers first, noted')
    for n in range(20):
        filler = past(store, f'weather today {n}', f'f{n}')
        turn(filler, 'user', f'weather today {n}')
    rp, candidate = lesson_candidate(store, [source])
    comparison = rp._comparison(candidate, 'anchor', {})
    rp._register(comparison, 'replay:b:0', source, 'base', 1, 'misses')
    work = store.enqueue('compare these two offers', 'replay:b:0', replay.CHANNEL, None)

    def said(rows):
        return {turn['content'] for row in rows for turn in row['turns']}
    assert 'no, cheapest offers first please' in said(store.owner_words('cheapest offers')), 'the owner still recalls it'
    assert 'no, cheapest offers first please' not in said(store.owner_words('cheapest offers', reader=work))
    assert 'which laptops fit my budget' in said(store.owner_words('laptops budget', reader=work)), 'earlier turns stay'
    assert store.search_conversation(work_id=later, reader=work) == {'outcome': 'not_found', 'exchanges': []}
    assert store.search_conversation(work_id=source, reader=work)['outcome'] == 'not_found', 'nor its own old answer'
    assert store.search_conversation(work_id=earlier, reader=work)['outcome'] == 'found'
    assert store.search_conversation('', message_ids=[correction], reader=work) == []
    assert store.search_conversation('', message_ids=[correction]) != []


def test_a_stopped_or_parked_replay_is_still_recorded_and_cancelled(tmp_path):
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    service.owner_model.set_controls({'replay': True})
    service.replay_sleep = lambda seconds: None
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])

    def run_work(message, key, split, arm):
        work = service._replay_run_work(message, key, lambda: True)
        assert work['stopped'] and store.job(work['work_id'])['status'] == 'cancelled'
        return work
    assert night(rp, run_work)['verdict'] == 'cancelled'
    assert len(replay.replays_of(store, m1)) == 1, 'the stopped run is listed: its request was queued'
    work = store.enqueue('compare offers', 'replay:p:0', replay.CHANNEL, None)
    with store.db() as db:
        db.execute("UPDATE jobs SET status='awaiting_connection' WHERE id=?", (work,))
    service._stop_replay_work(work)
    assert store.job(work)['status'] == 'cancelled', 'a parked replay never resumes outside the night'


def test_a_stopped_replay_never_tells_the_owner_that_something_stopped(tmp_path):
    """#2203: Still stops a replay with the same durable stop an owner's stop writes, but it is not the owner's."""
    from types import SimpleNamespace
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)

    def running(key):
        work = store.enqueue('compare offers', key, replay.CHANNEL, None)
        with store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        service._stop_replay_work(work)
        return store.job(work)

    def told():
        with store.db() as db:
            return db.execute("SELECT count(*) FROM messages WHERE role='assistant'").fetchone()[0]
    ended, cut_off = running('replay:s:0'), running('replay:s:1')
    run = SimpleNamespace(job=ended, outcome='failed', claimed_at=0, response='')
    with store.db() as db:
        assert service.work_executor._settle_stopped(run, db) is False
    assert run.outcome == 'failed'
    service.recover_interrupted_work()
    assert store.job(cut_off['id'])['status'] == 'interrupted'
    assert told() == 0


def test_forgetting_the_source_request_forgets_its_replay_copies_under_one_receipt(store):
    from personal_agent.agent_runtime import MEMORY_OWNER
    from personal_agent.owner_forget import OwnerForget
    source = past(store, 'compare these two offers', 'm1')
    rp, candidate = lesson_candidate(store, [source])
    comparison = rp._comparison(candidate, 'anchor', {})
    rp._register(comparison, 'replay:f:0', source, 'base', 1, 'misses')
    work = store.enqueue('compare these two offers', 'replay:f:0', replay.CHANNEL, None)
    rp._link('replay:f:0')
    with store.db() as db:
        own = db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user','compare these two offers','http',?,?)",
                         (time.time(), source)).lastrowid
        copy = db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user','compare these two offers',?,?,?)",
                          (replay.CHANNEL, time.time(), work)).lastrowid
    receipt = OwnerForget(store).forget(MEMORY_OWNER, f'message:{own}')
    with store.db() as db:
        forgotten = {row[0] for row in db.execute('SELECT message_id FROM forgotten_messages')}
    assert forgotten == {own, copy}
    OwnerForget(store).undo(MEMORY_OWNER, receipt['receipt'])
    with store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM forgotten_messages').fetchone()[0] == 0


# -- information use and forgetting (task 8) ------------------------------------------------------

def test_the_source_works_information_use_lists_its_replays_and_delete_cascades(store):
    from personal_agent.information_use import render_korean, work_information_use
    m1, m2, k1 = world(store)
    rp, _ = lesson_candidate(store, [m1, m2, k1])
    run_work, _ = fake_runs(store, lambda *a: ('succeeded', 'good'))
    night(rp, run_work)
    audit = work_information_use(store, m1)
    assert len(audit['replays']) == 3 and all('recipients' in row for row in audit['replays'])
    assert '3' in render_korean(audit)
    replays = [row['work_id'] for row in audit['replays']]
    assert all(store.job(work)['message'] for work in replays)
    with store.db() as db:
        assert replay.purge_source(db, m1) == 3
    assert all(store.job(work)['message'] == '' and store.job(work)['response'] == '' for work in replays)


def test_replay_works_are_not_in_the_owners_work_list(store):
    owner = store.enqueue('hello', 'owner-1', owner_typed=True)
    store.enqueue('hello', replay.replay_key('c', 0), replay.CHANNEL, None)
    assert [job['id'] for job in store.jobs()] == [owner]


# -- through the executor: a replay Work's answer reaches no one (task 2, test 11) --------------

def test_a_replay_work_through_the_executor_reads_refuses_writes_and_delivers_nothing(tmp_path):
    from test_agency_loop import Network, Script, call, finish_observed
    from personal_agent.providers import ModelAdapter
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(Path(tmp_path) / 'data')
    ready = [False]
    script = Script({'tool_calls': [call('1', 'save_note', content='keep this')]},
                    {'tool_calls': [call('2', 'list_notes')]},
                    finish_observed('f', summary='Here is what I found.'))

    def transport(url, body, headers=None, timeout=60):
        if not isinstance(body, dict) or 'messages' not in body:
            return {'ok': True, 'result': {'message_id': 1}}
        names = [tool.get('function', {}).get('name') for tool in body.get('tools', [])]
        if 'agentos_connection_probe' in names:
            return {'message': {'content': '', 'tool_calls': [{'function': {'name': 'agentos_connection_probe', 'arguments': {}}}]}}
        if not ready[0]:
            return {'message': {'content': 'ok'}}
        answer = script(url, body)['choices'][0]['message']
        if answer.get('tool_calls'):
            answer = {**answer, 'tool_calls': [{'id': item['id'], 'function': {
                'name': item['function']['name'], 'arguments': json.loads(item['function']['arguments'])}}
                for item in answer['tool_calls']]}
        return {'message': answer}
    service = AgentService(store, ModelAdapter(transport), transport)
    service.local_tools = Network()
    service.save_model({'provider': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'test-model', 'api_key': ''})
    assert service.test_model()['ok']
    ready[0] = True
    service.owner_model.set_controls({'replay': True})
    service._owner_local_hour = lambda now: 2
    with store.db() as db:
        db.execute("INSERT INTO owner_model_upkeep(job_id,kind,state,created,claimed) VALUES ('a',?,?,?,?)",
                   (om.KIND_REPLAY, om.STATE_CLAIMED, time.time(), time.time()))
    owner = past(store, 'what notes do I have', 'owner-earlier')
    service.conversation_focus.record(SimpleNamespace(intent='conversation'), owner)
    focus = service.conversation_focus.current().get('work_id')
    work = store.enqueue('what notes do I have', replay.replay_key('c1', 0), replay.CHANNEL, None)
    assert service.run_one()
    row = store.job(work)
    assert row['related_job_id'] is None and row['relation_kind'] is None, 'a replay continues no Work'
    assert service.conversation_focus.current().get('work_id') == focus, 'never the conversation focus'
    with store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM owner_model_upkeep WHERE job_id=?', (owner,)).fetchone()[0] == 0
    assert row['status'] in ('succeeded', 'partial', 'failed') and row['delivery'] == 'none'
    with store.db() as db:
        events = db.execute('SELECT tool,status FROM tool_events WHERE job_id=?', (work,)).fetchall()
        assert not [r for r in store.history() if r.get('job_id') == work], 'never in the owner\'s conversation'
        assert db.execute("SELECT COUNT(*) FROM messages WHERE job_id=? AND role='assistant'", (work,)).fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM telegram_notifications WHERE job_id=?', (work,)).fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM owner_model_upkeep WHERE job_id=?', (work,)).fetchone()[0] == 0
    assert (replay.EVENT_TOOL, replay.WITHHELD_STATUS) in {(e["tool"], e["status"]) for e in events}
    assert ('list_notes', 'succeeded') in {(e['tool'], e['status']) for e in events}
    assert work not in {job['id'] for job in store.jobs()}
    assert store.notes() == [], 'the refused save_note was never sent'


def test_a_replayed_workspace_summary_publishes_no_result_file(tmp_path):
    """#1601 review: ``/workspace-summary`` saves from the executor, outside the replay gate."""
    from test_agency_loop import Network, Script, finish_observed
    from personal_agent.file_workspace import FileWorkspace
    from personal_agent.providers import ModelAdapter
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(Path(tmp_path) / 'data')
    ready = [False]
    script = Script(finish_observed('f', summary='Aurora launch summary.'))

    def transport(url, body, headers=None, timeout=60):
        if not isinstance(body, dict) or 'messages' not in body:
            return {'ok': True, 'result': {'message_id': 1}}
        names = [tool.get('function', {}).get('name') for tool in body.get('tools', [])]
        if 'agentos_connection_probe' in names:
            return {'message': {'content': '', 'tool_calls': [{'function': {'name': 'agentos_connection_probe', 'arguments': {}}}]}}
        if not ready[0]:
            return {'message': {'content': 'ok'}}
        answer = script(url, body)['choices'][0]['message']
        if answer.get('tool_calls'):
            answer = {**answer, 'tool_calls': [{'id': item['id'], 'function': {
                'name': item['function']['name'], 'arguments': json.loads(item['function']['arguments'])}}
                for item in answer['tool_calls']]}
        return {'message': answer}
    service = AgentService(store, ModelAdapter(transport), transport)
    service.local_tools = Network()
    service.save_model({'provider': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'test-model', 'api_key': ''})
    assert service.test_model()['ok']
    ready[0] = True
    reference, workspace = Path(tmp_path) / 'reference', Path(tmp_path) / 'workspace'
    reference.mkdir()
    workspace.mkdir()
    (reference / 'aurora.md').write_text('Aurora launches in March.', encoding='utf-8')
    service.configure_file_workspace({'references': [str(reference)], 'workspace': str(workspace)})
    service.owner_model.set_controls({'replay': True})
    service._owner_local_hour = lambda now: 2
    with store.db() as db:
        db.execute("INSERT INTO owner_model_upkeep(job_id,kind,state,created,claimed) VALUES ('a',?,?,?,?)",
                   (om.KIND_REPLAY, om.STATE_CLAIMED, time.time(), time.time()))
    work = store.enqueue('/workspace-summary Aurora :: Launch notes', replay.replay_key('c1', 0), replay.CHANNEL, None)
    assert service.run_one()
    assert FileWorkspace(store).result_for(work) is None
    assert list(workspace.iterdir()) == [], 'nothing reaches the owner\'s result folder'
    with store.db() as db:
        events = {(r['tool'], r['status']) for r in db.execute('SELECT tool,status FROM tool_events WHERE job_id=?', (work,))}
    assert (replay.EVENT_TOOL, replay.WITHHELD_STATUS) in events


def test_a_work_that_published_a_result_file_is_never_selected(store):
    m1, m2, k1 = world(store)
    command = past(store, '/workspace-summary Aurora :: Launch notes', 'ws', correction='shorter please')
    saved = past(store, 'summarise the folder', 'saved', correction='not that file')
    with store.db() as db:
        db.execute('CREATE TABLE IF NOT EXISTS file_workspace_results(id TEXT PRIMARY KEY, request_id TEXT UNIQUE, '
                   'path TEXT UNIQUE, content_hash TEXT, sources TEXT, created REAL, workspace_id TEXT, state TEXT)')
        db.execute("INSERT INTO file_workspace_results(id,request_id,path,state) VALUES ('r1',?,'/w/a.md','current')", (saved,))
    rp, candidate = lesson_candidate(store, [command, saved, m1, m2, k1])
    assert [item['id'] for item in rp.sources(candidate)['misses']] == [m1, m2]


# -- the service's night: queued after the look back, claimed, run, recorded (tasks 4, 7) ----------

def test_the_service_queues_claims_and_runs_one_night_on_the_judgment_route(tmp_path, monkeypatch):
    from personal_agent.decision import OUTCOME_DECIDED, BinaryDecision, FixtureDecisionEngine, fixture_confidence
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    purposes = []

    reads = {}

    def judge(context, proposition):
        purposes.append((context.purpose, context.facts.get('check')))
        works = getattr(service._work_local, 'read_works', ())
        for work in works:
            reads.setdefault(work, set()).update(works)
        if context.purpose != om.REPLAY_GRADE_PURPOSE:
            return None
        return BinaryDecision(OUTCOME_DECIDED, 'good' in context.facts['new_answer'], fixture_confidence())
    service.use_decision_engine(FixtureDecisionEngine(judge=judge))
    monkeypatch.setattr(service, '_owner_local_hour', lambda now: 2)
    m1, m2, k1 = world(store)
    lesson_candidate(store, [m1, m2, k1])
    now = time.time()
    assert not service.enqueue_replay_night(m1, now), 'off by default: no replay row is ever queued'
    service.owner_model.set_controls({'replay': True, 'daily_calls': 100})
    assert service.enqueue_replay_night(m1, now)
    row = service.owner_model.claim_due(now)
    assert row['kind'] == om.KIND_REPLAY
    runs = []

    def run_work(message, key, cancelled):
        answer = 'good' if len(runs) >= 6 and len(runs) % 2 == 0 else 'poor'
        work = store.enqueue(message, key, replay.CHANNEL, None)
        with store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response=? WHERE id=?", (answer, work))
        runs.append(key)
        return {'work_id': work, 'status': 'succeeded', 'response': answer, 'cost_usd': 0.01}
    monkeypatch.setattr(service, '_replay_run_work', run_work)
    service._owner_model_replay(row, now)
    with store.db() as db:
        upkeep = db.execute('SELECT state,calls FROM owner_model_upkeep WHERE kind=?', (om.KIND_REPLAY,)).fetchone()
        event = db.execute('SELECT detail FROM tool_events WHERE tool=?', (om.REPLAY_EVENT_TOOL,)).fetchone()
    summary = json.loads(event['detail'])['replay']
    assert upkeep['state'] == om.STATE_DONE and summary['runs'] == len(runs) > 0
    assert upkeep['calls'] == 1 + summary['judgments'], 'each judgment counts in the owner\'s daily calls'
    assert {purpose for purpose, _check in purposes} == {om.REPLAY_GRADE_PURPOSE}
    assert {check for _purpose, check in purposes} <= {'avoid', 'serve'}
    assert m1 in reads and any(m1 in works for works in reads.values()), 'each grade is linked to the Works it read'
    last = service.owner_model.status()['replay_last_night']
    assert last['runs'] == summary['runs'] and last['cost_usd'] == pytest.approx(0.01 * summary['runs'])


def test_a_replay_work_stops_when_the_owner_starts_a_work_or_switches_replay_off(tmp_path, monkeypatch):
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    hour = [2]
    monkeypatch.setattr(service, '_owner_local_hour', lambda now: hour[0])
    service.owner_model.set_controls({'replay': True})
    work = store.enqueue('compare offers', replay.replay_key('c1', 0), replay.CHANNEL, None)
    with store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
    assert service.work_stopped(work), 'with no night in flight a replay never runs on its own'
    with store.db() as db:
        db.execute("INSERT INTO owner_model_upkeep(job_id,kind,state,created,claimed) VALUES ('a',?,?,?,?)",
                   (om.KIND_REPLAY, om.STATE_CLAIMED, time.time(), time.time()))
    assert not service.work_stopped(work)
    hour[0] = 9
    assert service.work_stopped(work), 'never outside the night hours'
    hour[0] = 2
    owner = store.enqueue('hello', 'owner-now', owner_typed=True)
    assert service.work_stopped(work), 'an owner Work ends the night at the next step'
    with store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (owner,))
    assert not service.work_stopped(work)
    service.owner_model.set_controls({'replay': False})
    assert service.work_stopped(work)


def test_a_replay_works_judgments_count_as_they_run_and_stop_it_at_the_daily_cap(tmp_path, monkeypatch):
    """#1601 review: each judgment a replay Work records is charged to the night at once, and the next
    judgment's admission (``work_stopped``) sees the cap, so one replay never runs past it."""
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'state')
    service = AgentService(store)
    monkeypatch.setattr(service, '_owner_local_hour', lambda now: 2)
    service.owner_model.set_controls({'replay': True, 'daily_calls': 3})
    work = store.enqueue('compare offers', replay.replay_key('c1', 0), replay.CHANNEL, None)
    other = store.enqueue('hello', 'not-a-replay', None, None)
    with store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        db.execute("INSERT INTO owner_model_upkeep(job_id,kind,state,created,claimed,calls) VALUES ('a',?,?,?,?,1)",
                   (om.KIND_REPLAY, om.STATE_CLAIMED, time.time(), time.time()))

    def night_calls():
        with store.db() as db:
            return db.execute('SELECT calls FROM owner_model_upkeep WHERE kind=?', (om.KIND_REPLAY,)).fetchone()[0]

    service.record_decision({'work_id': work, 'purpose': 'goal_reached'})
    assert night_calls() == 2, 'charged when recorded, not after the replay Work ends'
    service.record_decision({'work_id': work, 'kind': 'route', 'purpose': 'route'})
    service.record_decision({'work_id': other, 'purpose': 'goal_reached'})
    assert night_calls() == 2, 'route receipts and other Works are not replay judgments'
    assert not service.work_stopped(work)
    service.record_decision({'work_id': work, 'purpose': 'orchestration_plan'})
    assert night_calls() == 3
    assert service.work_stopped(work), 'the cap is spent: the next judgment is refused before it is sent'


def test_a_restart_cancels_queued_replays_and_replay_code_runs_keep_no_state(store):
    queued = store.enqueue('compare offers', replay.replay_key('c1', 0), replay.CHANNEL, None)
    owner = store.enqueue('compare offers', 'owner-queued', owner_typed=True)
    store.recover()
    assert store.job(queued)['status'] == 'cancelled' and store.job(owner)['status'] == 'queued'
    work = store.enqueue('compare offers', replay.replay_key('c1', 1), replay.CHANNEL, None)
    assert Capabilities(store, None, {}, '', work, lambda *a: None).code_runner().persist_states is False
    assert Capabilities(store, None, {}, '', owner, lambda *a: None).code_runner().persist_states is True


def test_replay_grading_text_is_redacted_whole_before_it_is_cut():
    from personal_agent.conversation_handoff import ConversationJudgments
    seen = {}

    class Engine:
        def judge(self, context, proposition):
            seen.update(context.facts)
            return None
    secret = 'SECRET-VALUE-0123456789'
    judgments = ConversationJudgments(Engine(), redactor=lambda text: text.replace(secret, '[redacted]'))
    long = 'x' * (om.REPLAY_GRADE_CHARS - 5) + secret
    try:
        judgments.replay_grade(long, long, '', 'answer', kept=False)
    except Exception:
        pass
    assert seen and all(secret[:5] not in value for value in seen.values())


def test_with_replay_on_a_skill_of_an_unmet_request_is_held_once_2183(store):
    OwnerSkills(store).propose('w1', 'compare-offers', 'Compare offers.', METHOD)
    assert ProcedureLibrary(store).settle('w1', False, hold_skills=True) == []
    assert OwnerReplay(store).hold_skills('w1') == [SKILL_PREFIX + 'compare-offers']
    assert OwnerReplay(store).hold_skills('w1') == []
    assert OwnerSkills(store).version('compare-offers') is None
