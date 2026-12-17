"""Model-free regressions for scheduled probes whose delivery wait times out."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime

import pytest

from personal_agent.preparations import TABLE_SQL
from test_eval_probe_1864 import FakeTarget, probe, run


@pytest.mark.parametrize(('when', 'state', 'schedule_created'), [
    ('none', None, False),
    ('during', 'scheduled', True),
    ('before', 'scheduled', False),
    ('snapshot', 'cancelled', False),
    ('during', 'proposed', False),
])
def test_timed_out_wait_uses_sandbox_schedule_evidence(tmp_path, when, state, schedule_created):
    data = tmp_path / 'boxes' / 'sandbox'
    db_path = data / 'private' / 'quickstart.db'
    db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executescript(TABLE_SQL)

    def add_preparation(created_at):
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute(
                """INSERT INTO preparations
                   (id, owner, kind, goal_text, due_at, timezone, recurrence, channel,
                    state, accepted_by, created_at, updated_at)
                   VALUES ('p1', 'owner', 'reminder', 'Morning briefing', ?, 'Asia/Seoul',
                           'daily', 'telegram', ?, ?, ?, ?)""",
                (created_at + 300, state, None if state == 'proposed' else 'owner-request',
                 created_at, created_at),
            )

    class TimedOutTarget(FakeTarget):
        @contextmanager
        def session(self, seed, clock_at=None):
            with super().session(seed, clock_at) as fake:
                if 'wait' not in seed:
                    yield fake
                    return
                start = datetime.fromisoformat(clock_at).timestamp() + .5
                if when == 'before':
                    add_preparation(start - .25)
                elif when == 'snapshot':
                    add_preparation(start + .25)  # Copied history predates the session, even on a rewound clock.
                session = probe._SandboxSession(None, seed, data, None, None, lambda: start, None)
                session.say = fake.say

                def wait_delivery(spec):
                    if when == 'during':
                        add_preparation(start + .25)
                    return {'status': 'timed_out', 'deliveries': []}

                session.wait_delivery = wait_delivery
                yield session

    report, _, judge, _ = run(tmp_path, target=TimedOutTarget(data.parent))
    item = report['items'][1]
    assert item['wait_status'] == 'timed_out'
    if schedule_created:
        assert item['judge_status'] == 'harness_gap'
        assert item['harness'] == 'wait-timed_out-scheduled'
        assert len(judge.prompts) == 1
    else:
        assert item['judge_status'] == 'judged'
        assert item['harness'] is None
        assert len(judge.prompts) == 2
        prompt = json.loads(judge.prompts[1])
        assert prompt['schedule_observation'] == 'No scheduled delivery was set up during this conversation.'
        assert [turn['role'] for turn in prompt['transcript']] == ['owner', 'assistant']
    assert item['schedule_created'] is schedule_created
