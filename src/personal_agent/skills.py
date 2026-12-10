"""SKILL-SUPPLY-02 (#961): optional, pinned skill knowledge over the existing package lifecycle.

Decision record: ``docs/skill-prep-01-interface-decision.en.md`` (#960).  A
skill is versioned know-how (an Agent Skills ``SKILL.md`` plus packaged text
resources), carried by an ordinary ``PluginRegistry`` declaration with no
tools and no roles.  It is never a tool, a permission or an executor:

* the owner's switch (``store.config('skills')``) is off by default; off, no
  Work gets a catalogue, a loader or a skill tool (``SkillLibrary.binding``);
* a Work captures the catalogue once (``SkillBinding``): the exact skill
  revisions (content digests) it may load, so a revision never changes
  under a running Work;
* a skill this Work loaded that is no longer current (switch off, package
  disabled, removed or updated) refuses the calls that use it - a reload, a
  header or a resource read - with ``skill_revoked`` (#617: a skill grants no
  authority, so the Work's other tools are unaffected); content changed on
  disk is refused at its next read (``SkillLibrary.read``);
* acquisition fetches one exact GitHub commit, stages and inspects the bytes,
  and installs only instruction/resource skills with a recognised licence.
  Scripts, hooks and executables are never run, and a skill that needs them
  is refused rather than stripped (``SkillError`` ``unsupported``).

Parsing adopts PyYAML's ``SafeLoader`` (no tag construction) with duplicate
keys refused; containment follows Microsoft Agent Framework's
``FileSkillsSource`` rules (resolved path inside the root, no link below it,
re-checked on every read).  ``allowed-tools`` is kept as metadata, never a grant.
"""
import contextlib
import fcntl
import hashlib
import io
import json
import re
import shutil
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .messages import msg
from .manifests import validate_package

#: Agent Skills frontmatter fields (agentskills.io specification).
SPEC_FIELDS = frozenset({'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'})
NAME = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
DIGEST = re.compile(r'^[0-9a-f]{64}$')
COMMIT = re.compile(r'^[0-9a-f]{40}$')
#: #960 section 6 bounds.  A load or resource read is one ordinary Work tool attempt.
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 200
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024
# Bounds compressed bytes received per repository archive, with about 4x headroom
# over Still's ~64 MB archive. Memory use is independent of this cap because reads stream.
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_BODY_BYTES = 32 * 1024
MAX_BODY_LINES = 500
MAX_RESOURCE_BYTES = 64 * 1024
CATALOGUE_ENTRIES = 32
CATALOGUE_BYTES = 8 * 1024
MAX_LOADS = 3
MAX_RESOURCE_READS = 8
#: #32: a usage-header read screens a skill before loading it: the body before its first
#: ``## `` heading, at most this many UTF-8 bytes; it never unlocks resources or counts as a load.
MAX_HEADER_BYTES = 1024
MAX_HEADER_READS = 8
#: #32: an advisory note that no available skill offered the method a request needed.
MAX_GAP_CHARS = 200
MAX_GAP_NOTES = 3
#: Files whose presence means the skill needs execution Still does not offer.
EXECUTABLE_DIRS = frozenset({'scripts', 'hooks', 'bin'})
EXECUTABLE_SUFFIXES = frozenset({'.py', '.sh', '.bash', '.zsh', '.js', '.mjs', '.cjs', '.ts', '.rb', '.pl', '.ps1',
                                 '.exe', '.bat', '.cmd', '.so', '.dylib', '.dll', '.jar', '.wasm'})
#: Resource files the worker may read as text.
TEXT_SUFFIXES = frozenset({'.md', '.txt', '.json', '.yaml', '.yml', '.csv', '.xml', '.html'})
#: Compatibility statuses a skill may be enabled with (#960 section 5).
ENABLE_STATUSES = frozenset({'supported_as_is', 'adapted'})
#: Licences accepted for an external skill: SPDX ids, and the opening words of a licence file.
SPDX_LICENCES = frozenset({'AGPL-3.0-only', 'Apache-2.0', 'MIT', 'BSD-2-Clause', 'BSD-3-Clause', 'ISC', 'MPL-2.0', 'CC0-1.0', 'CC-BY-4.0'})
LICENCE_TEXTS = (('Apache-2.0', ('apache license', 'version 2.0')), ('MIT', ('mit license',)),
                 ('MIT', ('permission is hereby granted, free of charge',)), ('MPL-2.0', ('mozilla public license', '2.0')),
                 ('BSD-3-Clause', ('redistribution and use in source and binary forms', 'neither the name')),
                 ('BSD-2-Clause', ('redistribution and use in source and binary forms',)), ('ISC', ('isc license',)))
LICENCE_NAMES = ('LICENSE', 'LICENCE', 'COPYING')
#: #1219: the pinned commit's repository-root licence files, staged beside (never inside) the skill
#: folder and used only when the folder carries no licence file of its own.
REPOSITORY_LICENCES = '.repository-licence'
MAX_REPOSITORY_LICENCES = 4
MAX_LICENCE_BYTES = 64 * 1024
#: The reviewed skills shipped with Still, under one reserved package id.
BUNDLED_PACKAGE = 'agentos'
BUNDLED_ROOT = Path(__file__).with_name('bundled_skills')
#: #963: the reference skills Still publishes, as data (``[{name, description, address}]``), so the
#: owner can add one by name even while skills are off; no code names a particular skill.
REFERENCES_FILE = Path(__file__).with_name('skill_references.json')
#: The owner's switch: ``{"enabled": bool}``; absent means off.  #1291: ``declined`` lists the
#: reference skills the owner removed, which Still never adopts again on its own.
SETTINGS_KEY = 'skills'
#: #1291: the catalogue line of a reference skill not added yet; ``skill_load`` adds it from its pin.
REFERENCE_MARK = ' (Still reference skill, added from its pinned revision on first load)'
#: #1649: the mark of a catalogue entry the plan chose for this message.  Those entries lead the
#: catalogue, so a prompt cut to its limit keeps them (``agent_runtime.cut_to_fit``'s ``keep``).
CHOSEN_MARK = ' (chosen for this message: load it with skill_load before you work)'
#: The one supported acquisition source (#960 section 6): a GitHub folder at one commit.
GITHUB_TREE = re.compile(r'^(?:https://)?github\.com/([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+)/tree/([A-Za-z0-9_.-]+)/'
                         r'([A-Za-z0-9_./-]+?)/?$')

REVOKED_TEXT = msg('skills.revoked')
UNAVAILABLE_TEXT = '이 작업에서 쓸 수 있는 스킬 목록에 없는 스킬이에요. 스킬 없이 진행하세요.'
OUTDATED_TEXT = '이 작업이 시작될 때의 스킬({skill}) 버전이 바뀌었거나 꺼져 읽지 않았어요. 스킬 없이 진행하세요.'


