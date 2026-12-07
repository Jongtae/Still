"""#1642: one entrusted line's rows read as one plan in the scheduled notice; the hint says the button cancels all."""
from unittest import mock

from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_condition_checks_972 import case, current  # noqa: F401
from test_correction_keeps_standing_1234 import accepted_row, judged


def rows_on_a_line(c, count):
    line = c.service.lines.open(c.owner, task='Trade today on the plan', title='오늘 매매',
                                report_promise='Report trades')['line_id']
    base = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST)
    rows = [c.preps.create(kind=prep.KIND_PREPARE, goal=f'step {index}', due_at=base['due_at'] + 600 * (index + 1),
                           timezone=base['timezone'], recurrence=None, channel=base['channel'],
                           created_from=base['created_from'], state=prep.STATE_SCHEDULED,
                           accepted_by=prep.ACCEPTED_OWNER_REQUEST, title=f'단계 {index}',
                           offer=f'오늘 단계 {index}를 진행해요.', line_id=line) for index in range(count)]
    return line, [c.preps.get(row['id']) for row in rows]


def notice(c, ids):
    row = c.preps.get(ids[0])
    with mock.patch('personal_agent.current_context.host_zone', return_value=(row['timezone'], None)):
        return c.service.scheduled_notice_text(ids)


def test_a_lines_rows_are_one_plan_and_the_button_cancels_all(case):
    c = case
    judged(c)
    _line, rows = rows_on_a_line(c, 3)
    lone = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST)
    text = notice(c, [lone['id']] + [row['id'] for row in rows])
    assert msg('notice.preparation_line_group', line='오늘 매매', count=3) in text
    # One line per step, in run order; the offers that restate each title are not repeated.
    assert [text.index(f'· 단계 {index} — ') for index in range(3)] == sorted(text.index(f'· 단계 {index} — ') for index in range(3))
    assert '오늘 단계 0를 진행해요.' not in text
    # A row outside the line keeps its own card.
    assert prep.owner_title(lone) in text
    assert text.endswith(msg('notice.preparation_cancel_hint_all', count=4))
    assert msg('notice.preparation_cancel_hint') not in text


def test_a_single_row_reads_as_before(case):
    c = case
    judged(c)
    _line, [row] = rows_on_a_line(c, 1)
    text = notice(c, [row['id']])
    assert '이 일을 위한 일정' not in text
    assert '오늘 단계 0를 진행해요.' in text
    assert text.endswith(msg('notice.preparation_cancel_hint'))
