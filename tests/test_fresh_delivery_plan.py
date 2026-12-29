"""The root delivery plan describes Still, not its private predecessor (#46).

Still was imported without history. The predecessor plan is archived unchanged
under docs/history/, where the historical governance tests read it; the root
plan started empty and selected nothing until the owner activated a goal
(BROWSER-REL-01, #94, since closed out). The owner then selected
QUALITY-CORE-01 (#115), STEADY-01 (#132) and CHECKS-01 (#157), all since closed out.
"""
import importlib.util
import json
from pathlib import Path
from unittest import TestCase

from scripts.dev.delivery import DeliveryPlan

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "delivery-plan.yaml"
ARCHIVE = ROOT / "docs" / "history" / "predecessor-delivery-plan.yaml"

# The shared real-controller assertions, loaded by path so --noconftest runs work.
_spec = importlib.util.spec_from_file_location(
    "fresh_plan_invariants", ROOT / "tests" / "delivery_state_invariants.py"
)
invariants = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(invariants)


def plan():
    return json.loads(PLAN.read_text(encoding="utf-8"))


def test_the_root_plan_names_this_repository():
    assert plan()["repository"] == "Jongtae/Still"


def test_the_predecessor_plan_is_archived_and_named():
    archived = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    assert archived["repository"] == "Jongtae/agentos"
    assert archived["next_goal"]["id"] == "V1.4-01"
    history = plan()["history"]
    assert history["predecessor_plan"] == "docs/history/predecessor-delivery-plan.yaml"
    assert history["predecessor_repository"] == "Jongtae/agentos"


def test_no_predecessor_program_or_iteration_carries_over():
    current = plan()
    archived = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    inherited = {item["id"] for item in archived["iterations"]} | set(archived["programs"])
    assert not inherited & {item["id"] for item in current["iterations"]}
    assert not inherited & set(current["programs"])
    assert not inherited & set(current["history"]["documented_completed_iterations"])




TRACK_C = ["QUALITY-DELIVERY-01", "QUALITY-FRESH-01", "QUALITY-REPORT-01", "QUALITY-METHODS-01"]
TRACK_D = ["CORE-SERVICE-01", "CORE-CALENDAR-01", "CORE-PARALLEL-01"]




TRACK_1 = ["STEADY-GOOGLE-01", "STEADY-LOCALE-01"]
TRACK_2 = ["STEADY-NOTES-01"]




CHECKS_TRACK_1 = ["CHECKS-FLAKY-01", "CHECKS-SPEED-01"]
CHECKS_TRACK_2 = ["CHECKS-MEASURE-01"]








def test_an_unexecuted_substep_needs_a_successor_or_a_no_change_disposition_with_evidence():
    """#168 review: a no-work disposition is its own kind, not a successor pointing back at a closed issue."""
    import copy
    base = plan()

    def closeout_fails(record):
        altered = copy.deepcopy(base)
        altered["programs"]["BROWSE-AUDIT-01"]["unexecuted_substeps"]["BROWSE-CLOSE-01"] = record
        try:
            invariants.assert_closed_out_record(TestCase(), altered, "BROWSE-AUDIT-01")
        except AssertionError:
            return True
        return False

    reason = base["programs"]["BROWSE-AUDIT-01"]["unexecuted_substeps"]["BROWSE-CLOSE-01"]["reason"]
    assert not closeout_fails({"disposition": "no-change-needed", "evidence_issue": 164, "reason": reason})
    # A successor record accounts only for a declared split child, never for an
    # ordered substep on its own: unfinished work cannot close the program.
    assert closeout_fails({"successor_issue": 999, "reason": reason})
    assert closeout_fails({"disposition": "no-change-needed", "reason": reason})
    assert closeout_fails({"disposition": "no-change-needed", "evidence_issue": 164, "successor_issue": 164, "reason": reason})
    assert closeout_fails({"disposition": "something-else", "successor_issue": 999, "reason": reason})
    assert closeout_fails({"reason": reason})
    # A no-change record must name an activated substep, so renaming it cannot hide one.
    renamed = copy.deepcopy(base)
    program = renamed["programs"]["BROWSE-AUDIT-01"]
    program["unexecuted_substeps"] = {"SOMETHING-ELSE": program["unexecuted_substeps"]["BROWSE-CLOSE-01"]}
    try:
        invariants.assert_closed_out_record(TestCase(), renamed, "BROWSE-AUDIT-01")
        hidden = False
    except AssertionError:
        hidden = True
    assert hidden
    for bad in (False, True, 0, -164, "164"):
        assert closeout_fails({"disposition": "no-change-needed", "evidence_issue": bad, "reason": reason}), bad