class SkillError(ValueError):
    """A skill refusal with a stable ``code`` (#960 section 5 vocabulary)."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


# -- format ------------------------------------------------------------------------------

_LOADER = []


def _loader():
    """``SafeLoader`` that refuses a duplicate key and any alias; PyYAML is imported only when a skill is parsed.

    Aliases are refused because a few nested ones expand into billions of
    items (review P2): frontmatter never needs them.
    """
    if not _LOADER:
        import yaml

        class Loader(yaml.SafeLoader):
            def compose_node(self, parent, index):
                if self.check_event(yaml.events.AliasEvent):
                    raise yaml.composer.ComposerError(None, None, 'aliases are not allowed', self.peek_event().start_mark)
                return super().compose_node(parent, index)

        def mapping(loader, node, deep=False):
            keys = [loader.construct_object(key, deep=deep) for key, _value in node.value]
            if len(keys) != len(set(map(repr, keys))):
                raise yaml.constructor.ConstructorError(None, None, 'duplicate key', node.start_mark)
            return yaml.SafeLoader.construct_mapping(loader, node, deep)

        Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
        _LOADER.append((yaml, Loader))
    return _LOADER[0]


def parse_frontmatter(text):
    """``(frontmatter, body)`` of a ``SKILL.md``, or ``SkillError('invalid_package')``."""
    text = text.replace('\r\n', '\n')
    if not text.startswith('---\n'):
        raise SkillError(msg('skills.missing_frontmatter'), 'invalid_package')
    head, sep, body = text[4:].partition('\n---')
    if not sep or (body and body[0] != '\n'):
        raise SkillError(msg('skills.unclosed_frontmatter'), 'invalid_package')
    yaml, loader = _loader()
    try:
        data = yaml.load(head, Loader=loader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError:
        raise SkillError(msg('skills.invalid_frontmatter'), 'invalid_package') from None
    if not isinstance(data, dict):
        raise SkillError(msg('skills.frontmatter_mapping'), 'invalid_package')
    return data, body[1:]


def usage_header(body, limit=MAX_HEADER_BYTES):
    """``(text, cut)``: the part of a skill body before its first ``## `` heading, at most ``limit`` UTF-8 bytes (#32).

    A body with no ``## `` heading has no header: ``('', True)``, so a header read can never
    return a whole skill without the full load that counts against ``MAX_LOADS`` (#32 review).
    """
    parts = re.split(r'(?m)^##\s', str(body or ''), maxsplit=1)
    if len(parts) < 2:
        return '', True
    data = parts[0].strip().encode()
    return data[:limit].decode('utf-8', 'ignore').rstrip(), len(data) > limit


def tree_digest(files):
    """The content digest of one skill: sha256 of its sorted ``{relative path: sha256}`` map."""
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _walk(root):
    """``{relative path: bytes}`` of every file under ``root``; links and oversize refused."""
    root = Path(root)
    real = root.resolve()
    if root.is_symlink() or not root.is_dir():
        raise SkillError(msg('skills.folder_missing'), 'invalid_package')
    files, total = {}, 0
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise SkillError(msg('skills.symlink', rel=rel), 'invalid_package')
        if not path.resolve().is_relative_to(real):
            raise SkillError(msg('skills.outside_path', rel=rel), 'invalid_package')
        if path.is_dir():
            continue
        if not path.is_file():
            raise SkillError(msg('skills.nonregular_file', rel=rel), 'invalid_package')
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_PACKAGE_BYTES or len(files) >= MAX_FILES:
            raise SkillError(msg('skills.package_limit'), 'invalid_package')
        files[rel] = path.read_bytes()
    return files


def _licence(frontmatter, files, repository=None):
    """``(label, recognised, source)`` of a skill's licence; a referenced file must be packaged.

    ``repository`` (``{name: bytes}``) is the pinned commit's root licence files; it
    is consulted only when the skill folder has no licence file at all, so an
    unrecognised folder licence is never replaced by the repository's (#1219).
    """
    declared = frontmatter.get('license')
    if declared is not None and not isinstance(declared, str):
        return '', False, ''
    declared = (declared or '').strip()
    if declared in SPDX_LICENCES:
        return declared, True, 'frontmatter'
    candidates = {rel: data for rel, data in files.items() if '/' not in rel and rel.upper().startswith(LICENCE_NAMES)}
    source, where = 'skill', '{}'
    if not candidates and repository:
        candidates, source, where = repository, 'repository', 'repository {}'
    named = sorted(candidates)
    # A declared non-SPDX licence counts only when it points to the packaged file (review P3):
    # "Proprietary" is not overridden by words that happen to appear in a LICENSE file.
    if declared:
        named = [rel for rel in named if rel.lower() in declared.lower()]
    for rel in named:
        head = candidates[rel][:4000].decode('utf-8', 'replace').lower()
        for spdx, words in LICENCE_TEXTS:
            if all(word in head for word in words):
                return f'{spdx} ({where.format(rel)})', True, source
    return declared[:80], False, ''


def _repository_licences(folder):
    """``{name: bytes}`` of the staged repository-root licence files; bounded, regular files only."""
    folder = Path(folder) if folder else None
    if folder is None or folder.is_symlink() or not folder.is_dir():
        return {}
    found = {}
    for path in sorted(folder.iterdir())[:MAX_REPOSITORY_LICENCES]:
        if (path.is_file() and not path.is_symlink() and path.name.upper().startswith(LICENCE_NAMES)
                and path.stat().st_size <= MAX_LICENCE_BYTES):
            found[path.name] = path.read_bytes()
    return found


def inspect_skill(root, repository_licences=None):
    """The inspected record of one skill folder: identity, statuses and file digests.

    ``repository_licences`` is the folder ``fetch_github`` staged the pinned
    commit's root licence files in; it never changes the digest.
    Never runs or imports anything from the folder.  ``invalid_package`` is
    raised for a malformed or hostile folder; anything Still could hold but
    not use is a status in ``status``.
    """
    root = Path(root)
    files = _walk(root)
    if 'SKILL.md' not in files:
        raise SkillError(msg('skills.missing_skill_md'), 'invalid_package')
    try:
        text = files['SKILL.md'].decode('utf-8')
    except UnicodeDecodeError:
        raise SkillError(msg('skills.invalid_utf8'), 'invalid_package') from None
    frontmatter, body = parse_frontmatter(text)
    name = frontmatter.get('name')
    if not isinstance(name, str) or len(name) > 64 or not NAME.match(name) or name != root.name:
        raise SkillError(msg('skills.invalid_name'), 'invalid_package')
    description = frontmatter.get('description')
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise SkillError(msg('skills.description_limit'), 'invalid_package')
    compatibility = frontmatter.get('compatibility', '')
    if not isinstance(compatibility, str) or len(compatibility) > 500:
        raise SkillError(msg('skills.compatibility_limit'), 'invalid_package')
    metadata = frontmatter.get('metadata', {})
    if not isinstance(metadata, dict):
        raise SkillError(msg('skills.metadata_mapping'), 'invalid_package')
    status, notes = set(), []
    executable = sorted(rel for rel, data in files.items()
                        if any(part.lower() in EXECUTABLE_DIRS for part in rel.split('/')[:-1])
                        or Path(rel).suffix.lower() in EXECUTABLE_SUFFIXES or data.startswith(b'#!'))
    if executable:
        status.add('scripts_or_hooks_required')
        notes.append(msg('skills.executables', files=', '.join(executable[:5])))
    extra = sorted(set(frontmatter) - SPEC_FIELDS)
    if extra:
        status.add('adapted')
        notes.append(msg('skills.extra_frontmatter', fields=', '.join(map(str, extra[:5]))))
    allowed_tools = frontmatter.get('allowed-tools') or ''
    if not isinstance(allowed_tools, str):
        raise SkillError(msg('skills.allowed_tools_text'), 'invalid_package')
    allowed_tools = allowed_tools.split()
    licence, recognised, licence_source = _licence(frontmatter, files, _repository_licences(repository_licences))
    if not recognised:
        status.add('licence_unknown')
    if len(body.encode()) > MAX_BODY_BYTES or body.count('\n') > MAX_BODY_LINES:
        raise SkillError(msg('skills.body_limit', lines=MAX_BODY_LINES, kilobytes=MAX_BODY_BYTES // 1024), 'invalid_package')
    digests = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}
    return {'name': name, 'description': ' '.join(description.split()), 'compatibility': compatibility.strip(),
            'licence': licence, 'licence_source': licence_source, 'allowed_tools': allowed_tools[:32],
            'status': sorted(status) or ['supported_as_is'], 'notes': notes,
            'files': digests, 'digest': tree_digest(digests)}


# -- source adapter: one GitHub folder at one commit --------------------------------------

class _GitHubRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to the two GitHub hosts over HTTPS (review P3)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(GITHUB_HOSTS):
            raise urllib.error.URLError('redirect outside GitHub')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


GITHUB_HOSTS = ('https://codeload.github.com/', 'https://api.github.com/')


class _BoundedStream(io.RawIOBase):
    """Count bytes read from a binary response and close it with the stream."""

    def __init__(self, response, limit):
        self._response = response
        self._remaining = limit
        self.error = None

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.closed:
            raise ValueError('I/O operation on closed stream')
        if self.error is not None:
            raise self.error
        try:
            data = self._response.read(min(len(buffer), self._remaining + 1))
        except SkillError as exc:
            self.error = exc
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            self.error = SkillError(msg('skills.download_failed'), 'source_unavailable')
            raise self.error from None
        self._remaining -= len(data)
        if self._remaining < 0:
            self.error = SkillError(msg('skills.download_limit'), 'invalid_package')
            raise self.error
        buffer[:len(data)] = data
        return len(data)

    def close(self):
        if not self.closed:
            try:
                self._response.close()
            finally:
                super().close()


def http_get(url, limit=MAX_DOWNLOAD_BYTES, timeout=30):
    """Return bounded bytes for GitHub API answers and a bounded stream for codeload."""
    if not url.startswith(GITHUB_HOSTS):
        raise SkillError(msg('skills.github_only'), 'invalid_source')
    # The commits API answers a ref with only its SHA under this documented media type
    # (the default JSON carries the whole diff).
    accept = 'application/vnd.github.sha' if url.startswith('https://api.github.com/') else 'application/octet-stream'
    request = urllib.request.Request(url, headers={'User-Agent': 'personal-agentos-skills', 'Accept': accept})
    try:
        response = urllib.request.build_opener(_GitHubRedirects).open(request, timeout=timeout)
        if url.startswith('https://codeload.github.com/'):
            return _BoundedStream(response, limit)
        with response as body:
            data = body.read(limit + 1)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SkillError(msg('skills.download_failed'), 'source_unavailable') from None
    if len(data) > limit:
        raise SkillError(msg('skills.download_limit'), 'invalid_package')
    return data


def parse_source(value, transport=http_get):
    """A pinned source from a GitHub folder address; a branch or tag is resolved to its commit now.

    ``https://github.com/<owner>/<repo>/tree/<commit|branch|tag>/<folder>``.
    The result always names one exact 40-hex commit.
    """
    match = GITHUB_TREE.match((value or '').strip())
    if not match:
        raise SkillError(msg('skills.github_url'),
                         'invalid_source')
    owner, repo, ref, path = match.groups()
    parts = path.split('/')
    if any(part in ('', '.', '..') for part in parts) or not NAME.match(parts[-1]):
        raise SkillError(msg('skills.folder_path'), 'invalid_source')
    revision = ref.lower() if COMMIT.match(ref.lower()) else None
    if revision is None:
        try:
            revision = transport(f'https://api.github.com/repos/{owner}/{repo}/commits/{ref}',
                                 limit=4096).decode('ascii').strip().lower()
        except (ValueError, AttributeError) as exc:
            if isinstance(exc, SkillError) and exc.code == 'work_mode':
                raise
            revision = ''
        if not COMMIT.match(revision):
            raise SkillError(msg('skills.commit_unavailable'), 'source_unavailable')
    return {'kind': 'github', 'repo': f'{owner}/{repo}', 'revision': revision, 'path': path,
            'uri': f'https://github.com/{owner}/{repo}', 'publisher_claim': owner}


def reference_skills(path=REFERENCES_FILE):
    """Still's published reference skills, validated; an unreadable or malformed list is empty.

    #1291 (C7): an entry whose address names one exact commit and that carries the
    content ``digest`` of that folder is ``pinned``; only a pinned entry may be
    adopted by a Work without the owner's confirmation.
    """
    try:
        rows = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    found = []
    for row in rows if isinstance(rows, list) else ():
        if not (isinstance(row, dict) and isinstance(row.get('name'), str) and NAME.match(row['name'])
                and isinstance(row.get('description'), str) and isinstance(row.get('address'), str)):
            continue
        match = GITHUB_TREE.match(row['address'])
        if not match:
            continue
        digest = row.get('digest') if isinstance(row.get('digest'), str) else ''
        pinned = bool(COMMIT.match(match.group(3)) and DIGEST.match(digest)
                      and match.group(4).rstrip('/').rsplit('/', 1)[-1] == row['name'])
        found.append({'name': row['name'], 'description': ' '.join(str(row['description']).split())[:300],
                      'address': row['address'], 'pinned': pinned,
                      **({'digest': digest, 'revision': match.group(3), 'repo': f'{match.group(1)}/{match.group(2)}',
                          'path': match.group(4).rstrip('/')}
                         if pinned else {})})
    return found


def source_address(source):
    return f"{source['uri']}/tree/{source['revision']}/{source['path']}"


def refusal_reasons(status):
    blocked = sorted(set(status) - ENABLE_STATUSES)
    reasons = {'scripts_or_hooks_required': msg('skills.requires_scripts'),
               'licence_unknown': msg('skills.unknown_license')}
    return [reasons.get(code, code) for code in blocked]


def fetch_github(source, dest, transport=http_get):
    """Stream the pinned commit's archive and extract ``source['path']`` into ``dest``.

    The only other thing written is that commit's repository-root licence files
    (#1219), into the sibling ``REPOSITORY_LICENCES`` folder, bounded.
    """
    prefix = source['path'].strip('/') + '/'
    written = count = licences = 0
    limit = MAX_ARCHIVE_BYTES
    response = transport(f"https://codeload.github.com/{source['repo']}/tar.gz/{source['revision']}", limit=limit)
    if isinstance(response, bytes):
        response = io.BytesIO(response)
    reader = response if isinstance(response, _BoundedStream) else _BoundedStream(response, limit)
    try:
        with tarfile.open(fileobj=reader, mode='r|gz') as archive:
            for member in archive:
                top, _sep, rest = member.name.partition('/')
                if ('/' not in rest and rest.upper().startswith(LICENCE_NAMES) and member.isfile()
                        and member.size <= MAX_LICENCE_BYTES and licences < MAX_REPOSITORY_LICENCES):
                    licences += 1
                    folder = Path(dest).parent / REPOSITORY_LICENCES
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / rest).write_bytes(archive.extractfile(member).read())
                    continue
                if not rest.startswith(prefix) and rest != prefix.rstrip('/'):
                    continue
                rel = rest[len(prefix):]
                if not rel:
                    continue
                parts = rel.split('/')
                if any(part in ('', '.', '..') for part in parts) or rel.startswith('/'):
                    raise SkillError(msg('skills.invalid_path'), 'invalid_package')
                if member.isdir():
                    continue
                if not member.isfile():
                    raise SkillError(msg('skills.special_file', rel=rel), 'invalid_package')
                written += member.size
                count += 1
                if member.size > MAX_FILE_BYTES or written > MAX_PACKAGE_BYTES or count > MAX_FILES:
                    raise SkillError(msg('skills.file_limit'), 'invalid_package')
                target = Path(dest, *parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.extractfile(member).read())
    except (tarfile.TarError, EOFError, OSError):
        if reader.error is not None:
            raise reader.error from None
        raise SkillError(msg('skills.archive_failed'), 'invalid_package') from None
    finally:
        reader.close()
    if not (Path(dest) / 'SKILL.md').is_file():
        raise SkillError(msg('skills.commit_folder_missing'), 'invalid_package')
    return Path(dest)


# -- library: the owner's installed and bundled skills -------------------------------------

class SkillLibrary:
    """Skills on this Still: bundled ones plus ``PluginRegistry`` declarations that carry ``skills``.

    Content is stored by digest under ``plugins/skills/<digest>/<name>/`` and
    never rewritten, so a Work pinned to a digest reads exactly those bytes.
    """

    def __init__(self, store, bundled_root=BUNDLED_ROOT, transport=http_get, work_id=None):
        self.store = store
        #: #1601: the Work this library serves; a replay's candidate arm lists its held owner skill.
        self.work_id = work_id
        self.root = Path(store.root) / 'plugins'
        self.content = self.root / 'skills'
        self.bundled_root = Path(bundled_root)
        self.transport = self._work_mode_guarded(transport)

    def _work_mode_guarded(self, transport):
        """#208 review: every GitHub request (ref resolution, tarball) asks work mode first."""
        def get(url, *args, **kwargs):
            from . import work_mode
            refused = work_mode.refusal(self.store, 'skill_acquisition')
            if refused:
                raise SkillError(refused, 'work_mode')
            return transport(url, *args, **kwargs)
        return get

    # The owner's switch.
    def enabled(self):
        try:
            value = self.store.config(SETTINGS_KEY, {})
        except Exception:
            return False
        return isinstance(value, dict) and value.get('enabled') is True

    def set_enabled(self, on):
        current = self.store.config(SETTINGS_KEY, {})
        self.store.put(SETTINGS_KEY, {**(current if isinstance(current, dict) else {}), 'enabled': bool(on)})

    # #1291: Still's pinned reference skills a Work may add on its own.
    def _settings(self):
        try:
            value = self.store.config(SETTINGS_KEY, {})
        except Exception:
            return None
        return value if isinstance(value, dict) else {}

    def _serves_replay(self):
        """#1601: whether the Work this library serves is a replay of a past request."""
        if not isinstance(self.work_id, str) or not hasattr(self.store, 'job'):
            return False
        from .owner_replay import is_replay
        try:
            return is_replay(self.store.job(self.work_id))
        except Exception:
            return False

    def adoption_open(self):
        """Whether a Work may add a reference skill on its own: skills on, or never switched (the default).

        An owner who switched skills off is never overridden (C16 #974).
        """
        settings = self._settings()
        return settings is not None and settings.get('enabled', True) is True

    def declined(self):
        """The reference skills the owner removed; Still never adds them again unless the owner asks."""
        names = (self._settings() or {}).get('declined')
        return {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()

    def _set_declined(self, name, declined):
        current = self._settings() or {}
        names = sorted((self.declined() | {name}) if declined else (self.declined() - {name}))
        self.store.put(SETTINGS_KEY, {**current, 'declined': names})

    def adoptable(self):
        """Pinned reference skills not installed, not declined and not shadowing a bundled one (#1291)."""
        if not self.adoption_open():
            return []
        if self._serves_replay():
            # #1601 review: a replay Work never adds one: adding installs a package and may switch skills
            # on, an owner-state change a replay must not make, and both arms must see the same catalogue.
            # The owner's existing skills stay loadable as for any Work.
            return []
        installed = {manifest['id']: manifest for manifest in self.installed()}
        blocked = {entry['name'] for entry in self.bundled()} | self.declined()
        return [{'skill': f"{row['name']}/{row['name']}", 'package': row['name'], 'name': row['name'],
                 'description': row['description'], 'digest': row['digest'], 'revision': row['revision'],
                 'licence': '', 'source': f"https://github.com/{row['repo']}", 'status': [],
                 'reference': row['address']}
                for row in reference_skills() if row['pinned'] and row['name'] not in blocked
                and (row['name'] not in installed or self._behind_pin(installed[row['name']], row))]

    @staticmethod
    def _behind_pin(manifest, row):
        """#1696: an enabled install of this reference's own folder whose content is not the pin's.

        Such a package is offered again as the pinned reference, so its next load moves it to
        the pin through the ordinary update (``_install`` keeps the owner's on/off choice).
        A package the owner switched off, or one from another repository or folder, stays as it is.
        """
        source = manifest.get('source') if isinstance(manifest.get('source'), dict) else {}
        return (manifest.get('enabled') is True and source.get('repo') == row['repo'] and source.get('path') == row['path']
                and [skill.get('digest') for skill in manifest.get('skills') or ()] != [row['digest']])

    # Declarations.
    def _manifest_path(self, package_id):
        return self.root / f'{package_id}.json'

    def installed(self):
        """Every skill-carrying declaration (enabled or not), validated; an invalid one is skipped."""
        rows = []
        for path in sorted(self.root.glob('*.json')) if self.root.is_dir() else ():
            try:
                manifest = validate_package(json.loads(path.read_text()))
            except (ValueError, OSError):
                continue
            if manifest.get('skills'):
                rows.append(manifest)
        return rows

    def bundled(self):
        """The reviewed skills shipped with this Still, inspected on every call (a few small files)."""
        entries = []
        if not self.bundled_root.is_dir():
            return entries
        for folder in sorted(path for path in self.bundled_root.iterdir() if path.is_dir()):
            try:
                record = inspect_skill(folder)
            except SkillError:
                continue
            if set(record['status']) <= ENABLE_STATUSES:
                entries.append(self._entry(BUNDLED_PACKAGE, record, revision='bundled', licence='AGPL-3.0-only (Still)',
                                           source='Still'))
        return entries

    @staticmethod
    def _entry(package, record, revision, licence, source):
        return {'skill': f"{package}/{record['name']}", 'package': package, 'name': record['name'],
                # One line: a declaration written by hand cannot shape the turn's sections (review P3).
                'description': ' '.join(str(record['description']).split())[:1024], 'digest': record['digest'], 'revision': revision,
                'licence': licence, 'source': source, 'status': list(record.get('status') or ())}

    def _declared(self, manifest):
        source = manifest.get('source') if isinstance(manifest.get('source'), dict) else {}
        return [self._entry(manifest['id'], skill, revision=str(source.get('revision') or ''),
                            licence=str(skill.get('licence') or ''), source=str(source.get('uri') or ''))
                for skill in manifest.get('skills') or ()
                if set(skill.get('status') or ()) <= ENABLE_STATUSES]

    def loadable(self):
        """Every skill a Work may load now, unbounded: empty when the switch is off.

        #1600: the owner's own skills (``owner_skills``) follow installed ones; like a reference
        skill (#1291) they are offered while skills were never switched, and never once switched off.
        """
        if not self.enabled():
            return self.owned() if self.adoption_open() else []
        entries = self.bundled()
        for manifest in self.installed():
            if manifest.get('enabled') is True:
                entries += self._declared(manifest)
        return entries + self.owned()

    def owned(self):
        """#1600: the owner's current skills not switched off, as catalogue entries ([] without a store)."""
        if not hasattr(self.store, 'db'):
            return []
        from .owner_skills import OwnerSkills
        try:
            return OwnerSkills(self.store, work_id=self.work_id).entries()
        except Exception:
            return []

    def owner_skill(self, value):
        """#1600: the name of the owner skill ``value`` names (``owner/<name>`` or ``<name>``), or None."""
        from .owner_skills import OWNER_PACKAGE, OwnerSkills
        wanted = ' '.join(str(value or '').split()).lower()
        name = wanted.removeprefix(OWNER_PACKAGE + '/')
        if not hasattr(self.store, 'db') or not NAME.match(name):
            return None
        return name if OwnerSkills(self.store).version(name) is not None else None

    def catalogue(self):
        """What a new Work is offered: ``loadable``, then ``adoptable`` (#1291), bounded (#960 section 6)."""
        bounded, size = [], 0
        offered = self.adoptable()
        updated = {entry['skill'] for entry in offered}   # #1696: an install behind its pin is offered as the pin
        for entry in ([entry for entry in self.loadable() if entry['skill'] not in updated] + offered)[:CATALOGUE_ENTRIES]:
            mark = REFERENCE_MARK if entry.get('reference') else ''
            size += len(f"- {entry['skill']}: {entry['description']}{mark}\n".encode())  # UTF-8 bytes, as turn_context counts
            if size > CATALOGUE_BYTES:
                break
            bounded.append(entry)
        return bounded

    def binding(self):
        """This Work's skill binding, or None (off, nothing installed, or an unreadable library)."""
        try:
            entries = self.catalogue()
        except Exception:
            return None
        return SkillBinding(self, entries) if entries else None

    def folder(self, entry):
        if entry['package'] == BUNDLED_PACKAGE:
            return self.bundled_root / entry['name']
        return self.content / entry['digest'] / entry['name']

    def current(self, entry, *, verify_content=False):
        """Whether ``entry`` (one exact revision) is still loadable by a Work: switch, enablement, digest.

        Checked against every loadable skill, not the bounded catalogue, so installing
        more skills never makes a loaded one look withdrawn (review P3).
        Setup readiness may also verify the pinned content without loading it into a Work.
        """
        try:
            present = any(item['skill'] == entry['skill'] and item['digest'] == entry['digest']
                          for item in self.loadable() + self.adoptable())
            if present and verify_content:
                self.read(entry, 'SKILL.md', 0)  # validate integrity without returning instruction text
            return present
        except Exception:
            return False

    def read(self, entry, rel, limit):
        """Text of one file of a pinned skill: inside its folder, untampered, bounded."""
        from .owner_skills import OWNER_PACKAGE, OwnerSkills
        if entry['package'] == OWNER_PACKAGE:
            # #1600: an owner skill is one SKILL.md kept by digest in the version store.
            data = OwnerSkills(self.store, work_id=self.work_id).read(entry).encode()
            if rel != 'SKILL.md':
                raise SkillError(msg('skills.file_missing'), 'skill_unavailable')
            return data[:limit].decode('utf-8', 'replace'), len(data) > limit, ['SKILL.md']
        folder = self.folder(entry)
        files = _walk(folder)  # links/escapes refused again on every read
        digests = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
        if tree_digest(digests) != entry['digest']:
            raise SkillError(msg('skills.file_changed'), 'skill_revoked')
        parts = rel.split('/') if isinstance(rel, str) else []
        if not parts or any(part in ('', '.', '..') for part in parts) or rel not in files:
            raise SkillError(msg('skills.file_missing'), 'skill_unavailable')
        if Path(rel).suffix.lower() not in TEXT_SUFFIXES:
            raise SkillError(msg('skills.text_files_only'), 'skill_unavailable')
        data = files[rel]
        text = data[:limit].decode('utf-8', 'replace')
        return text, len(data) > limit, sorted(files)

    # Acquisition (an owner-confirmed settings change; never automatic).
    def candidate_source(self, value):
        """Resolve a public folder address or a reference skill name to a pinned source."""
        published = {row['name']: row['address'] for row in reference_skills()}
        value = published.get(' '.join(str(value or '').split()).lower(), value)
        return parse_source(value, self.transport)

    def installed_at_source(self, source):
        return next((manifest for manifest in self.installed()
                     if all(manifest.get('source', {}).get(key) == source[key]
                            for key in ('repo', 'path', 'revision'))), None)

    def inspect_candidate(self, value=None):
        """Inspect public skill text in temporary staging, without installing it."""
        from .owner_skills import OWNER_PACKAGE
        if isinstance(value, str) and value.startswith(OWNER_PACKAGE + '/') and (name := self.owner_skill(value)):
            # #1600: adding an owner skill back switches it on again; nothing is fetched.
            return {'name': name, 'licence': '', 'supported': True, 'refused': [], 'installed': True, 'owner_skill': True}
        if value is None or not value.strip():
            installed = {manifest['id'] for manifest in self.installed()}
            adoptable = {entry['name'] for entry in self.adoptable()}
            return [{**row, 'installed': row['name'] in installed, 'adoptable': row['name'] in adoptable}
                    for row in reference_skills()]
        source = self.candidate_source(value)
        name = source['path'].rsplit('/', 1)[-1]
        staging = self.root / '.inspect' / uuid.uuid4().hex
        try:
            folder = fetch_github(source, staging / name, self.transport)
            record = inspect_skill(folder, staging / REPOSITORY_LICENCES)
            _, body = parse_frontmatter((folder / 'SKILL.md').read_text(encoding='utf-8'))
            header, _ = usage_header(body)
            refused = refusal_reasons(record['status'])
            return {**{key: record[key] for key in ('name', 'description', 'licence', 'licence_source',
                                                    'digest', 'status')},
                    **{key: source[key] for key in ('repo', 'path', 'revision')},
                    'address': source_address(source), 'supported': not refused, 'refused': refused,
                    'installed': self.installed_at_source(source) is not None,
                    # #1291: a pinned Still reference skill a Work may load with skill_load, no draft.
                    'adoptable': any(entry['reference'] == source_address(source).removeprefix('https://')
                                     and entry['digest'] == record['digest'] for entry in self.adoptable()),
                    'header': header, 'untrusted': True}
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def install(self, value, *, expected_digest=None, owner=True, still_adoptable=None):
        """Fetch, stage, inspect and install one external skill; returns its declaration.

        ``expected_digest`` (#1291, C7): the content must match this pin, or nothing is installed.
        ``owner``: the owner asked for this add, so a reference they removed earlier is no longer declined.
        ``still_adoptable`` (#1291, Codex P2 on #1294): checked while holding the install lock, so an
        automatic adoption never replaces a declaration the owner installed meanwhile.
        """
        # #208: nothing is fetched from GitHub while work mode is on.
        from . import work_mode
        refused = work_mode.refusal(self.store, 'skill_acquisition')
        if refused:
            raise SkillError(refused, 'work_mode')
        with self._install_lock():
            if still_adoptable is not None and not still_adoptable():
                raise SkillError(OUTDATED_TEXT.format(skill=value), 'skill_unavailable')
            manifest = self._install(value, expected_digest)
        if owner and manifest['id'] in self.declined():
            self._set_declined(manifest['id'], False)
        return manifest

    def _install(self, value, expected_digest):
        source = parse_source(value, self.transport)
        name = source['path'].rstrip('/').split('/')[-1]
        # Installs run one at a time (the settings category lock); anything left in
        # staging is an interrupted earlier install and never became a declaration.
        shutil.rmtree(self.root / '.staging', ignore_errors=True)
        staging = self.root / '.staging' / uuid.uuid4().hex
        try:
            folder = fetch_github(source, staging / name, self.transport)
            record = inspect_skill(folder, staging / REPOSITORY_LICENCES)
            if expected_digest is not None and record['digest'] != expected_digest:
                raise SkillError(msg('skills.pin_mismatch'), 'pin_mismatch')
            if reasons := refusal_reasons(record['status']):
                raise SkillError(msg('skills.not_added', reasons=' / '.join(reasons)), 'unsupported')
            package_id = record['name']
            if package_id == BUNDLED_PACKAGE or package_id in {entry['name'] for entry in self.bundled()}:
                raise SkillError(msg('skills.bundled_collision'), 'identity_collision')
            existing = self._manifest_path(package_id)
            enabled = True
            if existing.exists():
                try:
                    previous = json.loads(existing.read_text())
                except (ValueError, OSError):
                    previous = {}
                same = isinstance(previous.get('source'), dict) and all(
                    previous['source'].get(key) == source[key] for key in ('repo', 'path'))
                if not same:
                    raise SkillError(msg('skills.package_collision', package_id=package_id), 'identity_collision')
                # An update keeps the owner's on/off choice for this package (review P3).
                enabled = previous.get('enabled') is True
            skill = {key: record[key] for key in ('name', 'description', 'digest', 'licence', 'licence_source', 'compatibility',
                                                  'status', 'files')}
            if record['allowed_tools']:
                skill['allowed_tools'] = record['allowed_tools']  # foreign metadata, never a grant
            try:
                manifest = validate_package({'version': 1, 'id': package_id, 'tools': [], 'roles': [], 'enabled': enabled,
                                             'skills': [skill], 'source': source, 'adaptation': 1,
                                             'installed_at': time.time()})
            except ValueError as exc:
                raise SkillError(msg('skills.add_failed', exc=exc), 'identity_collision') from None
            target = self.content / record['digest'] / name
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(folder), str(target))
            # Written last and atomically: an interrupted install leaves no declaration.
            temporary = existing.with_suffix('.json.tmp')
            temporary.write_text(json.dumps(manifest, ensure_ascii=False))
            temporary.replace(existing)
            return manifest
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def resolve(self, value):
        """The installed package id an owner's word names (its id or its skill name).

        #1600: else the ``owner/<name>`` id of the owner skill it names.
        """
        wanted = (value or '').strip().lower()
        for manifest in self.installed():
            if wanted == manifest['id'] or wanted in {skill.get('name') for skill in manifest['skills']}:
                return manifest['id']
        if name := self.owner_skill(wanted):
            from .owner_skills import skill_id
            return skill_id(name)
        raise SkillError(msg('skills.not_installed', value=value), 'skill_unavailable')

    def remove(self, package_id):
        """Remove a declaration.  Stored content stays (Work evidence references it by digest).

        #1291: the removed name is remembered as declined, so no later Work adds it again on its own.
        """
        package_id = self.resolve(package_id)
        from .owner_skills import OWNER_PACKAGE, OwnerSkills
        if package_id.startswith(OWNER_PACKAGE + '/'):
            # #1600: removing an owner skill switches it off; its versions stay for the owner to switch on or forget.
            OwnerSkills(self.store).set_off(package_id.split('/', 1)[1], True)
            return
        self._manifest_path(package_id).unlink()
        self._set_declined(package_id, True)

    @contextlib.contextmanager
    def _install_lock(self):
        """One install at a time across this Still's processes (a Work's CLI bridge may adopt, #1291)."""
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / '.install.lock', 'a+') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def adopt(self, entry):
        """Add one pinned reference skill a Work chose to load, without a draft (#1291); its declaration.

        Only an entry ``adoptable`` lists now; the exact pinned commit is fetched and the
        content digest must equal the pin, or nothing is installed (``pin_mismatch``).
        Adding the skill grants nothing (C3, #974).  With skills never switched, adopting
        switches them on, as an owner-confirmed add does.
        """
        current = next((row for row in self.adoptable()
                        if row['skill'] == entry.get('skill') and row['digest'] == entry.get('digest')), None)
        if current is None:
            raise SkillError(OUTDATED_TEXT.format(skill=entry.get('skill')), 'skill_unavailable')
        try:   # #1696: an update of an install behind its pin puts that install back if withdrawn below
            previous = self._manifest_path(current['name']).read_text()
        except OSError:
            previous = None
        manifest = self.install(current['reference'], expected_digest=current['digest'], owner=False,
                                still_adoptable=lambda: any(row['skill'] == current['skill'] and row['digest'] == current['digest']
                                                            for row in self.adoptable()))
        # Codex P2 on #1294: the owner may switch skills off or remove this skill while it downloads.
        # Their choice wins: the adoption is withdrawn rather than overriding it.
        settings = self._settings()
        if settings is None or settings.get('enabled', True) is not True or manifest['id'] in self.declined():
            if previous is not None and manifest['id'] not in self.declined():
                # #1696 review: the earlier revision comes back with the package's current on/off
                # choice, so a package the owner switched off meanwhile stays off.
                try:
                    restored = {**json.loads(previous), 'enabled': manifest.get('enabled') is True}
                    self._manifest_path(manifest['id']).write_text(json.dumps(restored, ensure_ascii=False))
                except (TypeError, ValueError):
                    self._manifest_path(manifest['id']).write_text(previous)
            else:
                self._manifest_path(manifest['id']).unlink(missing_ok=True)
            raise SkillError(OUTDATED_TEXT.format(skill=entry.get('skill')), 'skill_unavailable')
        if manifest.get('enabled') is not True:
            # #1696 review: the owner switched this package off while its update downloaded;
            # ``_install`` kept that choice, and the in-flight load is cancelled with it.
            raise SkillError(OUTDATED_TEXT.format(skill=entry.get('skill')), 'skill_unavailable')
        switched = 'enabled' not in settings
        if switched:   # never switched: adopting is asking to use it, as a confirmed add is
            self.set_enabled(True)
        return manifest, switched

    def summary(self):
        """Owner-readable rows of the installed and bundled skills."""
        rows = [{'skill': entry['skill'], 'digest': entry['digest'], 'source': msg('skills.bundled'), 'enabled': True} for entry in self.bundled()]
        for manifest in self.installed():
            source = manifest.get('source') or {}
            rows.append({'skill': f"{manifest['id']}/{manifest['skills'][0]['name']}", 'enabled': manifest.get('enabled') is True,
                         'source': f"{source.get('repo', '?')}@{str(source.get('revision', ''))[:7]}",
                         'digest': manifest['skills'][0]['digest']})
        if hasattr(self.store, 'db'):
            from .owner_skills import OwnerSkills
            rows += OwnerSkills(self.store).summary()   # #1600
        return rows


def catalogue_ids(text):
    """#1503: the ids in SkillBinding.catalogue_text order, once each."""
    rows = re.finditer(r'^- ([^\s:]+/([^/\s:]+)): .*$', text, re.MULTILINE)
    return tuple(dict.fromkeys(row[1] for row in rows if NAME.fullmatch(row[2])))


class SkillBinding:
    """One Work's pinned skill catalogue and what it has loaded (#961).

    The host and a CLI bridge process each hold one; the bridge rebuilds it
    from the exact refs the host passed (``refs``/``from_refs``).
    """

    def __init__(self, library, entries):
        self.library = library
        self.entries = {entry['skill']: entry for entry in entries}
        self.loaded = {}
        self.loads = 0
        self.resource_reads = 0
        #: #32: skills whose usage header this Work read (and not their full body).  Their
        #: text reached the Work too, so they stay checked for currency like a load.
        self.screened = {}
        self.header_reads = 0
        self.gap_notes = 0

    def refs(self):
        return [f"{skill}@{entry['digest']}" for skill, entry in sorted(self.entries.items())]

    @classmethod
    def from_refs(cls, library, refs):
        """The binding a host handed to a bridge; refs no longer current stay listed and refuse on load."""
        # #1696 review: keyed by skill and digest, since an install behind its pin is listed beside
        # the pinned reference; each ref keeps the provenance of the revision it names.
        known = {(entry['skill'], entry['digest']): entry for entry in library.loadable() + library.adoptable()}
        entries = []
        for ref in refs or ():
            skill, _sep, digest = str(ref).partition('@')
            package, _sep, name = skill.partition('/')
            if not DIGEST.match(digest) or not NAME.match(name) or not package:
                continue
            entry = known.get((skill, digest))
            entries.append(entry or {'skill': skill, 'package': package, 'name': name, 'description': '',
                                     'digest': digest, 'revision': '', 'licence': '', 'source': '', 'status': []})
        return cls(library, entries) if entries else None

    def chosen(self, skills=()):
        """#1649: the listed ids among ``skills`` (the plan's choice), in their order, once each."""
        return tuple(dict.fromkeys(skill for skill in skills or () if skill in self.entries))

    def catalogue_text(self, chosen=()):
        """One line per listed skill; #1649: the ``chosen`` ones lead, marked, then the rest by id."""
        first = self.chosen(chosen)
        line = lambda skill, entry, mark: (f"- {skill}: {' '.join(str(entry['description']).split())}"
                                           f"{REFERENCE_MARK if entry.get('reference') else ''}{mark}")
        return '\n'.join([line(skill, self.entries[skill], CHOSEN_MARK) for skill in first]
                         + [line(skill, entry, '') for skill, entry in sorted(self.entries.items()) if skill not in first])

    def _entry(self, skill):
        entry = self.entries.get(skill if isinstance(skill, str) else '')
        if entry is None:
            raise SkillError(UNAVAILABLE_TEXT, 'skill_unavailable')
        if not self.library.current(entry):
            if entry['skill'] in self.loaded or entry['skill'] in self.screened:
                # #617: a skill this Work read was withdrawn: only calls that use it are refused.
                # Skills grant no authority (#974), so the Work's other tools are unaffected.
                raise SkillError(REVOKED_TEXT.format(skill=entry['skill']), 'skill_revoked')
            # Not loaded yet: this Work simply cannot use that revision; its other tools are unaffected.
            raise SkillError(OUTDATED_TEXT.format(skill=entry['skill']), 'skill_unavailable')
        return entry

    def recall(self, store, job_id):
        """Add the skills this Work loaded in any process, from its recorded tool events (#961 review).

        A restarted CLI bridge, or a later attempt on another route, starts with an
        empty ``loaded`` set while the worker may still hold the earlier text.  #32 review:
        the per-Work counts (loads, header reads, gap notes) are restored from the same
        events, so spreading calls across processes never exceeds a per-Work bound.
        """
        try:
            with store.db() as db:
                rows = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='skill_load' AND status='succeeded'",
                                  (job_id,)).fetchall()
                gaps = db.execute("SELECT COUNT(*) FROM tool_events WHERE job_id=? AND tool='method_gap' AND status='succeeded'",
                                  (job_id,)).fetchone()[0]
        except Exception:
            return
        headers, loads = 0, set()
        for (detail,) in rows:
            try:
                evidence = json.loads(detail).get('evidence') or {}
            except (TypeError, ValueError, AttributeError):
                continue
            if evidence.get('part') == 'header':
                headers += 1
            elif evidence.get('skill'):
                loads.add(evidence.get('skill'))
            entry = self.entries.get(evidence.get('skill'))
            if entry is not None and entry.get('reference') and entry['digest'] != evidence.get('digest'):
                # #1696 review: this Work fell back to the installed revision when the pinned update
                # could not be fetched; a rebuilt binding (host, restarted bridge, another route)
                # keeps that revision while it is installed, so the Work never switches methods midway.
                earlier = next((item for item in self.library.loadable()
                                if (item['skill'], item['digest']) == (entry['skill'], evidence.get('digest'))
                                and not item.get('reference')), None)
                if earlier is not None:
                    self.entries[entry['skill']] = entry = earlier
            if entry is not None and entry['digest'] == evidence.get('digest'):
                # #32: a header read is remembered as screened; it never unlocks resources.
                if evidence.get('part') == 'header':
                    if entry['skill'] not in self.loaded:
                        self.screened.setdefault(entry['skill'], entry)
                else:
                    self.screened.pop(entry['skill'], None)
                    self.loaded.setdefault(entry['skill'], entry)
        # The events include this process's own calls, so the larger count is the Work's.
        self.loads = max(self.loads, len(loads))
        self.header_reads = max(self.header_reads, headers)
        self.gap_notes = max(self.gap_notes, int(gaps or 0))

    def identity(self, entry):
        return {'skill': entry['skill'], 'digest': entry['digest'], 'revision': entry['revision'],
                'licence': entry['licence'], 'source': entry['source']}

    def _adopted(self, entry):
        """#1291: install a reference entry from its pin on first use; the installed entry and the receipt."""
        if not entry.get('reference'):
            return entry, None
        installed = next((item for item in self.library.loadable()
                          if item['skill'] == entry['skill'] and item['digest'] == entry['digest']), None)
        if installed is not None:   # another process or attempt of this Work added it already
            self.entries[entry['skill']] = installed
            return installed, None
        try:
            manifest, switched = self.library.adopt(entry)
        except SkillError:
            # #1696 review: an install behind its pin is offered as the pin, but an update that
            # cannot be fetched now (source outage, work mode) never takes away the installed
            # revision; that one loads as before, and the update waits for a later load.
            earlier = next((item for item in self.library.loadable()
                            if item['skill'] == entry['skill'] and not item.get('reference')), None)
            if earlier is None:
                raise
            self.entries[entry['skill']] = earlier
            return earlier, None
        installed = self.library._declared(manifest)[0]
        self.entries[entry['skill']] = installed
        return installed, {'adopted': True, 'skills_switched_on': switched, 'reference': entry['reference']}

    def load(self, skill):
        entry = self._entry(skill)
        if skill not in self.loaded and self.loads >= MAX_LOADS:
            raise SkillError(msg('skills.load_limit', count=MAX_LOADS), 'skill_limit')
        entry, adopted = self._adopted(entry)
        text, _cut, files = self.library.read(entry, 'SKILL.md', MAX_FILE_BYTES)
        if skill not in self.loaded:
            self.loads += 1
        self.loaded[skill] = entry
        self.screened.pop(skill, None)
        _frontmatter, body = parse_frontmatter(text)
        note = '스킬은 방법 안내일 뿐 권한이 아니에요. 요청과 지금 관찰한 결과가 기준이에요.'
        if adopted:
            # #1291 (C5/#955 pattern): told in passing in the answer, undone exactly by the owner's word.
            note = ' '.join([msg('skills.adopted_note', skill=entry['name']),
                             *([msg('skills.adopted_switched_note')] if adopted['skills_switched_on'] else []), note])
        elif not str(entry.get('skill', '')).startswith('agentos/'):
            # #1313: every load of an added skill, not only the one that added it, carries the
            # tell-in-passing line, so a later Work, or a long one that reloads it, still names the method.
            note = ' '.join([msg('skills.method_note', skill=entry['name']), note])
        return {**self.identity(entry), **(adopted or {}), 'instructions': body.strip()[:MAX_BODY_BYTES],
                'resources': [path for path in files if path != 'SKILL.md' and Path(path).suffix.lower() in TEXT_SUFFIXES][:40],
                'note': note}

    def header(self, skill):
        """The usage header of one skill this Work may load, to screen it before loading (#32).

        Only the body before its first ``## `` heading, at most
        ``MAX_HEADER_BYTES``; the full body is never returned, the skill is not
        counted as loaded and its resources stay closed until ``load``.
        """
        entry = self._entry(skill)
        if entry.get('reference'):
            # #1291: a reference skill is not added just to be screened; its description is the fit.
            return {**self.identity(entry), 'part': 'header', 'header': '', 'header_truncated': False,
                    'note': msg('skills.reference_header_note')}
        if self.header_reads >= MAX_HEADER_READS:
            raise SkillError(msg('skills.header_limit', count=MAX_HEADER_READS), 'skill_limit')
        text, _cut, _files = self.library.read(entry, 'SKILL.md', MAX_FILE_BYTES)
        self.header_reads += 1
        if skill not in self.loaded:
            self.screened[skill] = entry
        _frontmatter, body = parse_frontmatter(text)
        head, cut = usage_header(body)
        # #32 review: only the header, so the whole result stays inside the byte bound; the
        # description is already in the catalogue the Work was given.
        return {**self.identity(entry), 'part': 'header', 'header': head,
                'header_truncated': cut,
                'note': '머리말만 읽었어요. 요청에 맞으면 skill_load로 전체 방법을 읽고, 맞는 스킬이 없으면 스킬 없이 답하세요.'}

    def gap(self, note):
        """Note a way of working for this owner that the Work had to infer (#1031).

        The note is bounded. Recording it neither fails nor blocks the Work.
        """
        text = ' '.join(str(note or '').split())
        if not text:
            raise SkillError(msg('skills.missing_method'), 'invalid_call')
        if self.gap_notes >= MAX_GAP_NOTES:
            raise SkillError(msg('skills.gap_limit', count=MAX_GAP_NOTES), 'skill_limit')
        self.gap_notes += 1
        return {'method_gap': text[:MAX_GAP_CHARS], 'advisory': True,
                'note': '기록만 했어요. 실패가 아니니 요청에 계속 답하세요.'}

    def resource(self, skill, path):
        entry = self._entry(skill)
        if skill not in self.loaded:
            raise SkillError(msg('skills.load_first'), 'skill_unavailable')
        if self.resource_reads >= MAX_RESOURCE_READS:
            raise SkillError(msg('skills.resource_limit', count=MAX_RESOURCE_READS), 'skill_limit')
        text, cut, _files = self.library.read(entry, path, MAX_RESOURCE_BYTES)
        self.resource_reads += 1
        return {**self.identity(entry), 'path': path, 'content': text, 'truncated': cut}
