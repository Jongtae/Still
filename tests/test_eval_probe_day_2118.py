"""A real day of the owner's chat becomes judgeable items (#2118)."""
import asyncio
import json
import sqlite3
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from test_eval_probe_1864 import FakeJudge  # first: it puts evals/ on the path

from agentos_eval import cli, cli_judge, probe, redaction  # noqa: E402

ZONE = ZoneInfo('Asia/Seoul')
DAY = date(2026, 12, 22)


def _at(hour, minute=0, day=22):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


@pytest.fixture
def store(tmp_path):
    path = tmp_path / 'quickstart.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY,role,content,channel,created,job_id,delivery_projection)')
        db.execute('CREATE TABLE jobs(id,request_key)')
        db.execute('CREATE TABLE forgotten_messages(message_id)')
        db.executemany('INSERT INTO jobs VALUES(?,?)', [('own', 'tg:1'), ('run', 'prep:1'), ('quiet', 'prep:2')])
        db.executemany('INSERT INTO messages(role,content,channel,created,job_id,delivery_projection) VALUES(?,?,?,?,?,?)', [
            ('user', 'late question', 'telegram:a', _at(23, 50, 21), 'own', None),
            ('assistant', 'late answer', 'telegram:a', _at(23, 55, 21), 'own', None),
            ('user', 'run instructions', 'telegram:a', _at(0, 1), 'run', None),
            ('assistant', 'briefing', 'telegram:a', _at(0, 5), 'run', None),
            ('assistant', 'quiet run', 'web', _at(0, 6), 'quiet', None),
            ('user', 'remind me', 'telegram:a', _at(9), 'own', None),
            ('assistant', 'the wrong place', 'telegram:a', _at(9, 1), 'own', 'preview'),
            ('assistant', 'other thread', 'slack', _at(9, 1), 'own', None),
            ('assistant', 'booked', 'telegram:a', _at(9, 2), 'own', None),
            ('assistant', 'tomorrow', 'telegram:a', _at(0, 0, 23), 'own', None),
        ])
    return path


def test_a_day_holds_what_the_owner_saw_and_nothing_else(store):
    items = probe.day_items(store, DAY, ZONE)
    assert [item['reply'] for item in items] == ['briefing', 'the wrong place', 'other thread', 'booked']
    briefing, early, other, booked = items
    assert briefing['delivery'] and not booked['delivery']
    # The day before counts as context within six hours, and a run's instructions never read as the owner's words.
    assert [row['text'] for row in briefing['context']] == ['late question', 'late answer']
    # The early notice is judged as one, and the reply after it is judged with it in view, in its own channel only.
    assert early['kind'] == probe.DAY_KINDS['preview']
    assert [row['text'] for row in booked['context']] == ['remind me', 'the wrong place']
    assert other['context'] == []
    # Interleaved requests: each item names the message it answers.
    assert early['answers'] == 'remind me'
    assert 'answers' not in briefing, 'a scheduled run answers no owner message'
    told = json.loads(probe._calibration_prompt(early, ZONE, lambda text: text))['reply']
    assert told['answers_this_owner_message'] == 'remind me' and 'judge only' in told['kind']
    assert [item['reply'] for item in probe.day_items(store, DAY, ZONE, 'slack')] == ['other thread']


def test_the_report_flags_by_majority_and_leaves_an_unanswered_item_ungraded(store, monkeypatch):
    items = probe.day_items(store, DAY, ZONE, 'telegram')
    answers = iter([True, False, True, True, False, False])

    async def judge(system, prompt):
        odd = next(answers)
        body = {'odd': odd, 'why': 'named another place', 'cause_class': 'other' if odd else None, 'turn': 't1'}
        return SimpleNamespace(completion=json.dumps(body), usage=None)

    report = asyncio.run(probe.judge_day(items, judge=judge, max_judge_calls=6, zone=ZONE, trials=2))
    assert [(row['odd'], row['trials'], row['flagged']) for row in report['items']] == [
        (2, 2, True), (0, 2, False), (1, 2, False)]
    capped = asyncio.run(probe.judge_day(items, judge=FakeJudge(), max_judge_calls=1, zone=ZONE))
    assert capped['counts'] == {'messages': 3, 'flagged': 1, 'ungraded': 2}


