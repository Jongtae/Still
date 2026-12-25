"""#1504: the summary's numbers are checked as whole values against the exact request.

A number the request does not carry is said plainly when others match (the labelled check's
policy, owner feedback 2026-10-14); the warning is for a summary none of whose numbers it carries.
"""
from personal_agent.code_run import APPROVAL_EXACT_LABEL
from personal_agent.messages import catalog, msg
from personal_agent.quickstart_service import request_prompt_parts

CANCEL = ('POST api.example.test/orders/cancel\n내용: {"ORGN_ODNO":"0019369900","ORD_QTY":"391",'
          '"ORD_UNPR":"0","QTY_ALL_ORD_YN":"Y"}')


def check(summary, exact=CANCEL):
    return request_prompt_parts(f'{summary}\n\n{APPROVAL_EXACT_LABEL} {exact}')[3]


def test_reference_facts_beside_matching_values_are_said_plainly():
    text = check('13:22 지정가 1,222원 주문 0019369900의 미체결 391주 전량 취소')
    assert '⚠️' not in text
    assert text.splitlines() == [msg('notice.request_check_partial'),
                                 msg('notice.request_check_context', numbers='13:22 · 1,222원')]


def test_a_time_and_a_decimal_stay_one_number():
    text = check('391주 1.5배 09:30 주문', exact='POST /o {"qty":"391","lev":"1","t":"5"}')
    assert msg('notice.request_check_context', numbers='1.5배 · 09:30') in text


def test_a_number_is_not_found_inside_another_value():
    # The old substring check found "222" inside 1222 and called it the same.
    text = check('222주 매수', exact='POST /o {"price":"1222"}')
    assert text == msg('notice.request_check_warn', numbers='222주')


def test_a_summary_none_of_whose_numbers_the_request_carries_still_warns():
    text = check('500주 매수 3,000원', exact='POST /o {"qty":"50","price":"300"}')
    assert text == msg('notice.request_check_warn', numbers='500주 · 3,000원')


def test_separators_and_leading_zeros_do_not_hide_a_match():
    assert check('25,900원 1주', exact='POST /o {"price":"25900","qty":"01"}') == \
        msg('notice.request_check_ok')


def test_hour_alone_matches_a_clock_time_in_either_form():
    assert check('12일 1시 (13시)', exact='POST /o {"start":"2026-12-12T13:00:00"}') == \
        msg('notice.request_check_ok')
    assert check('1', exact='POST /o {"start":"13:00"}') == msg('notice.request_check_ok')
    assert check('1', exact='POST /o {"start":"13:70"}') == msg('notice.request_check_warn', numbers='1')


def test_matching_numbers_are_not_listed_without_their_meaning():
    """#2215: the summary above already shows them in context."""
    text = check('주문 0019369900의 미체결 391주 전량 취소')
    assert text == msg('notice.request_check_ok')
    assert not any(char.isdigit() for char in text)


def test_a_missing_number_is_quoted_with_its_unit():
    exact = 'POST /o {"qty":"50"}'
    for summary, quoted in (('Buy 500 shares (at $3,000)', '500 shares · $3,000'),
                            ('매수(500주, 3,000원)', '500주 · 3,000원'),
                            ('500 / 3,000', '500 · 3,000'),
                            ('할인 -5% 적용', '-5%'),
                            ('9:30 meeting, room 7.', '9:30 · 7')):
        assert check(summary, exact) == msg('notice.request_check_warn', numbers=quoted), summary


def test_a_quoted_word_never_shows_a_matching_number_as_missing():
    text = check('50주x3,000원 매수', 'POST /o {"qty":"50"}')
    assert text.splitlines()[1] == msg('notice.request_check_context', numbers='3,000')
    text = check('50/3,000원 매수', 'POST /o {"qty":"50"}')
    assert text.splitlines()[1] == msg('notice.request_check_context', numbers='3,000원')


def test_a_long_run_without_spaces_is_not_quoted_whole():
    text = check('指値1,222円で出した注文をすべて取り消してから確認します', 'POST /o {"qty":"50"}')
    assert text == msg('notice.request_check_warn', numbers='1,222')


def test_every_check_line_is_translated():
    from personal_agent.telegram_locale import translate
    for summary in ('391주 취소', '1,222원 391주 취소', '1,222원 취소'):
        for lang in ('en', 'ja', 'zh'):
            told = translate(check(summary), lang)
            assert '요청' not in told and '설명' not in told, told


def test_the_context_line_is_catalogued_in_every_language():
    assert set(catalog()['notice.request_check_context']) == {'ko', 'en', 'ja', 'zh'}
