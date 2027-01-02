#!/usr/bin/env python3
"""#2361: rerun the failed jobs of one red ``validate`` run on main once, and file what failed.

Run by .github/workflows/rerun-main.yml.  A test that fails now and then may be a real fault of the product, so a
pass on the rerun never hides the first failure: each failed test has one open issue, and every later time is a
comment on it.  A run that fails again stays red.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

REPO = os.environ.get('GITHUB_REPOSITORY', 'Jongtae/Still')
MARKER = '<!-- rerun-main: {key} -->'
POLL_SECONDS, WAIT_SECONDS = 60, 80 * 60
MESSAGE_CHARS, MAX_ISSUES = 300, 5
_FAILED = re.compile(r'(?:SUB)?FAILED(?:\(.*?\))? (tests/[^\s\[]+).*?(?: - (.*))?$')


def gh(*args):
    return subprocess.run(['gh', *args], check=True, capture_output=True, text=True).stdout


def failures(log, jobs):
    """``{test: message}`` of a failed run's log; the failed steps when the log names no test."""
    found = {}
    for line in log.splitlines():
        match = _FAILED.search(line.rstrip())
        if match:
            found.setdefault(match[1], (match[2] or '').strip())
    return found or {f"{job['name']}: {step['name']}": 'no failed test is named in the log' for job in jobs
                     if job['conclusion'] == 'failure' for step in job['steps'] if step['conclusion'] == 'failure'}


def quoted(text):
    """Log text as data: one short line that cannot close its code span or mention anybody."""
    return ' '.join(text.replace('`', "'").split())[:MESSAGE_CHARS] or 'no message'


def report(run, key, message, outcome):
    told = {'success': 'The rerun of the same commit **passed**, so this fails only now and then.',
            'failure': 'The rerun **failed too**: `main` is red and needs a fix.'}.get(
                outcome, f'The rerun did not finish ({outcome}).')
    return (f"`validate` failed on `main` at {run['head_sha'][:8]}: [attempt 1]({run['html_url']}/attempts/1).\n\n"
            f"- **Failed:** `{quoted(key)}`\n- **Message:** `{quoted(message)}`\n- {told}\n")


def file_issue(run, key, message, outcome, run_gh):
    marker, body = MARKER.format(key=quoted(key)), report(run, key, message, outcome)
    rows = json.loads(run_gh('issue', 'list', '--repo', REPO, '--state', 'open', '--label', 'bug', '--limit', '500',
                             '--json', 'number,body'))
    known = next((row['number'] for row in rows if marker in row['body']), None)
    if known:
        run_gh('issue', 'comment', str(known), '--repo', REPO, '--body', body)
        return known
    url = run_gh('issue', 'create', '--repo', REPO, '--label', 'bug', '--title', f'test: fails at times on main: {quoted(key)}'[:200],
                 '--body', f'{body}\nFiled by `rerun-main` (#2361). Later failures of this test are added as comments. '
                           f'Close it when the cause is fixed, not because a rerun passed.\n\n{marker}')
    return int(url.strip().rsplit('/', 1)[-1])


def main(run_id, run_gh=gh, sleep=time.sleep, clock=time.monotonic):
    def read():
        return json.loads(run_gh('api', f'repos/{REPO}/actions/runs/{run_id}'))
    run = read()
    if (run['path'].split('@')[0], run['event'], run['head_branch'], run['run_attempt'], run['conclusion']) != (
            '.github/workflows/validate.yml', 'push', 'main', 1, 'failure'):
        print('not a first failed validate run of main; nothing to do')
        return 0
    jobs = json.loads(run_gh('api', f'repos/{REPO}/actions/runs/{run_id}/attempts/1/jobs?per_page=100'))['jobs']
    # Read before the rerun: afterwards the run's own log is the second attempt's.
    found = failures(run_gh('run', 'view', str(run_id), '--repo', REPO, '--attempt', '1', '--log-failed'),
                     [job for job in jobs if job['name'] != 'validate'])
    run_gh('run', 'rerun', str(run_id), '--repo', REPO, '--failed')
    until, outcome = clock() + WAIT_SECONDS, 'no result in time'
    while clock() < until:
        sleep(POLL_SECONDS)
        now = read()
        if now['run_attempt'] > 1 and now['status'] == 'completed':
            outcome = now['conclusion']
            break
    for key, message in list(found.items())[:MAX_ISSUES]:
        print(f'#{file_issue(run, key, message, outcome, run_gh)} {key}: rerun {outcome}')
    return 0


if __name__ == '__main__':
    sys.exit(main(int(sys.argv[1])))
