"""#1600: the owner's own skills, a method the owner's AI learned in a Work and saved.

A Voyager-style skill library on the Agent
Skills skill-file format ``skills.py`` already adopted, kept in the
version store of procedural memory (``procedures``, reserved prefix ``SKILL_PREFIX``):

* ``skill_save`` (``propose``) keeps one Work's candidate; ``ProcedureLibrary.settle``
  makes it the skill's current version when that Work ends with an answer, whatever its goal judgment
  (#2183: learning a method is not the same as succeeding with it), and the earlier
  version stays kept for rollback;
* current owner skills are listed in a Work's skill catalogue under ``OWNER_PACKAGE``
  (``SkillLibrary.loadable``) and reach a Work only through its own ``skill_load``;
* the owner switches one off or on (``set_off``) and forgets a version through
  ``owner_forget`` (``procedure:<id>``), which puts the previous version back.

Core code stores, gates and lists a skill; it never interprets the method text or
branches on it (C16, #974).  A skill grants no authority: every action still runs
through the Work's tools and their approvals.

C17 case 3 (outside text is never the owner's instruction): the method must be the
AI's own statement.  A candidate that repeats a run of ``COPY_WORDS`` words found in
what this Work read through its tools (a page, a mail, a file, another agent's reply)
is refused before it is kept, and a skill from a Work Still marked as having read
outside content carries that provenance in the owner's listing.  Stored secret values
and credential shapes are replaced before anything is kept.
"""
import re
import time

from .messages import msg
from .procedures import CANDIDATE, CURRENT, KEPT, REF_PREFIX, SKILL_PREFIX, ProcedureLibrary
from .skills import MAX_BODY_BYTES, MAX_BODY_LINES, NAME, SETTINGS_KEY, SkillError, parse_frontmatter

#: The catalogue package of the owner's own skills (reserved: no installed package may use it).
OWNER_PACKAGE = 'owner'
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 300
#: Distinct skills one Work may propose, and current owner skills kept at once.
MAX_PROPOSALS_PER_WORK = 3
MAX_OWNER_SKILLS = 32
#: A run of this many consecutive words copied from what the Work read is outside text, not the AI's method.
COPY_WORDS = 8
#: The settings key's list of owner skills the owner switched off.
OFF_KEY = 'owner_off'
_WORD = re.compile(r'\w+', re.UNICODE)


def slot(name):
    return SKILL_PREFIX + name


def skill_id(name):
    return f'{OWNER_PACKAGE}/{name}'


def _words(text):
    return [word.casefold() for word in _WORD.findall(str(text or ''))]


def copied_run(text, sources, size=COPY_WORDS):
    """Whether ``text`` repeats ``size`` consecutive words of any of ``sources`` (case and punctuation aside)."""
    words = _words(text)
    if len(words) < size:
        return False
    seen = set()
    for source in sources:
        tokens = _words(source)
        seen.update(tuple(tokens[index:index + size]) for index in range(len(tokens) - size + 1))
    return any(tuple(words[index:index + size]) in seen for index in range(len(words) - size + 1)) if seen else False


def source_text(name, description, body):
    """The skill file text of one owner skill: generated frontmatter, then the method body."""
    import yaml
    head = yaml.safe_dump({'name': name, 'description': description}, allow_unicode=True, sort_keys=False,
                          default_flow_style=False, width=10_000)
    return f'---\n{head}---\n\n{body.strip()}\n'


