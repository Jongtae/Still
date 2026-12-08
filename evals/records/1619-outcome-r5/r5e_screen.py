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
    events = db.execute("select job_id, detail from tool_events where tool='payment_autonomy'").fetchall()
    per_job = collections.Counter(r[0] for r in events)
    out = collections.Counter()
    for job_id, detail in events:
        auth = json.loads(detail)['evidence']
        label = auth['label']
        _t, _s, _r, check, _e = request_prompt_parts(label)
        note, _, exact = label.partition('\n\n보낼 요청: ')
        if '확인한 값:' in note:
            ok = '⚠️' not in note.partition('확인한 값:')[2]
        else:
            ok = check.startswith('✅') and '\n' not in check
        out['rows'] += 1
        out['ok_rows' if ok else 'mismatch_rows'] += 1
        for tag, n in {'1': 1, 'recorded': per_job[job_id]}.items():
            text = payment_autonomy_notice(auth, count=n)
            found = leaks(text)
            if ok and found:
                out[f'leak_ok_value:{tag}'] += 1
                for f in found:
                    out[f'  marker:{f}'] += 1
            if not ok and exact and exact not in text:
                out[f'mismatch_exact_unreachable:{tag}'] += 1
            if not ok and not any(w in text for w in ('⚠️', '맞춰 볼 수는 없었어요', '요청에는 없는 참고')):
                out[f'mismatch_not_said:{tag}'] += 1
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