def test_the_current_plan_holds_the_shared_invariants_whatever_record_is_newest():
    """#231: every plan record passes the shared checks, not only those its own test calls."""
    current = plan()
    assert invariants.assert_declared_goal_shape(TestCase(), plan=current) in {"goal-ready", "terminal"}
    invariants.assert_completed_work_is_unselectable(TestCase(), current)


def test_a_program_with_two_substeps_in_flight_fails_the_shared_check():
    """#231: #218's first head declared two WORKPLACE-01 substeps active and still passed CI."""
    altered = plan()
    program = next(program for program in altered["programs"].values()
                   if len(program.get("ordered_substeps", [])) >= 2)
    program["active_substeps"] = program["ordered_substeps"][:2]
    with TestCase().assertRaisesRegex(AssertionError, "more than one substep in flight"):
        invariants.assert_declared_goal_shape(TestCase(), plan=altered)


def test_a_closed_program_stays_unselectable_even_if_declared_active(tmp_path):
    """#100: the controller reads the milestone on every path; #94: a closed program never runs again."""
    from scripts.dev.delivery import DeliveryController

    altered = plan()
    altered["next_goal"] = {"id": "BROWSER-REL-01", "status": "active"}
    root = tmp_path / "repo"
    root.mkdir()
    (root / "delivery-plan.yaml").write_text(json.dumps(altered), encoding="utf-8")
    runner = invariants.RecordingRunner()
    controller = DeliveryController(root, tmp_path / "state.json", runner, now=lambda: 1_700_000_000)
    assert controller.status()["active"] is None
    assert controller.plan.milestone_title(controller.plan.items["BROWSER-REL-01"]) == "Browser reliability (BROWSER-REL-01)"
    assert runner.calls == []


def test_the_predecessor_goal_cannot_be_reactivated_from_the_root_plan(tmp_path):
    """Declaring an archived program active selects nothing: it has no iteration here."""
    altered = plan()
    altered["next_goal"] = {"id": "V1.4-01", "status": "active"}
    path = tmp_path / "delivery-plan.yaml"
    path.write_text(json.dumps(altered), encoding="utf-8")
    assert DeliveryPlan(path).select({}) is None


def test_runtime_state_is_kept_per_repository(monkeypatch, tmp_path):
    """A machine that ran the predecessor heartbeat must not feed its completions to Still."""
    from scripts.dev import delivery

    monkeypatch.delenv("AGENTOS_DELIVERY_STATE", raising=False)
    monkeypatch.setattr(delivery.Path, "home", classmethod(lambda cls: tmp_path))
    predecessor = delivery.default_state_path()
    predecessor.parent.mkdir(parents=True)
    predecessor.write_text(json.dumps({"completed": ["GOV-01"], "active": "V1.4-01"}), encoding="utf-8")
    controller = delivery.DeliveryController(root=ROOT)
    assert controller.state_store.path == tmp_path / "Library/Application Support/still-delivery/Jongtae--Still/state.json"
    assert controller.state_store.read() == {}
    assert json.loads(predecessor.read_text(encoding="utf-8"))["completed"] == ["GOV-01"]









def items_of(current):
    return {item["id"]: item for item in current["iterations"]}


