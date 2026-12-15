"""The chat form of a worker's answer: measured by Still, reshaped by the owner's AI (#1901).

A sample of delivered chat answers rendered correctly and broke no voice rule, yet read
badly: many bold spans, so nothing stood out, and paragraphs or list items that were walls
of text.  The voice rule alone did not hold because nothing measured form.  Here Still only
measures general form signals of a Markdown answer, with the same parser the iMessage
surface uses (markdown-it-py), and checks a rewrite: the owner's Judgment AI does the
rewriting (C16).  A rewrite is kept only when it carries exactly the same numbers and links
as the answer, is no longer and reads no worse; otherwise the answer is sent as written.

No domain, site, provider or task is named here: the signals are the same for every answer.
"""

from __future__ import annotations

import re

from markdown_it import MarkdownIt

#: The parser the iMessage surface renders with, without linkify (links are found separately).
_MARKDOWN = MarkdownIt('commonmark').enable(['table', 'strikethrough'])

#: Bold spans past this many leave nothing standing out in a chat answer.
MAX_BOLD = 3
#: A paragraph (outside a list) longer than this reads as a wall of text on a phone.
MAX_PARAGRAPH_CHARS = 320
#: A list item longer than this is a paragraph wearing a bullet.
MAX_ITEM_CHARS = 220
#: About one and a half phone screens of chat text.
MAX_CHARS = 1200
#: A longer answer is a document the owner asked for; its form is left as written.
MAX_RESHAPE_CHARS = 6000

#: A bare address in text; trailing sentence punctuation and an unbalanced ``)`` are not part of it.
_BARE_URL = re.compile(r'https?://[^\s<>]+')
#: A number with its sign: a rewrite that turns -1.37 into +1.37 changed it.
_NUMBER = re.compile(r'[-+\u2212]?\d+(?:[.,:]\d+)*')


def form_signals(text):
    """The form signals of one Markdown answer.

    ``bold`` counts strong spans; ``paragraph`` is the longest paragraph outside a list and
    ``item`` the longest list item, in characters of their text; ``chars`` the whole answer's
    length; ``code`` and ``table`` say whether it carries a code block or a table.
    """
    text = str(text or '')
    signals = {'bold': 0, 'paragraph': 0, 'item': 0, 'chars': len(text.strip()), 'code': False, 'table': False}
    depth = 0
    item = 0
    for token in _MARKDOWN.parse(text):
        kind = token.type
        if kind in ('fence', 'code_block'):
            signals['code'] = True
        elif kind == 'table_open':
            signals['table'] = True
        elif kind == 'list_item_open':
            if depth == 0:
                item = 0
            depth += 1
        elif kind == 'list_item_close':
            depth -= 1
            if depth == 0:
                signals['item'] = max(signals['item'], item)
        elif kind == 'inline':
            signals['bold'] += sum(child.type == 'strong_open' for child in token.children or ())
            length = len(_plain(token))
            if depth:
                item += length
            else:
                signals['paragraph'] = max(signals['paragraph'], length)
    return signals


def _plain(inline):
    """The visible text of one inline token: link targets and markup left out."""
    return ''.join(child.content for child in inline.children or () if child.type in ('text', 'code_inline'))


def needs_reshaping(signals):
    """True when an answer read as a chat message measurably exceeds a chat form limit.

    An answer with a code block is left as written (its form is the code's), and so is one
    past ``MAX_RESHAPE_CHARS``.
    """
    if signals['code'] or signals['chars'] > MAX_RESHAPE_CHARS:
        return False
    return (signals['bold'] > MAX_BOLD or signals['paragraph'] > MAX_PARAGRAPH_CHARS
            or signals['item'] > MAX_ITEM_CHARS or signals['chars'] > MAX_CHARS)


def _bare_url(match):
    url = match.rstrip('.,;:!?\'"')
    while url.endswith(')') and url.count(')') > url.count('('):
        url = url[:-1].rstrip('.,;:!?\'"')
    return url


def _facts(text):
    """The links and the signed numbers one text carries.

    Links are complete destinations: a Markdown link's or autolink's target as the parser reads
    it, and a bare address in the text.  Numbers are read from the text the owner sees, never
    from a link target.
    """
    links, seen = set(), []
    for token in _MARKDOWN.parse(text):
        if token.type in ('fence', 'code_block'):
            seen.append(token.content)
        for child in token.children or ():
            if child.type == 'link_open':
                links.add(child.attrGet('href'))
            elif child.type in ('text', 'code_inline'):
                seen.append(child.content)
    visible = '\n'.join(seen)
    links.update(_bare_url(url) for url in _BARE_URL.findall(visible))
    return set(_NUMBER.findall(_BARE_URL.sub(' ', visible))), links


def keeps_content(answer, reshaped):
    """True when ``reshaped`` may be sent in place of ``answer``.

    It carries exactly the same numbers and links (none dropped, none added), is not longer,
    and on every form signal stays within its limit or at most where the answer already was
    (turning long list items into short paragraphs may lengthen a paragraph up to the limit).
    """
    if not isinstance(reshaped, str) or not reshaped.strip():
        return False
    answer, reshaped = str(answer or '').strip(), reshaped.strip()
    if len(reshaped) > len(answer) or _facts(reshaped) != _facts(answer):
        return False
    before, after = form_signals(answer), form_signals(reshaped)
    limits = {'bold': MAX_BOLD, 'paragraph': MAX_PARAGRAPH_CHARS, 'item': MAX_ITEM_CHARS}
    return (after['code'] == before['code']
            and all(after[name] <= max(before[name], limit) for name, limit in limits.items()))
