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
    assert text.splitlines() == [msg('notice.request_check_ok', numbers='0019369900 · 391'),
                                 msg('notice.request_check_context', numbers='13:22 · 1,222')]


def test_a_time_and_a_decimal_stay_one_number():
    text = check('391주 1.5배 09:30 주문', exact='POST /o {"qty":"391","lev":"1","t":"5"}')
    assert msg('notice.request_check_context', numbers='1.5 · 09:30') in text


def test_a_number_is_not_found_inside_another_value():
    # The old substring check found "222" inside 1222 and called it the same.
    text = check('222주 매수', exact='POST /o {"price":"1222"}')
    assert text == msg('notice.request_check_warn', numbers='222')


def test_a_summary_none_of_whose_numbers_the_request_carries_still_warns():
    text = check('500주 매수 3,000원', exact='POST /o {"qty":"50","price":"300"}')
    assert text == msg('notice.request_check_warn', numbers='500 · 3,000')


def test_separators_and_leading_zeros_do_not_hide_a_match():
    assert check('25,900원 1주', exact='POST /o {"price":"25900","qty":"01"}') == \
        msg('notice.request_check_ok', numbers='25,900 · 1')


def test_hour_alone_matches_a_clock_time_in_either_form():
    assert check('12일 1시 (13시)', exact='POST /o {"start":"2026-12-12T13:00:00"}') == \
        msg('notice.request_check_ok', numbers='12 · 1 · 13')
    assert check('1', exact='POST /o {"start":"13:00"}') == msg('notice.request_check_ok', numbers='1')
    assert check('1', exact='POST /o {"start":"13:70"}') == msg('notice.request_check_warn', numbers='1')


def test_the_context_line_is_catalogued_in_every_language():
    assert set(catalog()['notice.request_check_context']) == {'ko', 'en', 'ja', 'zh'}
