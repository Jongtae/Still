"""The cumulative loss of an entrusted line is measured from when the line was entrusted (#2138).

Owner decision 2026-12-22: confirming or changing the line's terms, or entrusting the same line again, does not move
the start; a new line starts its own measure; a cap already reached stays reached; an unknown start fails closed.
"""
from personal_agent import entrusted_lines as el, owner_roots
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import delegate, gate, trips
from test_line_ledger_caps_1871 import TOTAL, run, snapshots
from test_protective_orders_1851 import TERMS, confirm_terms


def cumulative_trips(case):
    return [row['cap'] for row in trips(case) if row['cap'] == owner_roots.LOSS_CAP_CUMULATIVE]


def half_loss_then_more(case, between):
    """Lose 50 of a 100 cap, run ``between`` (an owner act on the line), then lose 50 more."""
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, TOTAL, {'value': 1000}, {'value': 950})
    between(line)
    case.clock[0] += 1
    snapshots(case, line, TOTAL, {'value': 900})
    return line


def test_confirming_terms_does_not_restart_the_cumulative_loss(case):
    half_loss_then_more(case, lambda line: confirm_terms(case.service, line, owner(case, 'Confirm the terms', 'confirm')))
    assert gate(case, run(case)) is None
    assert cumulative_trips(case) == [owner_roots.LOSS_CAP_CUMULATIVE]


def test_changing_terms_does_not_restart_the_cumulative_loss(case):
    def confirm_then_change(line):
        confirm_terms(case.service, line, owner(case, 'Confirm the terms', 'confirm'))
        case.clock[0] += 1
        job = owner(case, 'Change the review to weekly', 'change')
        terms = case.service.preparations_service.terms_service
        with case.store.db() as db:
            saved = terms.terms.draft(line, job['id'], 1, {**TERMS, 'review_every_days': '7'}, db)
        terms.confirm(line, saved['version'], saved['digest'], by='owner-answer', job=job)

    def changed(line):
        confirm_then_change(line)
        status = case.service.preparations_service.terms_service.status(line)
        assert status['running']['version'] == 2

    half_loss_then_more(case, changed)
    assert gate(case, run(case)) is None
    assert cumulative_trips(case) == [owner_roots.LOSS_CAP_CUMULATIVE]


def test_entrusting_the_same_line_again_does_not_restart_the_cumulative_loss(case):
    def stop_and_restart(line):
        case.service.lines.write(line, case.owner, None, 'stopped', lambda brief: {**brief, 'state': el.STATE_STOPPED})
        case.clock[0] += 1
        case.service.lines.restart(line, owner(case, 'Take the Account line up again', 'restart')['id'])
        confirm_terms(case.service, line, owner(case, 'Confirm the terms', 'confirm'))

    half_loss_then_more(case, stop_and_restart)
    assert gate(case, run(case)) is None
    assert cumulative_trips(case) == [owner_roots.LOSS_CAP_CUMULATIVE]


def test_a_new_line_starts_its_own_measure(case):
    ledger = case.service.preparations_service.ledger_service
    first = open_line(case, 'Account')
    snapshots(case, first, TOTAL, {'value': 1000}, {'value': 900})
    case.clock[0] += 1
    second = open_line(case, 'Second account')
    snapshots(case, second, TOTAL, {'value': 500}, {'value': 520})
    assert ledger.since(first)[0] < ledger.since(second)[0]
    assert ledger.losses(first)['fixture']['cumulative']['loss'] == 100
    assert ledger.losses(second)['fixture']['cumulative']['loss'] == 0


def test_a_reached_cumulative_cap_stays_reached_when_the_start_moves_earlier(case):
    line = open_line(case, 'Account')
    root = delegate(case, line, cumulative_loss_limit=100)
    # A latch the measure from the last confirmation recorded before this change; from the line's start the
    # account has gained since.
    with case.store.db() as db:
        db.execute('INSERT INTO owner_root_cap_trips(root_id,cap,win,line_id,loss,cap_limit,created_at,limits) '
                   'VALUES (?,?,?,?,?,?,?,?)', (root, owner_roots.LOSS_CAP_CUMULATIVE, owner_roots.CUMULATIVE_WINDOW,
                                                line, '120', 100, case.clock[0], 'cumulative_loss_limit'))
    snapshots(case, line, TOTAL, {'value': 1000}, {'value': 1300})
    assert gate(case, run(case)) is None


def test_an_unknown_start_fails_closed(case, monkeypatch):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, TOTAL, {'value': 1000}, {'value': 1000})
    monkeypatch.setattr(case.service.lines, 'first_saved', lambda line_id, db=None: None)
    assert gate(case, run(case)) is None
    assert [row['cap'] for row in trips(case)] == [owner_roots.LOSS_UNKNOWN]


