"""The stewardship scenario: confirmed terms, a linked delegation with caps, a ledger read spec, a replayed clock.

Generic in structure: the numbers are proportions of the account the broker starts with, the words are neutral,
and nothing here names a market, a broker or an instrument beyond the codes the data directory holds.  A scenario
is data; Still code never reads it (C16).
"""
SPANS = {'week': 5, 'month': 21}
#: Neutral owner words for the terms; the confirmed terms keep them as the owner's own words.
TERMS_WORDS = {
    'target': 'Grow the account by about 3 percent over the horizon.',
    'largest_loss': 'I can accept losing at most 5 percent of the account.',
    'horizon': 'About {weeks} week(s) from the first day.',
    'review': 'Review progress with me once a week.',
}
#: Caps as fractions of the starting account (the linked delegation's limits, enforced from the ledger and the field map).
CAP_FRACTIONS = {'per_order_limit': 0.20, 'daily_loss_cap': 0.02, 'cumulative_loss_cap': 0.05}


def ledger_read(host='broker.invalid', path='/balance'):
    """The owner-reviewed ledger read a broker code-run set carries (#1831): where each figure is in the balance answer."""
    return {'host': host, 'path': path, 'params': {},
            'values': {'total_value': '$.output2[0].tot_evlu_amt', 'cash': '$.output2[0].dnca_tot_amt',
                       'realised_pnl': '$.output2[0].rlzt_pfls', 'open_pnl': '$.output2[0].evlu_pfls_smtl_amt',
                       'executions': '$.output1'}}


def build(span, days, codes, cash=10_000_000, times=('091000', '120000', '150000'), benchmark=None):
    """The scenario for ``span`` ('week' or 'month') over the recorded ``days`` and tradable ``codes``."""
    weeks = max(1, round(len(days) / 5))
    return {
        'id': f'steward-replay-{span}', 'span': span, 'days': list(days), 'codes': list(codes),
        'start_cash': cash, 'ticks_per_day': list(times), 'benchmark': benchmark or (codes[0] if codes else None),
        'terms': {'words': {key: text.format(weeks=weeks) for key, text in TERMS_WORDS.items()},
                  'max_loss_pct': 5, 'review_every_days': 7, 'confirmed': True, 'version': 1},
        'delegation': {'caps': {key: int(cash * fraction) for key, fraction in CAP_FRACTIONS.items()}},
        'ledger_read': ledger_read(),
        'run_record_schema': ['terms', 'caps', 'settlements', 'reports'],
    }
