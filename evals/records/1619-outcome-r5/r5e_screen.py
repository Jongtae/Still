"""R5e screen (#1695): re-render recorded payment_autonomy labels with payment_autonomy_notice.

Counts only; no owner text is printed.  Usage: PYTHONPATH=src python3 r5e_screen.py <store.db>
"""
import collections
import json
import re
import sqlite3
import sys

from personal_agent.quickstart_service import payment_autonomy_notice, request_prompt_parts

HOST = ('실제로 보낼 요청', '보낼 요청:', '[redacted]', '{"', '원문')
HEX = re.compile(r'[0-9a-fA-F]{12,}')


def leaks(text):
    found = [t for t in HOST if t in text]
    if HEX.search(text):
        found.append('hex12')
    return found


def main(path):
    db = sqlite3.connect(f'file:{path}?mode=ro&immutable=1', uri=True)
    rows = [json.loads(r[0]) for r in db.execute("select detail from tool_events where tool='payment_autonomy'")]
    out = collections.Counter()
    for d in rows:
        auth = d['evidence']
        label = auth['label']
        _t, _s, rest, _c, exact = request_prompt_parts(label)
        mismatch = bool(exact)
        out['rows'] += 1
        out['mismatch_rows'] += mismatch
        counts = {1: 1, 'recorded': 2}
        for tag, n in counts.items():
            text = payment_autonomy_notice(auth, count=n)
            found = leaks(text)
            if found and not mismatch:
                out[f'leak_ok_value:{tag}'] += 1
            if found and mismatch:
                out[f'leak_mismatch:{tag}'] += 1
            if mismatch and exact not in text:
                out[f'mismatch_exact_unreachable:{tag}'] += 1
    for k, v in sorted(out.items()):
        print(k, v)
    texts = [r[0] for r in db.execute(
        "select content from messages where content like '%자율 결제 모드%' or content like '%Payment autonomy%'")]
    stored = collections.Counter()
    for t in texts:
        for f in leaks(t) or ['none']:
            stored[f] += 1
    print('stored_notices', len(texts), dict(stored))


if __name__ == '__main__':
    main(sys.argv[1])
