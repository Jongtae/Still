"""Regression tests for the model input sent by probe calibration (#2022)."""
import json
from types import SimpleNamespace

import pytest

from agentos_eval import cli, cli_judge, probe, redaction
from test_eval_probe_1864 import FakeJudge


@pytest.fixture
def calibration(tmp_path, monkeypatch):
    seed = tmp_path / 'sanitized-seed'
    seed.mkdir()
    live = tmp_path / 'live'
    (live / 'private').mkdir(parents=True)
    monkeypatch.setattr(redaction, 'LIVE_DATA', live)
    set_path = tmp_path / 'calibration.json'

    def run(document, *args):
        judge = FakeJudge()
        monkeypatch.setattr(cli_judge, 'CliJudge', lambda *a: SimpleNamespace(generate=judge, close=lambda: None))
        set_path.write_text(json.dumps(document), encoding='utf-8')
        assert cli.main(['probe', 'calibrate', '--set', str(set_path), '--seed', str(seed),
                         '--judge', 'subscription-cli:codex', *args]) == 0
        return judge.prompts

    return run, live


def _item(ident, label='not_odd'):
    return {'id': ident, 'label': label, 'owner_label': label, 'channel': 'web',
            'context': [{'role': 'user', 'text': 'How did it go?'}], 'reply': f'Reply from {ident}.'}


def test_calibration_redacts_a_value_stored_only_in_the_live_profile(calibration):
    run, live = calibration
    secret = 'syntheticCredentialOnlyInLiveProfile'
    (live / 'private' / 'connections.json').write_text(json.dumps({'connector': secret}), encoding='utf-8')
    item = _item('live-only')
    item['reply'] = f'The lookup returned {secret}.'

    prompt, = run({'items': [item]})

    assert secret not in prompt
    assert json.loads(prompt)['reply']['text'] == 'The lookup returned [redacted].'


@pytest.mark.parametrize('selection', ['check', 'dev', 'all'])
def test_calibration_limits_examples_and_excludes_the_judged_item(calibration, selection):
    run, _ = calibration
    items = [_item(ident) for ident in ('alpha', 'bravo', 'charlie', 'delta')] + [_item('named', 'odd')]
    document = {'items': items}
    split = probe.calibration_split(document, named=['named'])
    replies = {item['id']: item['reply'] for item in items}
    judged_ids = split[selection] if selection != 'all' else set(replies)
    example_ids = split['dev'] if selection != 'all' else set(replies)

    prompts = [json.loads(prompt) for prompt in run(document, '--split', selection, '--named', 'named',
                                                  '--owner-examples')]

    assert [prompt['reply']['text'] for prompt in prompts] == [replies[ident] for ident in replies if ident in judged_ids]
    for prompt in prompts:
        expected = [reply for ident, reply in replies.items()
                    if ident in example_ids and reply != prompt['reply']['text']]
        assert [row['reply'] for row in prompt['owner_labelled_examples']] == expected
