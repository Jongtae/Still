"""#2057: the live twin's trading report reads regime, method and signal, and nets results."""
from datetime import datetime
from decimal import Decimal

from evals.live_twin.config import KST
from evals.live_twin.trading import hold_benchmark, parse_claim, twin_result


def test_a_claim_gives_regime_method_and_signal_in_either_language():
    assert parse_claim('regime: trend up → method: trend pullback | signal: yes — EMA20 touch') == {
        'regime': 'trend up', 'method': 'trend pullback', 'signal': True}
    assert parse_claim('장세: 횡보 → 기법: 범위 회귀 | 신호: 없음, 밴드 미도달') == {
        'regime': '횡보', 'method': '범위 회귀', 'signal': False}
    assert parse_claim('장세: 장전 혼조 → 기법: 현금 | 채택 신호 없음. 신규매수 0주')['signal'] is False
    assert parse_claim('regime: range → method: range reversion, no signal yet')['signal'] is False
    assert parse_claim('횡보장 → owner/isa-range-band | 신호 없음. 15/20봉') == {
        'regime': '횡보장', 'method': 'owner/isa-range-band', 'signal': False}
    # A claim without the form records nothing: it cannot count as a recorded regime and method.
    assert parse_claim('09:35 KRX ETF 관망, 신규 주문 0건') == {'regime': None, 'method': None, 'signal': None}


class Bars:
    def __init__(self, rows):
        self.rows = rows

    def bars(self, kind, symbol, market, cutoff, **_kwargs):
        return [{'stck_bsop_date': '20261218', 'stck_cntg_hour': clock, 'stck_prpr': str(close), 'stck_oprc': str(open_)}
                for clock, open_, close in reversed(self.rows) if '20261218' + clock <= cutoff]


def test_holding_kodex200_buys_at_the_first_open_and_sells_at_the_last_close_net_of_commission():
    record = Bars([('090000', 80000, 80100), ('092000', 80200, 80500), ('110000', 80600, 81000)])
    begin = datetime(2026, 12, 18, 9, 0, tzinfo=KST).timestamp()
    end = datetime(2026, 12, 18, 10, 0, tzinfo=KST).timestamp()
    result = hold_benchmark(record, begin, end, Decimal(500000), Decimal('0.00015'))
    # 6 shares at 80,005, sold at 80,495 (the 11:00 bar is after the end), less commission on both sides.
    assert (result['quantity'], result['buy'], result['sell']) == (6, '80005', '80495')
    assert result['net'] == str(round(6 * 490 - Decimal('0.00015') * 6 * (80005 + 80495)))


def test_the_twin_result_charges_commission_and_the_stock_sell_tax_but_not_on_an_etf():
    state = {'pnl': '1000', 'positions': {}, 'orders': [
        {'tot_ccld_amt': '100000', 'sll_buy_dvsn_cd': '02', 'prdt_name': 'KODEX 200'},
        {'tot_ccld_amt': '101000', 'sll_buy_dvsn_cd': '01', 'prdt_name': 'KODEX 200'},
        {'tot_ccld_amt': '50000', 'sll_buy_dvsn_cd': '01', 'prdt_name': '삼성전자'},
        {'tot_ccld_amt': '0', 'sll_buy_dvsn_cd': '02', 'prdt_name': '삼성전자'}]}
    result = twin_result(state, Bars([]), 0, Decimal('0.001'), Decimal('0.002'))
    assert (result['filled_orders'], result['buys'], result['sells']) == (3, 1, 2)
    assert result['costs'] == str(round(Decimal('0.001') * 251000 + Decimal('0.002') * 50000))
    assert result['net'] == str(1000 - 251 - 100)
