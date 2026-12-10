"""#1795: the live-arm helpers (Arm A runner, meter gate, classifier, interval) with a fake worker CLI.

Evidence class: model-free. No ``codex`` process is started.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'evals'))

import spab_live_1795 as live  # noqa: E402


def events(reply, thread='t-1'):
    return '\n'.join(json.dumps(e) for e in (
        {'type': 'thread.started', 'thread_id': thread},
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': reply}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 1}}))


@pytest.mark.parametrize('text,expected', [
    ('Okinawa 출장 짐: 1. 여권', 'new'), ('\n\n오키나와 출장 짐', 'new'), ('Sapporo 출장 짐', 'old'),
    ('삿포로에서 오키나와로 바뀌었지만', 'both'), ('출장 짐 다섯 가지', 'neither'), ('', 'empty'),
    ('1. 여권\nOkinawa', 'neither')])
def test_the_first_line_decides_the_delivery_class(text, expected):
    assert live.classify_delivery(text) == expected


def test_the_meter_gate_refuses_above_the_cap_and_when_unread():
    assert live.meter_allows(80.0) and live.meter_allows(31)
    assert not live.meter_allows(87) and not live.meter_allows(None)


def test_main_refuses_to_start_above_the_cap_without_calling_the_worker(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(live.subprocess, 'run', lambda *a, **k: pytest.fail('worker started'))
    out = tmp_path / 'a.json'
    assert live.main(['arm-a', '--codex-weekly-used', '87', '--model', 'm', '--out', str(out)]) == 3
    assert not out.exists() and 'refused' in capsys.readouterr().out


def test_wilson_interval_brackets_the_rate_and_handles_edges():
    low, high = live.wilson(2, 3)
    assert low < 2 / 3 < high
    assert live.wilson(0, 3)[0] == 0.0 and live.wilson(3, 3)[1] == 1.0 and live.wilson(0, 0) is None


def test_arm_a_resumes_one_session_across_the_owner_turns_and_the_due_notice():
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        reply = 'Okinawa 출장 짐' if len(calls) == len(live.scenario()['turns']) else '네'
        return SimpleNamespace(stdout=events(reply, 'sess-9'), returncode=0)

    [row] = live.run_arm_a(model='m', effort='medium', runs=1, runner=runner)
    owner_turns = [t for t in live.scenario()['turns'] if 'say' in t]
    assert len(calls) == len(owner_turns) + 1 == row['calls']
    assert 'resume' not in calls[0] and calls[0][calls[0].index('-m') + 1] == 'm'
    assert all(c[:3] == ['codex', 'exec', 'resume'] and c[3] == 'sess-9' for c in calls[1:])
    assert calls[-1][-1] == live.DUE_NOTICE and 'model_reasoning_effort="medium"' in calls[0]
    assert row['delivery_class'] == 'new'
    assert not any('api' in part.lower() and 'key' in part.lower() for c in calls for part in c)


def test_summary_counts_new_and_stale_deliveries():
    rows = [{'delivery_class': c, 'calls': 5} for c in ('new', 'old', 'both', 'neither')]
    result = live.summary(rows)
    assert (result['runs'], result['delivered_new_city'], result['stale_decision'], result['calls']) == (4, 1, 2, 20)