def test_the_opening_read_outlives_the_rolling_buffer(case, monkeypatch):
    from personal_agent import line_ledger as ll
    monkeypatch.setattr(ll, 'MAX_READS_KEPT', 4)
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, TOTAL, {'value': 1000}, *({'value': 960},) * 4, {'value': 900})
    ledger = case.service.preparations_service.ledger_service
    measured = ledger.losses(line)['fixture']['cumulative']
    assert (measured['baseline'], measured['loss'], measured['unknown']) == (1000, 100, False)
    assert gate(case, run(case)) is None
    assert cumulative_trips(case) == [owner_roots.LOSS_CAP_CUMULATIVE]


def test_a_buffer_that_already_lost_its_opening_read_stays_unmeasured(case, monkeypatch):
    from personal_agent import line_ledger as ll
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, TOTAL, *({'value': 1000},) * 4)
    with case.store.db() as db:  # a store written before openings were kept, whose first read was pruned
        db.execute('ALTER TABLE line_ledger_reads DROP COLUMN opening')
    monkeypatch.setattr(ll, 'MAX_READS_KEPT', 4)
    ledger = case.service.preparations_service.ledger_service
    ll.LineLedger(case.store, lambda: case.clock[0])  # the migration
    assert ledger.losses(line)['fixture']['cumulative']['unknown']
    # Codex P1 on #2154: a later read must not become a new opening and turn the lost start into a known zero.
    snapshots(case, line, TOTAL, {'value': 1000})
    assert ledger.losses(line)['fixture']['cumulative']['unknown']
    assert gate(case, run(case)) is None
    assert [row['cap'] for row in trips(case)] == [owner_roots.LOSS_UNKNOWN]


def test_migration_keeps_the_first_read_only_of_a_buffer_that_never_filled(tmp_path, monkeypatch):
    from personal_agent import line_ledger as ll
    from personal_agent.quickstart_store import QuickStore
    store = QuickStore(tmp_path / 'state')
    monkeypatch.setattr(ll, 'MAX_READS_KEPT', 3)
    with store.db() as db:
        db.executescript(ll.DDL.replace(', opening INTEGER NOT NULL DEFAULT 0', ''))
        for line, count in (('short', 2), ('full', 3)):  # read 0 carries no figures
            for index in range(count):
                db.execute("INSERT INTO line_ledger_reads(line_id,source,read_at,spec_digest,content_digest,host,path,"
                           "figures,evidence_class) VALUES (?,?,?,?,?,?,?,?,?)",
                           (line, 's', index, 'd', '', 'h', '/p',
                            '{}' if index == 0 else '{"total_value": "1"}', ll.EVIDENCE_CLASS))
    ll.LineLedger(store, lambda: 10)
    with store.db() as db:
        kept = db.execute('SELECT line_id, read_at FROM line_ledger_reads WHERE opening=1').fetchall()
    assert [tuple(row) for row in kept] == [('short', 1)]  # the first read that opens a series
    with store.db() as db:
        lost = db.execute('SELECT line_id, read_at FROM line_ledger_reads WHERE opening=?', (ll.OPENING_LOST,)).fetchall()
    assert [tuple(row) for row in lost] == [('full', 0)]


def test_a_day_whose_opening_was_pruned_stays_unmeasured(case, monkeypatch):
    # Codex P1 on #2154: the kept opening lies on an earlier day; today's own opening left the buffer.
    from personal_agent import line_ledger as ll
    monkeypatch.setattr(ll, 'MAX_READS_KEPT', 4)
    line = open_line(case, 'Account')
    snapshots(case, line, TOTAL, {'value': 1000})
    case.clock[0] = case.preps.owner_day_end(case.clock[0]) + 60
    snapshots(case, line, TOTAL, {'value': 1000}, *({'value': 900},) * 4)
    day = case.service.preparations_service.ledger_service.losses(line)['fixture']['day']
    assert day['unknown'] and day['loss'] is None


def test_the_kept_opening_is_the_first_read_that_opens_a_series(case, monkeypatch):
    # Codex P1 on #2154: a first response without figures is not the baseline the measure uses.
    from personal_agent import line_ledger as ll
    monkeypatch.setattr(ll, 'MAX_READS_KEPT', 4)
    line = open_line(case, 'Account')
    snapshots(case, line, TOTAL, {}, {'value': 1000}, *({'value': 900},) * 4)
    measured = case.service.preparations_service.ledger_service.losses(line)['fixture']['cumulative']
    assert (measured['baseline'], measured['loss']) == (1000, 100)