class OwnerSkills:
    def __init__(self, store, clock=time.time, *, work_id=None):
        self.store, self.clock = store, clock
        self.library = ProcedureLibrary(store, clock)
        #: #1601: for a replay's candidate arm, ``(slot, candidate row id)`` stands in for that slot's current version.
        self.overlay = None
        if work_id:
            from .owner_replay import OwnerReplay
            try:
                self.overlay = OwnerReplay(store, clock).skill_overlay(work_id)
            except Exception:
                self.overlay = None

    # -- the owner's switch per skill ------------------------------------------------
    def _settings(self):
        value = self.store.config(SETTINGS_KEY, {})
        return value if isinstance(value, dict) else {}

    def off(self):
        names = self._settings().get(OFF_KEY)
        return {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()

    def set_off(self, name, off):
        if self.version(name) is None:
            raise SkillError(msg('owner_skills.not_found', name=name), 'skill_unavailable')
        names = sorted((self.off() | {name}) if off else (self.off() - {name}))
        self.store.put(SETTINGS_KEY, {**self._settings(), OFF_KEY: names})

    # -- reads ---------------------------------------------------------------------
    def _current_rows(self):
        with self.store.db() as db:
            rows = [self.library._row(row) for row in db.execute(
                'SELECT * FROM procedure_versions WHERE slot LIKE ? AND state=? ORDER BY slot',
                (SKILL_PREFIX + '%', CURRENT))]
            if self.overlay:
                slot_name, row_id = self.overlay
                candidate = self.library.candidate(row_id, db)
                if candidate and candidate['slot'] == slot_name:
                    rows = sorted([row for row in rows if row['slot'] != slot_name] + [candidate], key=lambda row: row['slot'])
        return rows

    def version(self, name):
        """The current version row of owner skill ``name``, or None."""
        return self.library.current(slot(name)) if isinstance(name, str) and NAME.match(name) else None

    def _entry(self, row):
        name = row['slot'][len(SKILL_PREFIX):]
        try:
            frontmatter, _body = parse_frontmatter(row['source'])
        except SkillError:
            return None
        return {'skill': skill_id(name), 'package': OWNER_PACKAGE, 'name': name,
                'description': ' '.join(str(frontmatter.get('description') or '').split())[:MAX_DESCRIPTION_CHARS],
                'digest': row['digest'], 'revision': f"v{row['version']}" if row['version'] else 'candidate',
                'licence': '', 'source': OWNER_PACKAGE,
                'status': [], 'ref': REF_PREFIX + row['id'],
                'outside_content': bool(row['stats'].get('outside_content'))}

    def entries(self, *, include_off=False):
        """Current owner skills as catalogue entries (the ones the owner switched off only with ``include_off``)."""
        off = set() if include_off else self.off()
        rows = [self._entry(row) for row in self._current_rows()]
        return [entry for entry in rows if entry is not None and entry['name'] not in off]

    def read(self, entry):
        """The exact skill file text of a pinned owner skill revision, while it is the current one."""
        with self.store.db() as db:
            row = db.execute('SELECT source FROM procedure_versions WHERE slot=? AND digest=? AND state=?',
                             (slot(entry['name']), entry['digest'], CURRENT)).fetchone()
            if row is None and self.overlay and self.overlay[0] == slot(entry['name']):
                row = db.execute('SELECT source FROM procedure_versions WHERE id=? AND slot=? AND digest=? AND state=?',
                                 (self.overlay[1], self.overlay[0], entry['digest'], CANDIDATE)).fetchone()
        if row is None:
            raise SkillError(msg('skills.file_changed'), 'skill_revoked')
        return row['source']

    def summary(self):
        """Owner-readable rows of every current owner skill, switched off or not."""
        off = self.off()
        return [{'skill': entry['skill'], 'digest': entry['digest'], 'enabled': entry['name'] not in off,
                 'source': msg('owner_skills.source_outside' if entry['outside_content'] else 'owner_skills.source',
                               version=entry['revision'], ref=entry['ref']),
                 'ref': entry['ref'], 'owner_skill': True}
                for entry in self.entries(include_off=True)]

    # -- the worker's proposal -------------------------------------------------------
    def propose(self, work_id, name, description, body, *, read_texts=(), outside_sources=()):
        """Keep this Work's candidate for owner skill ``name``; it becomes current only through ``settle``.

        ``read_texts``: what this Work read through its tools; ``outside_sources``: Still's own
        outside-content marks of this Work (``QuickStore.outside_content_sources``).
        """
        from .current_context import redact_known_secrets
        if not isinstance(work_id, str) or not work_id:
            raise SkillError(msg('owner_skills.no_work'), 'skill_unavailable')
        name = name.strip() if isinstance(name, str) else ''
        if len(name) > MAX_NAME_CHARS or not NAME.match(name):
            raise SkillError(msg('owner_skills.invalid_name', limit=MAX_NAME_CHARS), 'invalid_call')
        try:
            # The name becomes the slot, the frontmatter, the receipt and every later catalogue line, so
            # a name holding a stored secret value or a credential shape is refused, never masked.
            named_secret = redact_known_secrets(self.store, name) != name
        except Exception:
            raise SkillError(msg('owner_skills.redaction_unavailable'), 'redaction_unavailable') from None
        if named_secret:
            raise SkillError(msg('owner_skills.secret_name'), 'secret_in_name')
        description = ' '.join(str(description or '').split()) if isinstance(description, str) else ''
        if not description or len(description) > MAX_DESCRIPTION_CHARS:
            raise SkillError(msg('owner_skills.invalid_description', limit=MAX_DESCRIPTION_CHARS), 'invalid_call')
        body = str(body or '').replace('\r\n', '\n').strip() if isinstance(body, str) else ''
        if not body or len(body.encode()) > MAX_BODY_BYTES or body.count('\n') > MAX_BODY_LINES:
            raise SkillError(msg('skills.body_limit', lines=MAX_BODY_LINES, kilobytes=MAX_BODY_BYTES // 1024), 'invalid_call')
        if copied_run(description + '\n' + body, read_texts):
            # C17 case 3: a method copied from a page, mail or another agent would reach every later Work
            # as standing guidance; the AI restates what worked in its own words instead.
            raise SkillError(msg('owner_skills.copied_outside', words=COPY_WORDS), 'copied_outside_text')
        try:
            description, body = redact_known_secrets(self.store, description), redact_known_secrets(self.store, body)
        except Exception:
            raise SkillError(msg('owner_skills.redaction_unavailable'), 'redaction_unavailable') from None
        with self.store.db() as db:
            proposed = {row[0] for row in db.execute('SELECT slot FROM procedure_versions WHERE state=? AND work_id=? AND slot LIKE ?',
                                                     (CANDIDATE, work_id, SKILL_PREFIX + '%'))}
            known = {row[0] for row in db.execute('SELECT DISTINCT slot FROM procedure_versions WHERE state IN (?,?) AND slot LIKE ?',
                                                  (CURRENT, KEPT, SKILL_PREFIX + '%'))}
        if slot(name) not in proposed and len(proposed) >= MAX_PROPOSALS_PER_WORK:
            raise SkillError(msg('owner_skills.proposal_limit', count=MAX_PROPOSALS_PER_WORK), 'skill_limit')
        if slot(name) not in known and len(known) >= MAX_OWNER_SKILLS:
            raise SkillError(msg('owner_skills.skill_limit', count=MAX_OWNER_SKILLS), 'skill_limit')
        categories = sorted({str(source.get('category') or 'outside-content') for source in outside_sources
                             if isinstance(source, dict)})[:8]
        stats = {'outside_content': bool(outside_sources), 'outside_categories': categories} if outside_sources else {}
        row_id = self.library.propose(work_id, slot(name), source_text(name, description, body), [], stats=stats,
                                      owner_skill=True)
        return {'skill': skill_id(name), 'state': CANDIDATE, 'candidate': REF_PREFIX + row_id,
                'outside_content': bool(outside_sources),
                'note': msg('owner_skills.proposed_note')}


def saved_line(row):
    """The owner-facing line of one owner skill ``settle`` saved, or None for any other slot."""
    if not str(row.get('slot') or '').startswith(SKILL_PREFIX):
        return None
    return msg('owner_skills.saved', name=row['slot'][len(SKILL_PREFIX):])

