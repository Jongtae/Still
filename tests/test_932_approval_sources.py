"""#932/#1861: a marked Work's approval names a bounded set of readable sources."""
import json
from uuid import uuid4

from personal_agent.messages import msg
from personal_agent.self_set_writes import SOURCE_GROUPS_SHOWN, SOURCE_URLS_SHOWN, marked_lines
from test_api_requests import tool_call
from test_744_effects import READ, WRITE, after_read, host, injected_api, worker  # noqa: F401 (fixture)

READS = 55


def test_many_reads_keep_the_folded_card_and_name_every_source_group(host):
    store, service, job = host
    from personal_agent.api_requests import save_slot
    save_slot(store, 'notes', ['notes.test'], 'fixture-secret-notes-123456789', money=False)
    # Earlier reads of this Work, recorded by the host like the live mail cleanup's 55.
    for n in range(READS - 1):
        store.mark_outside_content(job['id'], {'category': 'owner-api', 'operation': 'api_request',
                                               'slot': 'notes', 'url': f"{READ['url']}/{n}"})
    sent = []
    worker(store, service, job, [{'tool_calls': [tool_call('read', 'api_request', **READ)]}, after_read],
           wire=lambda *args: injected_api(*args, sent=sent))
    assert [r[0] for r in sent] == ['GET'], 'the marked write must stay held'
    label = service._browser_request(job['id'])['label']
    assert '{"sources"' not in label and '"category":' not in label
    assert WRITE['url'] in label and 'POST' in label and 'notes' in label
    assert msg('write_allowances.source.owner-api') in label
    assert msg('write_allowances.sources', count=1) in label
    assert msg('write_allowances.sources_more', count=READS - SOURCE_URLS_SHOWN) in label
    assert f"{READ['url']}/0" in label and f"{READ['url']}/{SOURCE_URLS_SHOWN}" not in label
    folded = service.browser_step_prompt_html(job['id'])
    assert folded and len(folded) <= 3800, 'a long source list must not push the card out of its folded form'


def test_groups_count_and_bound_their_urls():
    sources = ([{'category': 'owner-api', 'operation': 'api_request', 'slot': 'mail', 'url': f'https://m.test/{n}'}
                for n in range(10)]
               + [{'category': 'owner-mail', 'operation': 'mail_search'}])
    text = marked_lines(sources, {}, '')
    api = msg('write_allowances.source.owner-api')
    mail = msg('write_allowances.source.owner-mail')
    assert text.startswith(msg('write_allowances.sources', count=2) + '\n')
    assert f'- {api}' in text and f'- {mail}' in text
    assert 'api_request' not in text and 'mail_search' not in text
    assert 'https://m.test/0' in text and f'https://m.test/{SOURCE_URLS_SHOWN}' not in text
    lines = text.splitlines()
    more = lines[lines.index(f'- {mail}') - 1]
    assert str(10 - SOURCE_URLS_SHOWN) in more


def test_recalled_sources_collapse_and_hide_identifiers():
    categories = ('owner-api', 'owner-mail', 'owner-calendar', 'unattributed-tool-evidence',
                  'future-kind', 'owner-browser-session', 'native-search', 'outside-content')
    earlier, inherited, record = (str(uuid4()) for _ in range(3))
    sources = [{'category': category, 'operation': 'earlier-exchanges', 'source_work_id': earlier}
               for category in categories]
    sources += [{'category': 'history:history:' + category, 'operation': 'inherited-context',
                 'source_work_id': inherited} for category in categories]
    sources.append({'category': 'owner-api', 'url': f'https://m.test/records/{record}'})
    lines = marked_lines(sources, {}, '').splitlines()
    distinct = len(categories) - 1  # The unknown category shares the generic label.
    assert lines[0] == msg('write_allowances.sources', count=distinct)
    assert lines[-1] == msg('write_allowances.sources_more', count=distinct - SOURCE_GROUPS_SHOWN)
    assert len(lines) == SOURCE_GROUPS_SHOWN + 3  # Heading, one URL and overflow.
    rendered = '\n'.join(lines)
    assert rendered.count(msg('write_allowances.source.owner-api')) == 1
    assert msg('write_allowances.source.outside-content') in rendered
    assert 'https://m.test/records/' in rendered
    assert all(item not in rendered for item in (*categories, earlier, inherited, record,
                                                 'earlier-exchanges', 'inherited-context'))


def test_parameters_already_in_the_label_are_not_repeated():
    body = json.dumps({'ids': ['a', 'b']})
    label = f'slot:mail / POST / https://m.test/batch\n{body}'
    text = marked_lines([{'category': 'owner-api', 'operation': 'api_request'}],
                        {'url': 'https://m.test/batch', 'body': body, 'extra': {'k': 1}}, label)
    assert 'url:' not in text and 'body:' not in text
    assert 'extra: {"k": 1}' in text
