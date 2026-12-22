"""Shared helpers for the recall fixture tests (the leak scan and stemming)."""
import re

MEANING = {'paraphrase', 'cross-language', 'short-follow-up'}
BASELINES = ['lexical', 'context-concat', 'lexical-context']


def terms(text):
    return re.findall(r'[^\W_]+', text.casefold())


def facets(case):
    return re.findall(r'\[([^]]+)\]', re.match(r'(?:\[[^]]+\]\s*)*', case['note'])[0])


def assert_no_needed_overlap(data):
    rows = {row['ref']: row for row in data['rows']}
    leaks = []
    for case in data['cases']:
        if case['kind'] not in MEANING:
            continue
        assert case['needed']
        if case['kind'] == 'short-follow-up':
            assert case.get('context')
        for source in ('query', 'context'):
            for ref in case['needed']:
                for field in ('content', 'key'):
                    overlaps = [(term, token) for term in terms(case.get(source, ''))
                                for token in terms(rows[ref][field]) if token.startswith(term)]
                    # Particle cases relax only reverse (stored->query) stem
                    # separation; even they must have zero forward leakage.
                    if overlaps:
                        leaks.append((case['id'], source, field, ref, overlaps))
    assert not leaks, leaks


# Conservative content-word check: strip common English inflections and Korean
# particles/endings, then reject prefix-related stems across query splits.
# Only grammatical function words are exempt, never subject vocabulary.
FUNCTION_WORDS = {'a', 'an', 'the', 'of', 'on', 'in', 'at', 'to', 'for', 'from',
                  'with', 'by', 'and', 'or', 'is', 'are', 'do', 'does', 'my', 'i',
                  'it', 'that', 'this', 'what', 'which', 'how', 'when', 'where',
                  '좀', '만', '그', '것', '뒤', '다음', '이후', '얼마나', '정도'}


def stem(term):
    if re.fullmatch('[a-z]+', term):
        for suffix in ('ing', 'ed', 'es', 's'):
            if term.endswith(suffix) and len(term) - len(suffix) >= 4:
                return term[:-len(suffix)]
    if re.search('[가-힣]', term):
        for suffix in ('했던', '에서는', '에서', '으로', '하려던', '할', '한', '을', '를',
                       '은', '는', '이', '가', '에', '의', '만'):
            if term.endswith(suffix) and len(term) - len(suffix) >= 2:
                return term[:-len(suffix)]
    return term