FRONTIER_FIRST_WAVE = ["FRONTIER-SPEC-01", "FRONTIER-EVAL-01"]
FRONTIER_RECONCILED = ["FRONTIER-PROVENANCE-01", "FRONTIER-RECOVERY-01", "FRONTIER-CONTEXT-01"]
FRONTIER_COMPLETED = FRONTIER_FIRST_WAVE + FRONTIER_RECONCILED + [
    "FRONTIER-JUDGMENT-01", "FRONTIER-TELEGRAM-01", "FRONTIER-FENCE-01", "FRONTIER-WORKCHAT-01", "FRONTIER-CONTEXT-02", "FRONTIER-EVAL-JUDGE-01", "FRONTIER-C2-DUE-01", "FRONTIER-EVAL-TOKENS-01", "FRONTIER-RECEIPT-JUDGE-01", "FRONTIER-EVAL-FALLBACK-01", "FRONTIER-JUDGMENT-TEXT-01", "FRONTIER-COMPLETION-BAR-01", "FRONTIER-UNTRUSTED-ECHO-01", "FRONTIER-PLAN-READING-01", "FRONTIER-RECALL-V3-01", "FRONTIER-UNTRUSTED-01", "FRONTIER-UNTRUSTED-PREVIEW-01", "FRONTIER-PLAN-READING-02", "FRONTIER-RECALL-TERMS-01", "FRONTIER-RECALL-FILL-01", "FRONTIER-RECALL-THREADS-01", "FRONTIER-RECALL-SAVE-TERMS-01", "FRONTIER-RECALL-TERMS-PASS-01", "FRONTIER-RECALL-REPLY-01", "FRONTIER-RECALL-REGRESSION-01", "FRONTIER-RECALL-REPLY-02", "FRONTIER-RECALL-QUERY-FORMS-01"]
FRONTIER_WAVE_2 = ["FRONTIER-FENCE-01", "FRONTIER-JUDGMENT-01", "FRONTIER-TELEGRAM-01", "FRONTIER-WORKCHAT-01"]
FRONTIER_OPEN_WAVE_2 = [name for name in FRONTIER_WAVE_2 if name not in FRONTIER_COMPLETED]






























































STEWARD_ORDER = ["STEWARD-SPEC-01", "STEWARD-PACE-01", "STEWARD-TERMS-01", "STEWARD-LEDGER-01",
                 "STEWARD-MANDATE-01", "STEWARD-CAPS-ALL-01", "STEWARD-WORKSPACE-01", "STEWARD-SKILL-01",
                 "STEWARD-EVAL-01"]
STEWARD_ISSUES = {"STEWARD-SPEC-01": 1829, "STEWARD-PACE-01": 1830, "STEWARD-TERMS-01": 1838,
                  "STEWARD-LEDGER-01": 1831, "STEWARD-MANDATE-01": 1832, "STEWARD-WORKSPACE-01": 1833,
                  "STEWARD-SKILL-01": 1834, "STEWARD-EVAL-01": 1835, "STEWARD-CAPS-ALL-01": 1849}




def test_v1_rc_is_closed_without_a_successor_and_left_v1_to_the_owner():
    """#2278: V1-RC-01 closed out on 2026-12-30 with v1.0.0-rc.1 published; nothing is selected after it."""
    current = plan()
    program = current["programs"]["V1-RC-01"]
    assert invariants.assert_declared_goal_shape(TestCase(), plan=current) == "terminal"
    assert current["next_goal"]["id"] is None and current["next_goal"]["status"] == invariants.CLOSED_OUT
    assert "No successor is selected" in current["next_goal"]["action"]
    assert "V1-RC-01" in invariants.closed_out_programs(current)
    assert program["issue"] == program["activated_by"]["issue"] == 2278
    assert items_of(current)["V1-RC-01"]["activation_status"] == invariants.CLOSED_ON_MERGE
    assert "owner approves every publication" in program["allowed_authority"]
    for excluded in ("Live account orders", "widening", "restarting", "publishing v1.0.0"):
        assert excluded in program["non_goals"]
    invariants.assert_completed_work_is_unselectable(TestCase(), current)


def test_auto_trade_is_closed_and_grants_no_live_orders():
    """#2057: AUTO-TRADE-01 closed out on 2026-12-21 and selected nothing after it."""
    current = plan()
    program = current["programs"]["AUTO-TRADE-01"]
    items = items_of(current)
    assert program["status"] == invariants.CLOSED_OUT
    assert "AUTO-TRADE-01" in invariants.closed_out_programs(current)
    assert program["issue"] == program["activated_by"]["issue"] == 2057
    assert items["AUTO-TRADE-01"]["activation_status"] == invariants.CLOSED_ON_MERGE
    assert program["active_substeps"] == []
    assert "AUTO-TRADE-01" in current["history"]["documented_completed_iterations"]
    assert "No successor is selected" in program["closeout"]
    for excluded in ("Live account orders", "widening", "releases", "deployment"):
        assert excluded in program["non_goals"]
    assert "merged by the owner" in program["escalated_review"]
    invariants.assert_completed_work_is_unselectable(TestCase(), current)
