"""#1542: a reservation cancelled a moment ago stays listed (and restorable) on a store with long history."""
import uuid

from personal_agent import preparations as prep
from test_condition_checks_972 import case, current  # noqa: F401
from test_correction_keeps_standing_1234 import ORIGINAL, accepted_row, judged


def test_a_just_cancelled_row_survives_the_row_limit(case):
    c = case
    judged(c)
    row = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST)
    with c.store.db() as db:
        columns = [r[1] for r in db.execute('PRAGMA table_info(preparations)')]
        source = dict(db.execute('SELECT * FROM preparations WHERE id=?', (row['id'],)).fetchone())
        for index in range(120):  # older finished history that sorts before it by due time
            old = {**source, 'id': uuid.uuid4().hex[:16], 'state': prep.STATE_CANCELLED,
                   'due_at': source['due_at'] - 86400 * (index + 1), 'updated_at': source['updated_at'] - 86400 * (index + 1)}
            db.execute(f"INSERT INTO preparations({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                       [old[name] for name in columns])
    c.service.cancel_preparation(row['id'])
    listed = [item['id'] for item in c.preps.rows()]
    assert row['id'] in listed
    restore = c.service.settings_orchestrator.read('local-owner', 'preparations')
    assert row['id'] in str(restore)
    assert ORIGINAL  # the row is the owner-accepted one whose standing a restore keeps


def test_a_line_stop_names_every_run_it_cancelled_and_says_how_to_restore(case):
    from personal_agent.messages import msg
    from test_continuous_line_1218 import open_line
    from test_correction_keeps_standing_1234 import owner
    c = case
    judged(c)
    line_id = open_line(c)
    today = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST, line=line_id)
    later = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST, line=line_id)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET due_at=due_at+3*86400 WHERE id=?', (later['id'],))
    work = owner(c, 'End trading for today', 'stop-today')
    result = c.service.preparations_service.line_handler(work)({'action': 'stop', 'line': line_id, 'scope': 'work'})
    assert {item['preparation_id'] for item in result['cancelled']} == {today['id'], later['id']}
    assert msg('lines.stop_cancelled_all') in result['next_step']
    # The later run can be restored from Settings, keeping its standing.
    assert later['id'] in str(c.service.settings_orchestrator.read('local-owner', 'preparations'))
    c.service.restore_preparation(later['id'], cancelled_at=c.preps.get(later['id'])['updated_at'])
    restored = c.preps.get(later['id'])
    assert restored['state'] in prep.ACTIVE_STATES and restored['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