def test_the_command_writes_a_local_report_and_prints_counts_only(store, tmp_path, monkeypatch, capsys):
    seed = tmp_path / 'seed'
    seed.mkdir()
    live = tmp_path / 'live'
    (live / 'private').mkdir(parents=True)
    monkeypatch.setattr(redaction, 'LIVE_DATA', live)
    monkeypatch.setenv('AGENTOS_EVAL_HOME', str(tmp_path / 'home'))
    judge = FakeJudge()
    monkeypatch.setattr(cli_judge, 'CliJudge', lambda *a: SimpleNamespace(generate=judge, close=lambda: None))
    before = store.read_bytes()
    assert cli.main(['probe', 'day', '--store', str(store), '--date', '2026-12-22', '--seed', str(seed),
                     '--judge', 'subscription-cli:codex', '--channel', 'telegram', '--trials', '1']) == 0
    out = capsys.readouterr().out
    assert 'the wrong place' not in out and '"flagged": 3' in out
    path = next((tmp_path / 'home').rglob('2026-12-22-*.json'))
    assert path.stat().st_mode & 0o077 == 0 and 'the wrong place' in path.read_text(encoding='utf-8')
    assert store.read_bytes() == before


def _add(store, *rows, job=None, forget=False):
    with sqlite3.connect(store) as db:
        if job:
            db.execute('INSERT INTO jobs VALUES(?,?)', job)
        for row in rows:
            ident = db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES(?,?,?,?,?)', row).lastrowid
            if forget:
                db.execute('INSERT INTO forgotten_messages VALUES(?)', (ident,))


def test_what_the_owner_forgot_reaches_neither_the_judge_nor_the_report(store):
    _add(store, ('user', 'forgotten words', 'telegram:a', _at(10), 'f'), ('assistant', 'forgotten reply', 'telegram:a', _at(10, 1), 'f'),
         job=('f', 'tg:2'), forget=True)
    _add(store, ('assistant', 'later', 'telegram:a', _at(10, 2), 'f'))
    assert 'forgotten' not in json.dumps(probe.day_items(store, DAY, ZONE))


def test_a_bundled_briefing_and_a_jobless_notice_are_deliveries(store):
    _add(store, ('assistant', 'bundle', 'telegram:a', _at(11), 'b'), job=('b', 'line-bundle:2026-12-22:1100:telegram'))
    _add(store, ('assistant', 'cap notice', 'web', _at(11, 1), 'cap:1'))
    items = {item['reply']: item for item in probe.day_items(store, DAY, ZONE)}
    assert items['bundle']['delivery'] and items['cap notice']['delivery']


def test_a_failed_judge_call_is_a_missing_vote_unless_the_route_never_worked(store):
    items = probe.day_items(store, DAY, ZONE, 'telegram')
    fake = FakeJudge()

    def failing(at):
        calls = iter(range(99))

        async def judge(*args):
            if next(calls) == at:
                raise RuntimeError('no reply')
            return await fake(*args)
        return judge

    report = asyncio.run(probe.judge_day(items, judge=failing(1), max_judge_calls=9, zone=ZONE))
    assert [row['trials'] for row in report['items']] == [1, 0, 1] and report['counts']['ungraded'] == 1
    with pytest.raises(RuntimeError):
        asyncio.run(probe.judge_day(items, judge=failing(0), max_judge_calls=9, zone=ZONE))


def test_the_reviewed_stores_own_secrets_are_redacted_by_value(store, tmp_path, monkeypatch):
    monkeypatch.setattr(redaction, 'LIVE_DATA', tmp_path / 'absent')
    (store.parent / 'private').mkdir()
    (store.parent / 'private' / 'connections.json').write_text(json.dumps({'slot': 'plainwords here'}))
    _add(store, ('assistant', 'it is plainwords here', 'telegram:a', _at(12), 'own'))
    prompts, fake = [], FakeJudge()

    async def judge(system, prompt):
        prompts.append(prompt)
        return await fake(system, prompt)

    report = asyncio.run(probe.judge_day(probe.day_items(store, DAY, ZONE), judge=judge, max_judge_calls=9, zone=ZONE,
                                         data=store.parent))
    assert 'plainwords' not in json.dumps(prompts) + json.dumps(report)
