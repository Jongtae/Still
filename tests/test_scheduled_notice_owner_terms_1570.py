"""#1570: the accepted-schedule notice reads in the owner's terms; the proposal keeps the full detail."""
from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_condition_check_orders_1194 import setup_check
from test_condition_checks_972 import case, current  # noqa: F401
from test_correction_keeps_standing_1234 import accepted_row, judged


def test_the_notice_names_no_hosts_secrets_caps_or_home_zone_and_follows_run_order(case):
    c = case
    judged(c)
    check = setup_check(c)  # a condition check: hosts, a secret set and a wake cap underneath
    later = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET due_at=? WHERE id=?', (check['due_at'] + 3600, later['id']))
    row = c.preps.get(check['id'])
    from unittest import mock
    # The device's zone is the row's (CI runs in an unset UTC, which names the zone, as before).
    with mock.patch('personal_agent.current_context.host_zone', return_value=(row['timezone'], None)):
        text = c.service.scheduled_notice_text([later['id'], check['id']])
    hosts = row['check_spec']
    for internal in ('AI를 깨워요', '허용 호스트', '비밀값 묶음', '최대'):
        assert internal not in text
    assert f"({row['timezone']})" not in text
    assert '조건을 확인해요' in text
    assert text.index(prep.owner_title(row)) < text.index(prep.owner_title(c.preps.get(later['id'])))
    # The proposal the owner approves keeps every detail.
    full = prep.proposal_summary(row, c.service.home_zone() or row['timezone'])
    assert '허용 호스트' in full and '비밀값 묶음' in full and hosts
