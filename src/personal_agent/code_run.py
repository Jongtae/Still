"""CONNECT-CODE-01 (#1380): the owner's AI runs code it wrote, in an isolated sandbox.

C16: the owner's AI reads an API's documentation and writes the code a
developer would write; Still only removes the blocker that the AI has no safe
place to run it.  The pinned Anthropic sandbox-runtime (Seatbelt on macOS,
bubblewrap on Linux) isolates the run: the owner's home is unreadable, only the
run's own temporary directory is writable, and every outbound HTTP request is
asked of this process before it leaves (``runner.mjs``).  Nothing here knows
what the code is for; no service, site or API shape is named.

Runs only read: GET/HEAD to the hosts the AI declared, plus the non-GET
requests the owner reviewed as reads for a code-run secret set (a token
exchange, for example).  A secret set's values reach the run masked (substituted
on egress to its hosts) or, when the owner saw they are used inside the code,
as real values with egress limited to those hosts.  A state change to a secret
set's host is claimed once through the existing ``api_requests`` effect guard;
on a set the owner marked as moving money it also needs the owner's exact
approval (#1456, #619).  A non-GET request to any other host is refused.

Design: ``docs/connect-code-run-design.en.md``.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from contextlib import ExitStack

from . import issued_tokens, node_runtime
from .messages import msg
from .prompt_files import prompt
from .refusal_resolutions import problem, refusal_code

LOG = logging.getLogger(__name__)

RUNTIME_PACKAGE = '@anthropic-ai/sandbox-runtime'
RUNTIME_VERSION = '0.0.79'
SOURCE = Path(__file__).resolve().parent / 'sandbox'
RUNTIME_FILES = ('package.json', 'package-lock.json', 'runner.mjs')
MAX_CODE_BYTES = 64 * 1024
MAX_PACKAGES = 16
MAX_HOSTS = 16
MAX_SECRET_SETS = 4
OUTPUT_BYTES = 16 * 1024
MAX_SECONDS = 120
INSTALL_SECONDS = 180
#: Grace for the runner to start its proxies and report after the code's own timeout.
RUNNER_GRACE = 30
#: #2138: each run's runner gets its own temporary folder here (sandbox-runtime writes its certificate authority, key,
#: trust bundle and sockets to it), which Still removes once the runner has exited, however the run ended.
RUNNER_TMP_PARENT = '/tmp'
RUNNER_TMP_PREFIX = 'still-code-run-'
#: Folders a stopped Still left behind: removed once a day old, which no run is.
LEFTOVER_SECONDS = 86400
#: The certificate folders runners left directly in ``/tmp`` before each run had its own folder (the runner was
#: started without ``TMPDIR``).  The name is sandbox-runtime's, not Still's, so only folders made before that change
#: and long idle go: another tool's live folder there would be younger than ``LEGACY_IDLE_SECONDS`` or newer.
LEGACY_RUNNER_DIR = re.compile(r'srt-ca-[A-Za-z0-9]{6}')
LEGACY_RUNNER_FILES = frozenset({'ca.crt', 'ca.key', 'trust-bundle.crt'})
LEGACY_BEFORE = 1797984000  # 2026-12-23T00:00:00Z
LEGACY_IDLE_SECONDS = 3 * 86400
SWEEP_EVERY_SECONDS = 3600
_swept = {'at': None}
_sweep_lock = threading.Lock()
MIN_NODE = 18
PACKAGE_INDEX = ('pypi.org', 'files.pythonhosted.org')
READ_METHODS = frozenset({'GET', 'HEAD'})
PIN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}==[A-Za-z0-9][A-Za-z0-9.+!_-]{0,49}$')
HOST = re.compile(r'^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$')
NODE_CANDIDATES = ('/opt/homebrew/bin/node', '/usr/local/bin/node', '/usr/bin/node')
UNAVAILABLE_TEXT = '이 Mac에 Node.js 18 이상이 없어 코드를 실행할 수 없어요.'
#: #593: the pinned Node.js could not be downloaded or did not match; nothing ran.
NODE_DOWNLOAD_FAILED_TEXT = '코드 실행에 필요한 Node.js를 받지 못해 코드를 실행하지 않았어요.'
#: #1456: what the run's code is told when a payment request waits for the owner's approval (#619: only
#: a set the owner marked as moving money asks; another state change is sent without an approval).
APPROVAL_REQUESTED_TEXT = ('this request changes state on a connection the owner marked as able to move money, so '
                           'Still asked the owner to approve exactly this request '
                           '(method, path, query and body). First check it is the change the owner asked for: if it is a '
                           'lookup or a helper sent with the wrong method (the API documents it as GET), it was a mistake, '
                           'so do not stop here; fix the code and run again, and tell the owner to ignore that approval '
                           'request. If it is the change itself, do not retry it in this run. End this attempt and tell the owner '
                           'in one or two plain sentences what is waiting for approval (what it does, in their terms); do '
                           'not repeat how to approve, which the approval message itself says, and never call it a '
                           'Telegram message or a request ID; once approved, run the same code again and this exact request is '
                           'sent once. The approval message Still sends has no button: the owner approves by reacting '
                           'with a thumbs-up to it or replying that they approve, so never tell them to press a button. '
                           'Only when the API\'s own documentation sends this request as POST (or another non-GET method) '
                           'and it changes nothing (it only issues a token, computes a hash or a signature), it should not '
                           'need an approval each time: propose adding it to the set\'s reviewed reads with settings_change '
                           'api_connections connect (the same set JSON with this "METHOD host/path" added to reads, '
                           'continue_work=yes); the owner confirms once and no key is asked for again. A lookup the '
                           'documentation sends as GET is fixed in the code instead, never registered.')
#: #1456: the longest request body Still shows the owner for approval (the runner's bodyText bound).
APPROVAL_BODY_CHARS = 16 * 1024
#: #1470: the AI's owner-facing description of a state change, and the line that introduces the exact request.
APPROVAL_NOTE_CHARS = 300
#: #953 (owner choice 2026-11-17): a state change the owner must approve carries the AI's plain words.
APPROVAL_NOTE_REQUIRED = ('this change needs the owner\'s approval, and an approval request needs approval_note: one or two '
                          'short lines in the owner\'s language saying what it changes (what, how many, at what price, '
                          'when). Nothing was sent and no approval was requested; call again with approval_note.')
CONNECTOR_APPROVAL_NOTE_SUFFIX = (' For a connector, call mcp__agentos__connector_approval_note with the same tool_name '
                                  'and exact input plus approval_note, then call the connector tool again unchanged.')


def approval_note_text(note):
    """The AI's approval note (#1470) on at most a few clean lines, or ``''`` (#953: shared by every request tool)."""
    if not isinstance(note, str):
        return ''
    return '\n'.join(' '.join(line.split()) for line in note.splitlines() if line.strip())[:APPROVAL_NOTE_CHARS]
APPROVAL_EXACT_LABEL = '보낼 요청:'
APPROVAL_CONTENT_LABEL = '내용:'
#: Owner choice 2026-10-14 (clear signing, after ERC-7730): the labelled values the owner reads instead of the
#: raw request, each checked by Still against the exact field of the request that is approved.
APPROVAL_FIELDS_LABEL = '확인한 값:'
APPROVAL_FIELDS_OK = '✅ 위 값은 실제로 보낼 요청과 같아요.'
APPROVAL_FIELDS_MISMATCH = '⚠️ 설명한 값을 실제 요청에서 찾지 못했어요. 아래 원문을 확인해 주세요.'
APPROVAL_FIELDS_CONTEXT = '요청에는 없는 참고 설명: {fields}'
APPROVAL_FIELDS_UNLABELED = '그 밖의 항목 {count}개는 아래 원문에 있어요.'
MAX_APPROVAL_FIELDS = 12
APPROVAL_MONEY_LINE = '돈이 오가는 요청이에요.'
#: #1486: a run with a saved or proposed library starts here.  ``python -I`` keeps the run
#: directory off ``sys.path``, so the launcher puts it back and runs ``main.py`` as ``__main__``.
LAUNCHER = "import runpy,sys;sys.path.insert(0,'.');runpy.run_path('main.py',run_name='__main__')"
#: #1833 (review fix 4 on #1848): the temporary folder sandbox-runtime would share between every sandbox.
SHARED_TMP = ('/tmp/claude', '/private/tmp/claude')
#: #1833: a run that writes a line's workspace starts under a per-file size limit (``RLIMIT_FSIZE``, bytes in
#: argv[1]) and then execs the run's own command; CPython ignores SIGXFSZ, so a larger write fails as EFBIG.
LIMIT_LAUNCHER = ('import os,resource,sys;n=int(sys.argv[1]);h=resource.getrlimit(resource.RLIMIT_FSIZE)[1];'
                  'n=n if h==resource.RLIM_INFINITY else min(n,h);resource.setrlimit(resource.RLIMIT_FSIZE,(n,n));'
                  'os.execv(sys.argv[2],sys.argv[2:])')
#: #1486: appended to a library module.  It wraps each public function to count its calls and
#: failures and, when the run ends, writes them with the functions' signatures, first docstring
#: lines, required parameters and ``EXAMPLES`` to a report file.  The report is the AI's own
#: untrusted account: bounded and validated before use, never a grant.
LIBRARY_FOOTER = '''

def _agentos_library_report():
    import atexit, functools, inspect, json, os, sys
    module = sys.modules[__name__]
    calls, described = {}, []
    for name, value in list(vars(module).items()):
        if name.startswith('_') or not inspect.isfunction(value) or value.__module__ != __name__:
            continue
        try:
            signature = inspect.signature(value)
            text = str(signature)
            required = [item.name for item in signature.parameters.values()
                        if item.default is item.empty and item.kind in (item.POSITIONAL_ONLY, item.POSITIONAL_OR_KEYWORD, item.KEYWORD_ONLY)]
        except (TypeError, ValueError):
            text, required = '(...)', []
        lines = (inspect.getdoc(value) or '').strip().splitlines()
        described.append({'name': name, 'signature': text, 'doc': lines[0] if lines else '', 'required': required})

        def wrap(function=value, name=name):
            @functools.wraps(function)
            def call(*args, **kwargs):
                counts = calls.setdefault(name, [0, 0])
                try:
                    result = function(*args, **kwargs)
                except BaseException:
                    counts[1] += 1
                    raise
                counts[0] += 1
                return result
            return call
        setattr(module, name, wrap())
    examples = getattr(module, 'EXAMPLES', None)
    try:
        json.dumps(examples)
    except (TypeError, ValueError):
        examples = None
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), @REPORT@)

    def report():
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump({'functions': described, 'examples': examples, 'calls': calls}, handle)
    atexit.register(report)


_agentos_library_report()
'''
LIBRARY_REPORT_BYTES = 64 * 1024
#: Work id -> the arguments of the run that asked the owner to approve a request (``rerun: approved``).
APPROVAL_RUNS_KEY = 'code_run_approval_runs'
LIBRARY_HINT = prompt('code_run_library_hint')
#: #2034: how a sign-in Still answered itself is named in the run's requests.
HELD_TOKEN = 'the still valid token issued earlier; the service issued no new one'
#: How long a sign-in waits for the answer of the same one already on its way.
SIGN_IN_WAIT_SECONDS = 10
#: #770: what a run that used a saved library says when one of its functions raised.
SAVED_FUNCTION_FAILED = ('These saved functions raised an error in this run: {functions}. They are code written for '
                         'earlier requests, not fixed tools: read the error, fix its cause (an argument they lack, a '
                         'changed response, a bug) and finish the request now, by writing that step in your code or by '
                         'running again with library set to the whole corrected module. Fixing them is not the owner\'s task.')
#: #1486: the parameter-flow check calls each function with its two examples; what it would send is
#: recorded, reads go through as in any run, and nothing else is sent or asked of the owner.
CHECK_TEXT = 'parameter check: Still recorded this request and did not send it'
CHECK_SESSION_SECONDS = 30
CHECK_TOTAL_SECONDS = 120
MAX_CHECKED_FUNCTIONS = 8
MAX_CHECKED_REQUESTS = 50
#: #1446: headers of a run's status GET that Still does not copy when it sends that GET itself:
#: connection-level ones and an encoding its transport would not decode.
UNFORWARDED_HEADERS = frozenset({'host', 'connection', 'keep-alive', 'proxy-connection', 'proxy-authorization',
                                 'transfer-encoding', 'te', 'trailer', 'upgrade', 'content-length', 'accept-encoding'})
#: ``runner.mjs`` HEADER_COUNT and HEADER_CHARS: a header list or value at these bounds may be cut.
RUNNER_HEADER_COUNT, RUNNER_HEADER_CHARS = 64, 2048


class CodeRunError(ValueError):
    """A refused or failed code run with a stable ``code``."""

    def __init__(self, message, code, requires=None):
        super().__init__(message)
        self.code, self.requires = code, requires


class _RequestRefusal(str):
    """The existing wire reason, with its host-side refusal code."""

    def __new__(cls, code, detail):
        reason = super().__new__(cls, detail)
        reason.refusal_code = code
        return reason


def _refuse_request(code, detail):
    return False, _RequestRefusal(code, detail)


def _request_error(error):
    code = 'effect_unknown' if getattr(error, 'effect', None) == 'unknown' else refusal_code(error)
    return _refuse_request(code or 'code_run_failed', str(error))


def find_node(which=shutil.which, run=subprocess.run):
    """The absolute path of a Node.js >= 18, or None."""
    for candidate in (which('node'), *NODE_CANDIDATES):
        if not candidate or not os.path.isfile(candidate) or not os.access(candidate, os.X_OK):
            continue
        try:
            done = run([candidate, '--version'], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
            major = int(done.stdout.strip().lstrip('v').split('.')[0])
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        if done.returncode == 0 and major >= MIN_NODE:
            return os.path.realpath(candidate)
    return None


def _runtime_digest():
    digest = hashlib.sha256()
    for name in RUNTIME_FILES:
        digest.update(name.encode() + b'\0' + (SOURCE / name).read_bytes() + b'\0')
    return digest.hexdigest()


def _remove_tree(path):
    """Remove one folder Still made, without following a link out of it."""
    shutil.rmtree(path, ignore_errors=True)


def sweep_leftovers(parent=RUNNER_TMP_PARENT, *, now=None):
    """#2138: remove run folders older than a day that this user's code runs left in ``parent``.

    Only exact names (``RUNNER_TMP_PREFIX`` and the earlier runner's ``srt-ca-XXXXXX`` holding only its certificate
    files), owned by this user, real folders, never a link; a run lasts minutes, so none of them is in use.
    """
    now = time.time() if now is None else now
    uid = os.getuid()
    try:
        names = os.listdir(parent)
    except OSError:
        return 0
    removed = 0
    for name in names:
        ours = name.startswith(RUNNER_TMP_PREFIX)
        if not ours and not LEGACY_RUNNER_DIR.fullmatch(name):
            continue
        path = os.path.join(parent, name)
        try:
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or now - info.st_mtime < LEFTOVER_SECONDS:
                continue
            if not ours and (info.st_mtime >= LEGACY_BEFORE or now - info.st_mtime < LEGACY_IDLE_SECONDS):
                continue
            if not ours:
                entries = os.listdir(path)
                if not set(entries) <= LEGACY_RUNNER_FILES or not all(
                        stat.S_ISREG(os.lstat(os.path.join(path, entry)).st_mode) for entry in entries):
                    continue
                for entry in entries:
                    os.unlink(os.path.join(path, entry))
                os.rmdir(path)
            else:
                _remove_tree(path)
            removed += 1
        except OSError:
            continue
    return removed


def _sweep_in_background():
    """At most once an hour per process, off the run's own thread."""
    with _sweep_lock:
        if _swept['at'] is not None and time.monotonic() - _swept['at'] < SWEEP_EVERY_SECONDS:
            return
        _swept['at'] = time.monotonic()
    threading.Thread(target=sweep_leftovers, name='code-run-sweep', daemon=True).start()


def ensure_runtime(store, node, *, run=subprocess.run):
    """The installed, pinned sandbox runtime directory for this Still revision.

    Installed once per lockfile and runner digest with ``npm ci --ignore-scripts``,
    so the lockfile's integrity hashes decide what runs and no install script does.
    """
    root = Path(store.root) / 'sandbox-runtime'
    target = root / _runtime_digest()[:16]
    marker = target / 'node_modules' / RUNTIME_PACKAGE / 'package.json'
    if marker.is_file():
        _remove_superseded(root, target.name)
        return target
    npm = Path(node).parent / 'npm'
    if not npm.is_file():
        raise CodeRunError('코드 실행 환경을 설치할 npm을 찾지 못했어요.', 'code_run_unavailable')
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='install-', dir=root))
    try:
        for name in RUNTIME_FILES:
            shutil.copyfile(SOURCE / name, staging / name)
        env = {'PATH': f'{Path(node).parent}:/usr/bin:/bin', 'HOME': str(staging), 'npm_config_update_notifier': 'false'}
        done = run([str(npm), 'ci', '--ignore-scripts', '--omit=dev', '--no-audit', '--no-fund'],
                   cwd=staging, env=env, capture_output=True, text=True, timeout=INSTALL_SECONDS, stdin=subprocess.DEVNULL)
        installed = staging / 'node_modules' / RUNTIME_PACKAGE / 'package.json'
        if done.returncode != 0 or not installed.is_file() \
                or json.loads(installed.read_text()).get('version') != RUNTIME_VERSION:
            raise CodeRunError('코드 실행 환경을 설치하지 못했어요.', 'code_run_unavailable')
        try:
            staging.rename(target)
        except OSError:
            if not marker.is_file():
                raise
    except subprocess.SubprocessError:
        raise CodeRunError('코드 실행 환경을 설치하지 못했어요.', 'code_run_unavailable') from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _remove_superseded(root, target.name)
    return target


def _remove_superseded(root, current, *, now=None):
    """#2138: runtimes of another lockfile or runner that no Still revision on this store used for a day.

    Each use marks its runtime (``ensure_runtime``), so one another revision still runs on the same store stays.
    """
    now = time.time() if now is None else now
    try:
        os.utime(root / current)
        entries = list(root.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if entry.name != current and re.fullmatch(r'[0-9a-f]{16}', entry.name) and not entry.is_symlink() \
                    and entry.is_dir() and now - entry.stat().st_mtime >= LEFTOVER_SECONDS:
                _remove_tree(entry)
        except OSError:
            continue


def interpreter():
    """``(python, readable roots)``: this Still's own base interpreter and what it must read."""
    executable = os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable)
    roots = {os.path.realpath(sys.base_prefix)}
    if not any(executable.startswith(root + os.sep) for root in roots):
        roots.add(os.path.dirname(executable))
    return executable, sorted(roots)


def private_roots():
    """Absolute directories a run must never read: the owner's home and every user's."""
    roots = {os.path.realpath(os.path.expanduser('~'))}
    roots.update(path for path in ('/Users', '/home', '/root', '/var/root') if os.path.isdir(path))
    return sorted(roots)


def read_run_file(path, limit):
    """#1126 review: a file the sandboxed code left in its run directory, read by the unsandboxed host.

    The code controls that directory, so a symlink or hard link there could point the host at a file the
    sandbox may not read.  The file is opened without following a link, and only a regular file with a single
    link is read, at most ``limit + 1`` bytes.  Returns ``''`` when the file is absent and ``None`` when it is
    not a plain file or cannot be read; a longer text is returned so its own size rule refuses it.
    """
    path = Path(path)
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return ''
    except OSError:
        return None
    finally:
        os.close(directory)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        try:
            return source.read(limit + 1).decode('utf-8')
        except (OSError, UnicodeDecodeError):
            return None


def _host(value):
    host = str(value or '').strip().lower()
    if host.endswith(':443'):
        host = host[:-4]
    return host


def _destination(request):
    """A runner request's ``host[:port]``: the runner may omit a non-default port from ``host``."""
    destination = _host(request.get('host'))
    port = request.get('port')
    if destination == _hostname(destination) and isinstance(port, int) and not isinstance(port, bool) \
            and port != 443:
        destination = f'{destination}:{port}'
    return destination


def _ip_literal(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _host_problem(host, declared):
    """Why a run may not name ``host`` (``name[:port]``), or None; worded for the refusal (#1383)."""
    from .api_requests import public_host
    name = _hostname(host)
    if _ip_literal(host.strip('[]')) or _ip_literal(name.strip('[]')):
        return 'IP 주소'
    port = host[len(name) + 1:]
    # The sandbox runtime takes a port of 1-65535 with no leading zero.
    if not HOST.match(name) or (name != host and (port.startswith('0') or int(port) > 65535)):
        return '형식 오류'
    # #209: an intranet host the owner declared in Settings may have a private name.
    if not (public_host(name) or declared(host)):
        return '설정에 등록하지 않은 사내 이름'
    return None


def _arguments(args, declared=lambda host: False):
    code = args.get('code')
    if not isinstance(code, str) or not code.strip():
        raise CodeRunError(msg('code_run.code_missing'), 'code_run_argument_invalid')
    if len(code.encode()) > MAX_CODE_BYTES:
        raise CodeRunError(msg('code_run.code_too_long', size=len(code.encode()), limit=MAX_CODE_BYTES), 'code_run_argument_invalid')
    packages = args.get('packages') or []
    if isinstance(packages, str):
        packages = [part for part in re.split(r'[\s,]+', packages) if part]
    if not isinstance(packages, list) or len(packages) > MAX_PACKAGES \
            or not all(isinstance(item, str) and PIN.match(item) for item in packages):
        # #983: a worker retried an unpinned name unchanged; say which item is wrong, the form, and
        # what needs no package at all.
        bad = [item for item in packages if not (isinstance(item, str) and PIN.match(item))][:3] \
            if isinstance(packages, list) else []
        raise CodeRunError('패키지는 name==version 형식(예: name==1.2.3)으로 16개까지 주세요'
                           + (f" (버전이 없거나 형식이 다름: {', '.join(map(str, bad))[:120]})" if bad else '')
                           + '. 표준 라이브러리와 secrets에 넣은 묶음의 저장된 함수(import lib_<묶음>)는 패키지 없이 바로 import됩니다.',
                           'code_run_argument_invalid')
    hosts = args.get('hosts') or []
    if isinstance(hosts, str):
        hosts = [part for part in re.split(r'[\s,]+', hosts) if part]
    hosts = sorted({_host(item) for item in hosts if isinstance(item, str)})
    # #1383: a worker retried unchanged; say which host is wrong and why, and the accepted form.
    problems = [f'{host[:60]} ({why})' for host in hosts if (why := _host_problem(host, declared))][:3]
    if len(hosts) > MAX_HOSTS:
        problems.append(f'호스트가 {len(hosts)}개')
    if problems:
        raise CodeRunError(f"접속할 호스트를 받을 수 없어요: {', '.join(problems)}. https://나 경로 없이 도메인 이름[:포트]로"
                           ' (예: api.example.com, api.example.com:9443) 16개까지 주세요. 공개 도메인 이름이나'
                           ' 설정에 등록한 사내 주소만 됩니다. 이미 API 슬롯으로 연결된 주소는 api_request로 호출하세요.',
                           'code_run_argument_invalid')
    # #1470: the AI's declaration is not authority: every state-changing request needs the owner's
    # approval of exactly it (#1456), whatever the run declared.
    effect = args.get('effect') or 'read'
    if effect not in ('read', 'navigate', 'mutate', 'payment'):
        raise CodeRunError('effect는 read, mutate 또는 payment로 주세요.', 'code_run_argument_invalid')
    from .api_requests import NAME
    names = args.get('secrets') or []
    if isinstance(names, str):
        names = [part for part in re.split(r'[\s,]+', names) if part]
    names = sorted(set(names)) if isinstance(names, list) else None
    if names is None or len(names) > MAX_SECRET_SETS or not all(isinstance(item, str) and NAME.match(item) for item in names):
        raise CodeRunError('비밀값 묶음 이름을 쉼표로 4개까지 주세요.', 'code_run_argument_invalid')
    try:
        seconds = int(args.get('timeout_seconds') or 60)
    except (TypeError, ValueError):
        raise CodeRunError('timeout_seconds는 정수로 주세요.', 'code_run_argument_invalid') from None
    return code, packages, hosts, names, max(1, min(seconds, MAX_SECONDS))


def _reconcile_argument(args, names):
    """#1446: ``(receipt, path)`` of a run that reads an unknown claim's status, or None.

    ``reconcile_receipt`` names the unknown dispatch receipt; ``reconcile_path`` the path of the
    service's status GET the code sends.  Still sends that GET once more itself after the run and
    reconciles the receipt from what it reads (``ApiRequests.code_status_read``).
    """
    receipt, path = args.get('reconcile_receipt'), args.get('reconcile_path')
    if receipt in (None, ''):
        return None  # #2012: without a receipt there is nothing to settle; the code runs as an ordinary read.
    if (not isinstance(receipt, str) or not receipt.isascii() or not receipt.isdecimal() or len(receipt) > 18
            or not isinstance(path, str) or not path.startswith('/') or len(path) > 300 or '?' in path or not names):
        raise CodeRunError('reconcile_receipt는 영수증 번호, reconcile_path는 그 묶음의 상태 조회(GET) 경로(/로 시작, 쿼리 없이)로 '
                           '함께 주고, secrets에 그 묶음을 넣어 주세요.', 'code_run_argument_invalid')
    return int(receipt), path


def check_arguments_digest(code, hosts, names, timeout):
    """Identity of the normalized, replayable arguments of a check's proving run."""
    encoded = json.dumps([code, hosts, names, timeout], separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


#: #1833: the environment names through which a run of a line reaches its workspace.
WORKSPACE_MARKERS = ('STILL_WORKSPACE', 'STILL_SEALED_DIR')


def _library_argument(args, names):
    """#1486: the library module a run proposes for its one named secret set, or None."""
    from .procedures import MAX_SOURCE_BYTES
    library = args.get('library') if isinstance(args, dict) else None
    if library is None or library == '':
        return None
    if not isinstance(library, str) or not library.strip() or len(library.encode()) > MAX_SOURCE_BYTES:
        raise CodeRunError(f'library는 {MAX_SOURCE_BYTES // 1024}KB 이하의 Python 모듈 소스로 주세요.', 'code_run_argument_invalid')
    if len(names) != 1:
        raise CodeRunError('library는 비밀값 묶음 하나를 secrets에 지정한 실행에서만 줄 수 있어요.', 'code_run_argument_invalid')
    return library


def parse_approval_fields(text):
    """``[(label, field, meaning)]`` from "label=FIELD[=meaning]; ..." (bounded), else []."""
    out = []
    for item in str(text or '').replace('\n', ';').split(';'):
        parts = [part.strip() for part in item.split('=', 2)]
        if len(parts) >= 2 and parts[0] and parts[1]:
            out.append((parts[0][:30], parts[1][:60], (parts[2] if len(parts) > 2 else '')[:40]))
        if len(out) >= MAX_APPROVAL_FIELDS:
            break
    return out


def request_values(body, query):
    """The request's fields as ``{name: text}``: a JSON object body (one level, dotted for nested), else form or query."""
    from urllib.parse import parse_qsl
    values = {}

    def walk(prefix, value):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(f'{prefix}.{key}' if prefix else str(key), item)
        elif not isinstance(value, list):
            values[prefix] = '' if value is None else str(value)
    try:
        parsed = json.loads(body) if body else None
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        walk('', parsed)
    elif body:
        values.update(dict(parse_qsl(body, keep_blank_values=True)))
    values.update({key: value for key, value in parse_qsl(query or '', keep_blank_values=True) if key not in values})
    return values


_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


class UnverifiedApprovalMarker(ValueError):
    """The request contains a marker the runner did not insert."""


def _verify_approval_markers(body):
    """Require markers to have the literal spelling used by the runner's replacement."""
    from urllib.parse import unquote_plus

    from .api_requests import PLACEHOLDER

    if body.lstrip().startswith(('{', '[', '"')):
        for token in _JSON_STRING.finditer(body):
            value = json.loads(token[0])
            if PLACEHOLDER.search(value) and token[0] != json.dumps(value):
                raise UnverifiedApprovalMarker()
    elif '=' in body:
        for part in body.split('&'):
            key, _, value = part.partition('=')
            for raw in (key, value):
                decoded = unquote_plus(raw, errors='strict')
                if PLACEHOLDER.search(decoded) and raw != decoded:
                    raise UnverifiedApprovalMarker()


def exact_approval_preview(store, slot, path, query, body, scratch, *, masked_body=False):
    """Verify the fields and replace only complete values the host can bind to this connection."""
    from urllib.parse import unquote, unquote_plus

    from .api_credentials import ApiCredentials
    from .api_requests import PLACEHOLDER, _unique_keys, env_name, protected_number_checker
    from .browser_session import action_input_safe
    from .current_context import redact_known_secrets

    name = slot['name']
    values = ApiCredentials(store).read(name, slot)
    aliases = {}
    for field in slot['fields']:
        key = field['name']
        marker = '{{' + env_name(name, key) + '}}'
        aliases.setdefault(values[key], set()).add(marker)
        if field['use'] == 'header_or_body':
            aliases.setdefault(marker, set()).add(marker)
    private = (*values.values(), *scratch)
    substitutions = {}
    displayed_number = object()
    protected_number = protected_number_checker(private, redact=lambda text: redact_known_secrets(store, text))

    def safe(text):
        if (not action_input_safe(store, text) or PLACEHOLDER.search(text)
                or any(value and value in text for value in private)):
            raise ValueError('protected text')

    def safe_number(value, *, numeric_lexeme=False):
        if protected_number(value, numeric_lexeme=numeric_lexeme):
            raise ValueError('protected number')

    def field_value(value, key=None, *, masked=False):
        if key is not None:
            if (key in private or protected_number(key)
                    or any(len(secret) >= 8 and secret in key for secret in private)):
                raise ValueError('protected field name')
            safe_key = action_input_safe(store, key) and not PLACEHOLDER.search(key)
            if not safe_key:
                raise ValueError('protected field name')
        markers = aliases.get(value) if isinstance(value, str) else None
        if isinstance(value, str) and PLACEHOLDER.search(value) and not (masked and markers):
            raise UnverifiedApprovalMarker()
        if markers:
            if len(markers) != 1:
                raise ValueError('ambiguous credential reference')
            substitutions[value] = next(iter(markers))
            return substitutions[value]
        if key is not None and not action_input_safe(store, {key: value if isinstance(value, str) else None}):
            raise ValueError('unverified protected field')
        if isinstance(value, str):
            safe(value)
            safe_number(value)
        elif (value is None or isinstance(value, bool)) and json.dumps(value) in private:
            raise ValueError('protected literal')
        return value

    def walk(value):
        if isinstance(value, dict):
            for key, member in value.items():
                field_value(member, key, masked=masked_body)
                if isinstance(member, (dict, list)):
                    walk(member)
        elif isinstance(value, list):
            for member in value:
                walk(member)
        else:
            field_value(value, masked=masked_body)

    def form(text, *, masked):
        parts = []
        for part in text.split('&'):
            key, sep, value = part.partition('=')
            if not key:
                raise ValueError('empty form member')
            decoded = unquote_plus(value, errors='strict')
            shown = field_value(decoded, unquote_plus(key, errors='strict'), masked=masked and value == decoded)
            parts.append(key + sep + (shown if decoded in substitutions else value))
        return '&'.join(parts)

    def number(lexeme):
        # The approval displays the original numeric lexeme, including its precision.
        safe_number(lexeme, numeric_lexeme=True)
        return displayed_number

    safe(path)
    safe(unquote(path, errors='strict'))
    _verify_approval_markers(body)
    if query:
        query = form(query, masked=False)
    if body.lstrip().startswith(('{', '[', '"')):
        decoded = json.loads(body, object_pairs_hook=_unique_keys, parse_int=number,
                             parse_float=number, parse_constant=number)
        walk(decoded)

        def show(match):
            marker = substitutions.get(json.loads(match[0]))
            return json.dumps(marker) if marker else match[0]

        body = _JSON_STRING.sub(show, body)
    elif '=' in body:
        body = form(body, masked=masked_body)
    else:
        safe(body)
        safe_number(body)
    return query, body, bool(substitutions)


def approval_field_lines(fields, body, query, redact=str):
    """The labelled values and Still's check of them against the exact request (clear signing).

    A label names a request field ("label=FIELD") or states a value ("label=value"); either is shown
    only when the request carries it.  Owner feedback 2026-10-14 (too many alerts): a stated fact the
    request does not carry (the old price of an amendment) and the fields left unnamed are said
    plainly, without a warning; the one warning is a description none of whose values the request
    carries.  ``redact`` hides stored secret values; a field carrying one is never shown."""
    values = {key: redact(value) for key, value in request_values(body, query).items()}
    lines, context, named = [], [], set()
    for label, field, meaning in fields:
        if field in values:
            named.add(field)
            if values[field] and '[redacted]' not in values[field]:
                lines.append(f"{label} {values[field]}" + (f" ({meaning})" if meaning else ''))
            continue
        tokens = {token.replace(',', '') for token in re.findall(r'\d[\d,]*', field)}
        hits = [key for key, value in values.items()
                if value and (value == field.strip() or value.replace(',', '') in tokens)]
        if hits:
            named.update(hits)
            lines.append(f"{label} {field}" + (f" ({meaning})" if meaning else ''))
        else:
            context.append(label)
    # A masked value, a redacted one or an empty one explains itself.
    unlabeled = [key for key, value in values.items() if key not in named and value
                 and not value.startswith('{{') and '[redacted]' not in value]
    check = APPROVAL_FIELDS_OK if lines else APPROVAL_FIELDS_MISMATCH
    if context and lines:
        check += '\n' + APPROVAL_FIELDS_CONTEXT.format(fields=', '.join(context))
    if unlabeled:
        check += '\n' + APPROVAL_FIELDS_UNLABELED.format(count=len(unlabeled))
    return lines, check


def _scalar(value):
    return _plain(str(value)) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None


def _plain(text):
    """#1489: letters and digits only, case-folded, so a value a function reformats (dashes, case,
    spacing) still matches the request it reached."""
    return re.sub(r'[\W_]+', '', text.casefold())


def flow_problem(name, examples, texts):
    """Why one function's two example calls show a fixed value, or None (#1486, owner concern in #1482).

    ``texts`` are the requests each call made, as text.  Refused: two calls that made the same
    requests; an argument that differs between the examples but appears in neither call's own
    requests; and a value from the first example that the second call still sends while its own
    value is missing (a value written into the function).  A function that makes no request is
    not checked.  Values and requests are compared as letters and digits only (``_plain``).
    """
    first, second = examples
    if first == second:
        return f'EXAMPLES[{name!r}] must give two different argument sets'
    if not texts[0] and not texts[1]:
        return None
    if not texts[0] or not texts[1]:
        return f'{name}: only one of its two examples made a request; give two examples that both run'
    if texts[0] == texts[1]:
        return (f'{name}: both examples made the same requests, so its arguments do not reach them (a fixed value?). '
                'If a call stopped early on a refused or failed request (a new token, for example), make it reach the '
                'request that uses the arguments: reuse a valid token kept in the set\'s state file')
    texts = [_plain(text) for text in texts]
    for key in sorted(set(first) | set(second)):
        a, b = _scalar(first.get(key)), _scalar(second.get(key))
        if not a or not b or a == b:
            continue
        if a not in texts[0] or b not in texts[1]:
            return (f'{name}: argument {key!r} did not reach the request it made; pass it through, '
                    'or give example values in the form the API takes')
        # Live 2026-10-14: a first example's start date equal to the second's end date is not a fixed value.
        others = {_scalar(value) for value in second.values()} - {None}
        if len(a) >= 4 and a not in b and a in texts[1] and not any(a in other for other in others):
            return f'{name}: the request for the second example still carries {key!r} from the first (a fixed value?)'
    return None


def _hostname(host):
    """A slot host without its port, as sandbox-runtime's ``injectHosts`` matches it."""
    return host.rsplit(':', 1)[0] if re.search(r':\d{1,5}$', host) else host


class CodeRunner:
    """One Work's sandboxed code runs; every request decision is made here."""

    library_hints = True
    persist_states = True
    withhold_truncated_output = False
    count_allowed_requests = False
    require_success_for_observed_effects = False
    #: A line's scheduled Work and its opening Work read and write that line's workspace (``line_workspace``).
    line_workspace = True

    def __init__(self, store, work_id, *, popen=subprocess.Popen, node=None, interrupted=None,
                 install=ensure_runtime, clock=time.monotonic, approvals=None, provide_node=node_runtime.ensure,
                 download_budget=None, reconcile=None):
        self.store, self.work_id = store, work_id
        self.popen, self.interrupted, self.install, self.clock = popen, interrupted, install, clock
        self._node = node
        #: #593: obtains the pinned Node.js into Still's tool directory when the host has none.
        self.provide_node = provide_node
        #: #1456: the Work's per-action approval surface (``consume``/``request``), as ``api_request`` uses.
        #: Without one, every state-changing request is refused as before.
        self.approvals = approvals
        self.download_budget = download_budget
        #: #1446: the reconcile judgment ``api_request`` uses (``ConversationJudgments.effect_reconciled``).
        self.reconcile = reconcile
        #: #1446: claim -> the request the sandbox showed for it, until the run's state values are known.
        self._claim_requests = {}
        #: #1446: ``(receipt, path)`` a run reads status for, and the last such GET it sent.
        self._reconcile, self._status_read = None, None
        #: #1831: the line a run of an entrusted line belongs to (when a named set has ledger reads), and the
        #: run's GETs matching a set's owner-reviewed ledger read, ``{(set, read index): (under, read, request)}``.
        self._ledger_line, self._candidate_line, self._ledger_requests, self._ledger_candidates = None, None, {}, {}
        self._ledger_recorded, self._run_states = 0, {}
        #: #2034: the sign-in the last decided request makes (its cache key), the sign-ins this run already made,
        #: and the tokens it was given, which stay out of its output.
        self._sign_in, self._signed_in, self._token_values = None, set(), set()
        self._named = frozenset()
        #: Per run: host -> [(set name, slot), ...] of every named secret set on it (#619: all of them, so a
        #: money set is never hidden behind another set on the same host), approval requests, dispatch claims.
        self._owners, self._asked, self._claims = {}, [], []
        #: #1250: state-changing requests to a set's host that Still refused unsent and asked no one about.
        self._refused = []
        self._refused_overflow = False
        self._claim_digests = {}
        #: #1489: the sets this Work's runs were already told how to keep their steps for.
        self._hinted = set()
        #: #209: the declared intranet hosts the current run reaches (each request rechecks the list).
        self._intranet_hosts = frozenset()
        self._fields, self._note = [], ''
        #: #167: ``[(text, host)]`` of the requests the last run let out (path, query, body, header values),
        #: held in memory for the information-use comparison only; never returned or recorded.
        self.sent = []

    def _intranet_host(self, host):
        """#209: whether ``host`` (a run's host, no port) is an intranet host the owner declared."""
        from . import intranet
        return intranet.host_declared(self.store, _hostname(host))

    def _tool_dir(self):
        from .quick_tunnel import tool_dir
        return tool_dir(self.store)

    def node(self):
        """The host's Node.js 18+, else the pinned one Still already downloaded (#593), else None."""
        if self._node is None:
            self._node = find_node() or node_runtime.installed(self._tool_dir()) or ''
        return self._node or None

    def available(self):
        """#593: a host without Node.js still runs code where Still can download the pinned release."""
        return self.node() is not None or node_runtime.pin() is not None

    def _provided_node(self):
        """The Node.js for this run, downloading the pinned release on first need (#593)."""
        node = self.node()
        if node is not None:
            return node
        if node_runtime.pin() is None:
            raise CodeRunError(UNAVAILABLE_TEXT, 'code_run_unavailable')
        try:
            self._node = self.provide_node(self._tool_dir())
        except (OSError, RuntimeError, tarfile.TarError):
            raise CodeRunError(NODE_DOWNLOAD_FAILED_TEXT, 'code_run_unavailable') from None
        return self._node

    def secret_sets(self, names, hosts):
        """``(masked, plain env, {host: reviewed reads})`` for the named code-run secret sets (#1380).

        A ``header_or_body`` value is masked: the sandbox sees a sentinel that
        sandbox-runtime replaces only in headers and bodies sent to the set's
        hosts.  An ``in_code`` value is the real value inside the run, so such a
        run may reach the set's hosts and nothing else.
        """
        from .api_credentials import ApiCredentials
        from .api_requests import CODE_KIND, env_name, slots
        current = slots(self.store)
        masked, plain, set_hosts = [], {}, {}
        # #1456: each run starts with no set hosts, approval requests or dispatch claims of an earlier run.
        self._owners, self._asked, self._claims, self._refused, self._claim_digests = {}, [], [], [], {}
        self._claim_requests, self._status_read = {}, None
        self._sign_in, self._signed_in, self._token_values = None, set(), set()
        self._ledger_line, self._candidate_line, self._ledger_requests, self._ledger_candidates = None, None, {}, {}
        self._ledger_recorded, self._run_states = 0, {}
        self._refused_overflow = False
        #: #1833: set -> authority binding of every set this run names (its sealed workspace folder is bound to the
        #: whole combination, like a set's saved state to its exact metadata).
        self._set_bindings = {}
        for name in names:
            slot = current.get(name)
            if slot is None or slot.get('kind') != CODE_KIND:
                # #1383: a worker guessed set names; list the ones that exist (names only).
                existing = sorted(key for key, value in current.items() if value.get('kind') == CODE_KIND)
                listed = ', '.join(existing[:20]) + (f' 외 {len(existing) - 20}개' if len(existing) > 20 else '')
                known = f'지금 있는 코드 실행용 묶음: {listed}.' if existing else '지금 설정된 코드 실행용 묶음은 하나도 없어요.'
                raise CodeRunError(f"코드 실행용 비밀값 묶음 '{name}'이 없어요. {known} 필요한 묶음이 없으면 먼저 연결을 준비해 주세요.",
                                   'needs_setup', requires=f'api-slot:{name}')
            try:
                values, _finish = ApiCredentials(self.store).resolve(name, slot)
            except ValueError:
                raise CodeRunError(f"비밀값 묶음 '{name}'을 지금 쓸 수 없어요. 연결을 다시 확인해 주세요.", 'needs_setup',
                                   requires=f'api-slot:{name}') from None
            from .api_credentials import fingerprint
            self._set_bindings[name] = fingerprint(name, slot)[:16]
            for item in slot['fields']:
                env = env_name(name, item['name'])
                if item['use'] == 'in_code':
                    plain[env] = values[item['name']]
                else:
                    masked.append({'name': env, 'value': values[item['name']],
                                   'injectHosts': sorted({_hostname(host) for host in slot['hosts']})})
            for host in slot['hosts']:
                set_hosts.setdefault(_host(host), set()).update(slot['reads'])
                self._owners.setdefault(_host(host), []).append((name, slot))
        # A port named on a set's bare host is still that set's host.
        if plain and any(host not in set_hosts and _hostname(host) not in set_hosts for host in hosts):
            raise CodeRunError('코드 안에서 직접 쓰는 비밀값이 있는 실행은 그 묶음의 호스트에만 접속할 수 있어요.',
                               'code_run_argument_invalid')
        return masked, plain, set_hosts

    def run(self, args, *, seconds=None):
        # #233: first, so a run refused below never reports an earlier run's requests as its own.
        self.sent = []
        self.allowed_hosts = set()
        self.allowed_requests = {}
        self.started = False
        self.changed_state = False
        #: #1195 review: the values this run put in its state files, for redacting what it sent; None when
        #: they are not known (the run did not finish reading them, or a changed state was unreadable).
        self.scratch_secrets = None
        self._unknown_loss_request = None
        self._hidden_approval_path = None
        cap_replay = getattr(self.approvals, 'unknown_loss_replay', None)
        self._unknown_loss_replay = callable(cap_replay) and cap_replay()
        rerun = False
        # Live 2026-10-14: a resumed Work rewrote the code that asked for approval, so the request no
        # longer matched the approval.  ``rerun: approved`` runs exactly the run that asked.
        if isinstance(args, dict) and str(args.get('rerun') or '').strip().lower() == 'approved':
            rerun = True
            kept = self._approval_runs().get(self.work_id)
            if not isinstance(kept, dict):
                raise CodeRunError('이 작업에는 승인을 요청한 코드 실행이 없어요. 코드를 직접 주세요.', 'code_run_argument_invalid')
            args = dict(kept)
        if isinstance(args, dict) and isinstance(args.get('download_artifact'), str) and not args['download_artifact'].strip():
            # #1324: an optional field sent blank, as tool callers commonly do, names no download.
            args = {key: value for key, value in args.items() if key != 'download_artifact'}
        self._run_sandbox = None
        #: #1833: the run's workspace and base interpreter, so its library-check sessions keep the same limits.
        self._run_workspace = self._run_python = None
        code, packages, hosts, names, timeout = _arguments(args if isinstance(args, dict) else {}, self._intranet_host)
        download = self._download(args['download_artifact']) if 'download_artifact' in args else None
        self._reconcile = _reconcile_argument(args, names)
        proposed = _library_argument(args, names)
        # #1470: the AI's plain words for a state change this run may ask the owner to approve.
        self._note = approval_note_text(args.get('approval_note') if isinstance(args, dict) else None)
        # Owner choice 2026-10-14 (clear signing): "label=FIELD[=meaning]; ..." the owner reads instead of the raw request.
        fields = args.get('approval_fields') if isinstance(args, dict) else None
        self._fields = parse_approval_fields(fields)
        declared_timeout = timeout
        if seconds is not None:
            timeout = max(1, min(timeout, int(seconds)))
        masked, plain, set_hosts = self.secret_sets(names, hosts)
        #: #1833: the real values this run holds, before the state file paths join its environment.
        in_code = list(plain.values())
        # Codex P1 on #1848: any run naming a set holds secret material (its in-code values or its saved state token),
        # so its writes are sealed to exactly its combination of sets.
        sealed = dict(getattr(self, '_set_bindings', None) or {name: 'unbound' for name in names}) if names else {}
        self._named = frozenset(names)
        if names and (callable(getattr(self.approvals, 'ledger_capture_needed', None)) or
                      any(slot.get('ledger_reads') for owners in self._owners.values() for _name, slot in owners)):
            self._ledger_line = self._line_of_work()
            self._candidate_line = self._ledger_line or self._explicit_ledger_line()
        # #209: a run that reaches a declared intranet host reaches only declared hosts, so the sandbox can
        # refuse private-use addresses to every run that names none (``_session``).
        intranet = {host for host in [*hosts, *set_hosts] if self._intranet_host(host)}
        if intranet and set(hosts) | set(set_hosts) != intranet:
            raise CodeRunError(msg('intranet.code_run_mixed'), 'code_run_argument_invalid')
        self._intranet_hosts = frozenset(_hostname(host) for host in intranet)
        libraries = self._libraries(names, proposed)
        # A line run or the Work that opened it can keep files in that line's workspace.
        workspace = self._line_workspace()
        # #593: provided only once the run's arguments and secret sets were accepted.
        node = self._provided_node()
        runtime = self.install(self.store, node)
        python, roots = interpreter()
        requests = []
        workspace_summary = None
        with ExitStack() as resources:
            directory = resources.enter_context(tempfile.TemporaryDirectory(prefix='agentos-run-'))
            workdir = os.path.realpath(directory)
            Path(workdir, 'main.py').write_text(code, encoding='utf-8')
            # #1486: each named set's library, importable as ``lib_<set>``.
            for item in libraries.values():
                Path(workdir, item['module'] + '.py').write_text(
                    item['source'] + LIBRARY_FOOTER.replace('@REPORT@', repr(item['report'])), encoding='utf-8')
            prefix = [python, '-I', '-S']
            if workspace is not None:
                workspace.start()
                # Task 2 on #1848: however the run ends, it leaves the line's runs in flight.
                resources.callback(workspace.release)
                self._run_sandbox = workspace.sandbox(sealed=sealed, resources=resources)
                self._run_workspace, self._run_python = workspace, python
            if packages and workspace is not None:
                # #1833: pinned packages are installed once per workspace (same install rules) and kept read-only.
                env_dir, setup = self._workspace_env(workspace, packages, node, runtime, python, roots, requests)
                if setup is not None:
                    return self._result(code, packages, hosts, setup, requests, names, failed='install')
                self._run_sandbox = workspace.sandbox(env_dir, sealed=sealed, resources=resources)
                prefix = [str(Path(env_dir, 'bin', 'python')), '-I']
            elif packages:
                script = (f'{shlex.quote(python)} -I -m venv .venv && .venv/bin/python -m pip install --no-input '
                          '--disable-pip-version-check --no-cache-dir --only-binary=:all: '
                          + ' '.join(shlex.quote(item) for item in packages))
                # The install phase never carries a secret and reaches only the package index.
                setup = self._session(node, runtime, workdir, ['/bin/sh', '-c', script],
                                      {host: set() for host in PACKAGE_INDEX}, roots, INSTALL_SECONDS, requests, 'install')
                if setup['timed_out'] or setup['exit_status'] != 0:
                    return self._result(code, packages, hosts, setup, requests, names, failed='install')
                prefix = ['.venv/bin/python', '-I']
            command = prefix + (['-c', LAUNCHER] if libraries else ['main.py'])
            if workspace is not None:
                command = [python, '-I', '-S', '-c', LIMIT_LAUNCHER, str(workspace.file_limit()), *command]
            # A set's bare host covers every port; a ported entry beside it would hide its reviewed reads.
            policy = {**{host: set() for host in hosts if _hostname(host) not in set_hosts}, **set_hosts}
            self._state_before = {}
            states = self._load_states(names, workdir, plain)
            self._run_states = states
            download_options = {}
            if download is not None:
                self.download_budget.check()
                input_dir = resources.enter_context(tempfile.TemporaryDirectory(prefix='code-input-', dir=self.store.private))
                path = Path(input_dir, 'download').resolve()
                path.write_bytes(download)
                path.chmod(0o400)
                download_options['download_file'] = str(path)
            try:
                try:
                    outcome = self._session(node, runtime, workdir, command, policy, roots, timeout, requests, 'run',
                                            masked=masked, plain=plain, sandbox=self._run_sandbox,
                                            watch=workspace.watch if workspace is not None else None, **download_options)
                except Exception as exc:
                    self.scratch_secrets = self._scratch_values(states)
                    self._offer_unknown_loss()
                    if self._asked:
                        self._keep_approval_run(args)
                    self._record_claim_requests()
                    # #1250 review: a run cut off after Still refused a change still reports that refusal.  Its
                    # state values may not be known, so the records are withheld unless they are.
                    if self._refused or self._refused_overflow:
                        exc.refused_effects = self._redacted_refusals(unknown=self.scratch_secrets is None)
                        self._refused, self._refused_overflow = [], False
                    raise
                saved, scratch_secrets = self._save_states(states)
                self.scratch_secrets = None if self._state_unknown else scratch_secrets
                kept = self._keep_libraries(libraries, workdir, outcome, (node, runtime, prefix, policy, roots, masked, plain))
            finally:
                # Codex P1 on #1848: the workspace is cleaned however the run, its state saving or its library
                # checks ended; unknown state values remove everything the run changed.
                if workspace is not None:
                    workspace_summary = self._workspace_finish(workspace, names, in_code, self.scratch_secrets)
        self._offer_unknown_loss()
        result = self._result(code, packages, hosts, outcome, requests, names, scratch_secrets=scratch_secrets)
        if workspace_summary is not None:
            result['workspace'] = workspace_summary
            if workspace_summary.get('tell_owner'):
                # Task 2 on #1848: what was there before is never removed for size, so the owner is told once.
                from .line_workspace import MAX_BYTES, MAX_ENTRIES, _mb
                result['workspace_notice'] = msg('code_run.workspace_over_cap', used=_mb(workspace_summary['bytes']),
                                                 cap=_mb(MAX_BYTES), files=workspace_summary['entries'],
                                                 max_files=MAX_ENTRIES)
        if getattr(self, '_state_unknown', False):
            result.update(stdout='', stderr=msg('code_run.state_withheld'), output_withheld=True)
        if download is not None:
            result['download_artifact'] = args['download_artifact']
        if saved:
            result['state_saved'] = saved
        if kept:
            result['library'] = kept
        if self._asked:
            # The run that asked the owner: kept for this Work so its continuation can run it unchanged.
            self._keep_approval_run(args)
        # #1489 (rehearsal): a worker that got a set working rarely kept its steps unprompted, so the
        # next request read the documentation again.  A run that worked on a set with no saved
        # functions says, once it worked, how to keep them.
        unsaved = [name for name in names if name not in libraries and name not in self._hinted] \
            if callable(getattr(self.store, 'db', None)) else []
        if self.library_hints and unsaved and not outcome.get('timed_out') and outcome.get('exit_status') == 0:
            from .procedures import module_name
            self._hinted.add(unsaved[0])
            result['library_hint'] = LIBRARY_HINT.format(set=unsaved[0], module=module_name(unsaved[0]))
        # #1833 (Codex P2 on #1848): a condition check runs without a workspace, so code that uses one proves no check.
        # Review r5 on #1848: decided by what the run did, not only by its text: a workspace that changed while it
        # went (or whose finish could not measure it) proves no check, however the code spelled the name.
        uses_workspace = workspace is not None and (
            not isinstance(workspace_summary, dict) or workspace_summary.get('touched', True) or any(
                marker in text for text in (code, *(item['source'] for item in libraries.values()))
                for marker in WORKSPACE_MARKERS))
        if (not rerun and not packages and download is None and not outcome['timed_out']
                and outcome['exit_status'] == 0 and not self._claims and not self._asked and not uses_workspace
                and not self.changed_state and all(item.get('row') for item in libraries.values())):
            result['check_proof'] = {
                'arguments': check_arguments_digest(code, hosts, names, declared_timeout),
                'libraries': {name: {'id': item['row']['id'], 'digest': item['row']['digest']}
                              for name, item in libraries.items()},
                'printed': bool(outcome.get('stdout')),
            }
        self._settle(outcome, result)
        self._reconcile_status(result)
        self._ledger_observe(result)
        self._capture_ledger_candidates(result)
        return result

    def _download(self, artifact):
        from .work_download import WorkDownloadError, code_artifact_bytes, read_artifact

        if self.download_budget is None:
            raise CodeRunError('This run has no active Work download scope.', 'read_checkpoint_unavailable')
        self.download_budget.check()
        try:
            data = read_artifact(self.store, self.work_id, artifact, budget=self.download_budget)
            return code_artifact_bytes(self.store, data)
        except WorkDownloadError as exc:
            raise CodeRunError(str(exc), exc.code) from None

    # -- #1833: an entrusted line's workspace ------------------------------------------------------------------

    def _line_workspace(self):
        """The workspace of the line this Work runs for or opened, if any."""
        if not self.line_workspace or not self.persist_states or not callable(getattr(self.store, 'db', None)):
            return None
        from .entrusted_lines import STATE_ACTIVE, line_state, opened_line_of_work
        line = self._line_of_work()
        opening = line is None
        if opening:
            try:
                with self.store.db() as db:
                    line = opened_line_of_work(db, self.work_id)
            except sqlite3.Error:
                raise CodeRunError(msg('code_run.workspace_unavailable'), 'code_run_workspace_unavailable') from None
            if line is None:
                return None
        from .line_workspace import Workspace, line_lock
        from .owner_forget import workspace_erase_pending
        # Review r5 on #1848: the line is checked and its workspace made under the line's lock, which a settle holds
        # while it erases a deleted line, so a run never brings back the files of a line deleted meanwhile.
        # Review r6 on #1848: across processes too, the check and the folders' making hold the database's write
        # lock (``BEGIN IMMEDIATE``), which a line's delete needs to commit, so a delete committed before the check
        # is seen (its erase pending) and one committed after it finds the folders made and erases them.
        with line_lock(self.store, line):
            with ExitStack() as held:
                try:
                    db = held.enter_context(self.store.db())
                    db.execute('BEGIN IMMEDIATE')
                    state = line_state(db, line)
                    if opening and (state != STATE_ACTIVE or opened_line_of_work(db, self.work_id) != line):
                        return None
                    pending = workspace_erase_pending(db, line)
                except sqlite3.Error:
                    # Review r7 on #1848: a busy or failing database never makes a line's run go on without its
                    # workspace (its kept files silently missing); the run is refused and may be tried again.
                    raise CodeRunError(msg('code_run.workspace_unavailable'), 'code_run_workspace_unavailable') from None
                except Exception:
                    return None
                if state is None or pending:
                    return None
                return Workspace(self.store, line, clock=self.clock)

    def _workspace_env(self, workspace, packages, node, runtime, python, roots, requests):
        """``(environment, None)`` with these pins installed in the workspace, or ``(None, failed install outcome)``.

        The install is the existing one (wheels only, the package index only, no secret, ``INSTALL_SECONDS``),
        into a directory only the install phase may write; the run reads it and cannot change it.
        """
        ready = workspace.env(packages)
        if ready is not None:
            return ready, None
        with workspace.env_lock(packages):
            ready = workspace.env(packages)
            if ready is not None:
                return ready, None
            # Codex P2 on #1848: installed at its final path, so console-script shebangs stay valid.
            target = workspace.fresh_env(packages)
            from .line_workspace import PIN, hold_identities, identity as lw_identity
            script = (f'{shlex.quote(python)} -I -m venv {shlex.quote(str(target))} && {shlex.quote(str(target))}/bin/python '
                      '-m pip install --no-input --disable-pip-version-check --no-cache-dir --only-binary=:all: '
                      + ' '.join(shlex.quote(item) for item in packages))
            try:
                with tempfile.TemporaryDirectory(prefix='agentos-install-') as directory, ExitStack() as held:
                    pinned = [[str(target), *lw_identity(target)]]
                    hold_identities(pinned, held)
                    setup = self._session(node, runtime, os.path.realpath(directory), ['/bin/sh', '-c', script],
                                          {host: set() for host in PACKAGE_INDEX}, roots, INSTALL_SECONDS, requests, 'install',
                                          sandbox={'read': [str(target)], 'write': [str(target)], 'deny': [workspace.root],
                                                   'pinned': pinned,
                                                   'pins': [str(Path(target, PIN))]},
                                          watch=workspace.install_watch(target))
            except BaseException:
                shutil.rmtree(target, ignore_errors=True)
                raise
            if setup['timed_out'] or setup['exit_status'] != 0:
                shutil.rmtree(target, ignore_errors=True)
                return None, setup
            return workspace.adopt(packages, target), None

    def _workspace_finish(self, workspace, names, in_code, scratch):
        """After a run: what it left that holds a secret value goes (C17 case 1); the size, numbers only.

        Only a run that named a secret set held real values.  When its state values are unknown, every entry it
        changed goes, as its output is withheld then.
        """
        values = []
        if names:
            from .current_context import stored_secret_values
            values = [*in_code, *(scratch or ())]
            try:
                values += stored_secret_values(self.store)
            except Exception:  # noqa: BLE001 - unreadable stored values: the run's own values are still checked
                pass
        try:
            return workspace.finish(values, everything=bool(names) and scratch is None)
        except Exception:  # noqa: BLE001 - a cleanup that failed for a run holding secrets falls back to removing all it changed
            if names:
                try:
                    return workspace.finish((), everything=True)
                except Exception:  # noqa: BLE001
                    pass
            return {'line': workspace.line_id, 'unmeasured': True}

    def _approval_runs(self):
        try:
            rows = self.store.config(APPROVAL_RUNS_KEY, {})
        except Exception:
            return {}
        return rows if isinstance(rows, dict) else {}

    def _keep_approval_run(self, args):
        if not callable(getattr(self.store, 'put', None)):
            return
        keep = {key: args[key] for key in ('code', 'hosts', 'packages', 'secrets', 'effect', 'timeout_seconds', 'approval_note',
                                          'approval_fields', 'library', 'download_artifact') if isinstance(args, dict) and key in args}
        rows = self._approval_runs()
        rows[self.work_id] = keep
        # Bounded: the newest runs only.
        self.store.put(APPROVAL_RUNS_KEY, dict(list(rows.items())[-20:]))

    def _libraries(self, names, proposed):
        """#1486: ``{set: item}`` of the library each named set's run imports.

        A proposed module (the ``library`` argument) replaces the saved one for this run; otherwise the
        Work's own earlier proposal, else the set's current version.  A set without one has no entry.
        """
        if not names or not callable(getattr(self.store, 'db', None)):
            return {}
        from .procedures import ProcedureLibrary, digest, module_name
        library = ProcedureLibrary(self.store)
        out = {}
        for name in names:
            row = library.for_run(name, self.work_id)
            if proposed is not None:
                same = row is not None and row['digest'] == digest(proposed)
                item = {'source': proposed, 'row': row if same else None, 'proposed': not same}
            elif row is not None:
                item = {'source': row['source'], 'row': row, 'proposed': False}
            else:
                continue
            module = module_name(name)
            out[name] = {**item, 'module': module, 'report': f'.agentos-library-{module}.json'}
        return out

    @staticmethod
    def _library_report(workdir, name):
        """The run's own library report (untrusted): ``{'functions', 'examples', 'calls'}`` or None."""
        path = Path(workdir, name)
        try:
            if not path.is_file() or path.stat().st_size > LIBRARY_REPORT_BYTES:
                return None
            report = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if not isinstance(report, dict):
            return None
        calls = report.get('calls') if isinstance(report.get('calls'), dict) else {}
        return {'functions': [row for row in report.get('functions') or [] if isinstance(row, dict)][:64]
                if isinstance(report.get('functions'), list) else [],
                'examples': report.get('examples') if isinstance(report.get('examples'), dict) else {},
                'calls': {key: value for key, value in calls.items()
                          if isinstance(value, list) and len(value) == 2
                          and all(isinstance(count, int) and not isinstance(count, bool) for count in value)}}

    def _keep_libraries(self, libraries, workdir, outcome, session):
        """#1486: count a used library's calls; keep a proposed one as this Work's candidate when it passes the gate.

        The candidate becomes the set's saved version only when the Work reaches its outcome
        (``ProcedureLibrary.settle``).
        """
        if not libraries:
            return {}
        from .procedures import IDENTIFIER, MAX_FUNCTIONS, ProcedureLibrary, clean_functions, digest, dropped, left_out
        store = ProcedureLibrary(self.store)
        kept = {}
        for name, item in libraries.items():
            report = self._library_report(workdir, item['report'])
            calls = report['calls'] if report else {}
            if not item['proposed']:
                # #1601 review: a scratch runner (a replay) leaves the saved library's call counts as they were.
                if self.persist_states:
                    store.record_calls(item['row']['id'], calls)
                kept[name] = {'module': item['module'], 'state': 'used', 'version': item['row']['version']}
                # #770 (live 2026-11-10): a saved function failed and the worker told the owner it needed
                # fixing.  It is the AI's own earlier code, so the run says so where the failure is seen.
                failed = [function for function, counts in calls.items() if counts[1] and IDENTIFIER.match(function)]
                if failed:
                    kept[name]['failed'] = failed[:MAX_FUNCTIONS]
                    kept[name]['note'] = SAVED_FUNCTION_FAILED.format(functions=', '.join(failed[:MAX_FUNCTIONS]))
                continue
            problem = self._library_problem(item, report, outcome, workdir, session)
            if problem:
                kept[name] = {'module': item['module'], 'state': 'not_saved', 'reason': problem}
                continue
            # #2330: a saved function is removed only when the module names it, never because it was left out.
            current = store.current(name)
            missing = left_out(current, {'source': item['source'], 'functions': clean_functions(report['functions'])})
            if missing:
                kept[name] = {'module': item['module'], 'state': 'not_saved', 'left_out': missing,
                              'reason': (f"this module leaves out saved functions: {', '.join(missing)}. The saved library "
                                         f"v{current['version']} is unchanged. Pass the whole module with them and your change; "
                                         'to drop one on purpose, put its name in REMOVED = ["name"] in the module')}
                continue
            row_id = store.propose(self.work_id, name, item['source'], report['functions'])
            item['row'] = {'id': row_id, 'digest': digest(item['source'])}
            if self.persist_states:
                store.record_calls(row_id, calls)
            functions = clean_functions(report['functions'])
            kept[name] = {'module': item['module'], 'state': 'saved_if_fulfilled',
                          'functions': [row['name'] for row in functions],
                          'note': ('Kept for this request. It becomes the saved library of this set when the request '
                                   'is judged fulfilled; until then later runs of this request import it too.')}
            # #7: what the module names as removed goes on save.
            removed = dropped(current, {'functions': functions})
            if removed:
                kept[name]['dropped'] = removed
                kept[name]['note'] += (f" It replaces saved library v{current['version']} and removes, as the module says: "
                                       f"{', '.join(removed)}. The earlier version stays kept.")
        return kept

    def _library_problem(self, item, report, outcome, workdir, session):
        """Why a proposed library is not kept, or None (#1486): the run, its report, secrets and the parameter flow."""
        from .current_context import stored_secret_values
        from .procedures import IDENTIFIER, MAX_FUNCTIONS
        if outcome.get('timed_out') or outcome.get('exit_status') != 0:
            return 'the run did not finish successfully, so the library was not checked'
        if not report:
            return f"the run did not import {item['module']}"
        functions = [row for row in report['functions'] if isinstance(row.get('name'), str) and IDENTIFIER.match(row['name'])]
        if not functions:
            return 'the library has no public functions'
        if len(functions) > MAX_FUNCTIONS:
            return f'keep at most {MAX_FUNCTIONS} public functions in one library'
        if not any(counts[0] > 0 for counts in report['calls'].values()):
            return 'no library function completed in this run; call the functions from the code'
        undocumented = [row['name'] for row in functions if not str(row.get('doc') or '').strip()]
        if undocumented:
            return 'give each public function a docstring: ' + ', '.join(undocumented[:8])
        # #1489 (rehearsal): the stored values themselves; a credential-shaped line such as an
        # Authorization header built from the environment is how a library should read a key.
        if any(value in item['source'] for value in stored_secret_values(self.store)):
            return 'the library contains a stored secret value; read values from the environment variables instead'
        examples = report['examples']
        checked = [row for row in functions if row.get('required') or row['name'] in examples]
        if len(checked) > MAX_CHECKED_FUNCTIONS:
            return f'at most {MAX_CHECKED_FUNCTIONS} functions with arguments can be checked in one library'
        deadline = self.clock() + CHECK_TOTAL_SECONDS
        for index, row in enumerate(checked):
            pair = examples.get(row['name'])
            if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, dict) for value in pair)):
                # #1489 (rehearsal): a worker invented an unused argument to satisfy this; say the other way out.
                return (f"give EXAMPLES[{row['name']!r}]: two dicts of arguments that differ, so Still can check that "
                        'the arguments reach the requests. A function whose requests never change needs no arguments '
                        '(read keys and tokens inside it); do not add an argument the request does not need')
            texts = []
            for number, arguments in enumerate(pair):
                left = deadline - self.clock()
                if left < 5:
                    return 'the parameter check ran out of time; save fewer functions at once'
                texts.append(self._check_call(item['module'], row['name'], arguments, workdir, session,
                                              f'{index}_{number}', left))
            problem = flow_problem(row['name'], pair, texts)
            if problem:
                return problem
        return None

    def _check_call(self, module, function, arguments, workdir, session, tag, seconds):
        """One example call in its own sandbox session; what it would send, as text (#1486)."""
        node, runtime, prefix, policy, roots, masked, plain = session
        script = f'agentos_check_{tag}.py'
        Path(workdir, script).write_text(
            'import json, sys\nsys.path.insert(0, ".")\n'
            f'import {module} as library\n'
            'try:\n'
            f'    getattr(library, {function!r})(**json.loads({json.dumps(arguments)!r}))\n'
            'except BaseException:\n'
            '    pass\n', encoding='utf-8')
        recorded = []
        argv, workspace = [*prefix, script], getattr(self, '_run_workspace', None)
        if workspace is not None:
            # Codex P2 on #1848: a check session writes under the same per-file limit and size watch as the run.
            argv = [self._run_python, '-I', '-S', '-c', LIMIT_LAUNCHER, str(workspace.file_limit()), *argv]
        try:
            self._session(node, runtime, workdir, argv, policy, roots,
                          max(1, min(CHECK_SESSION_SECONDS, int(seconds))), [], 'check',
                          masked=masked, plain=plain, recorded=recorded, sandbox=getattr(self, '_run_sandbox', None),
                          watch=workspace.watch if workspace is not None else None)
        except CodeRunError as exc:
            if exc.code == 'code_run_interrupted':
                raise
        # Held in memory for the comparison only (an in_code value may be in a header); never kept or shown.
        return '\n'.join(f"{row['method']} {row['host']}{row['path']}?{row['query']}\n{row['headers']}\n{row['body']}"
                         for row in recorded)

    def _settle(self, outcome, result):
        """#1456: settle state-changing claims from the sandbox run outcome.

        The sandbox shows Still each request, not its response. A cut-off run leaves the dispatch
        unknown. Checks also leave it unknown on a failed exit, which can be a transport failure.
        """
        from .api_requests import ApiError, ApiRequests
        self._record_claim_requests()
        exit_status = outcome.get('exit_status')
        observed = (not outcome.get('timed_out') and exit_status is not None
                    and (not self.require_success_for_observed_effects or exit_status == 0))
        if self._claims:
            result['effects'] = [{'method': method, 'host': host, 'path': path} for _claim, method, host, path in self._claims]
            # #1250 review: the keyed identity of each sent request, which a refused one is compared with.
            digests = [self._claim_digests[claim] for claim, *_rest in self._claims if self._claim_digests.get(claim)]
            if digests:
                result['effect_digests'] = digests
            if not observed:
                result['effect'] = 'unknown'
            else:
                for claim, *_rest in self._claims:
                    try:
                        ApiRequests(self.store, self.work_id)._settle_effect(claim, 'observed', None)
                    except ApiError:
                        result['effect'] = 'unknown'
        for ticket in self.__dict__.pop('_write_tickets',[]):
            self.approvals.self_set_write_finished(ticket, observed=observed)
        if self._asked:
            result['approval_requested'] = list(self._asked)
        if self._refused or self._refused_overflow:
            result['refused_effects'] = self._redacted_refusals()
        self._asked, self._claims, self._refused, self._claim_digests = [], [], [], {}
        self._refused_overflow = False

    def _record_claim_requests(self):
        """#1446: keep each claim's request on its receipt, redacted with this run's own state values.

        Done once the run's state values are known (``scratch_secrets``); when they are not, nothing is
        kept and such a claim can only stay held.  The request is ``METHOD host/path?query`` and the body
        as the sandbox showed it (a masked value as ``{{NAME}}``).
        """
        from .api_requests import ApiRequests
        from .current_context import redact_known_secrets
        pending, self._claim_requests = self._claim_requests, {}
        scratch = self.scratch_secrets
        if scratch is None or not pending:
            return
        extra = {'extra_values': scratch} if scratch else {}
        api = ApiRequests(self.store, self.work_id)
        for claim, message in pending.items():
            query, body = str(message.get('query') or ''), message.get('bodyText')
            text = (f"{str(message.get('method') or '').upper()} {_destination(message)}{message.get('path') or '/'}"
                    + (f'?{query}' if query else '') + (f'\n{body}' if body else ''))
            try:
                api.record_request(claim, redact_known_secrets(self.store, text, **extra))
            except Exception:  # noqa: BLE001 - an unrecorded request only keeps its claim held
                continue

    def _reconcile_status(self, result):
        """#1446: reconcile the named unknown claim from Still's own copy of this run's status GET.

        Only a claim of a set this run named, on the host the GET went to, can be settled, and only by
        the reconcile judgment over a fresh, complete answer (``ApiRequests._reconcile_dispatch``).
        """
        from .agent_runtime import external_effect_events
        from .api_requests import ApiError, ApiRequests, slots
        request, self._status_read = self._status_read, None
        if self._reconcile is None:
            return
        receipt, _path = self._reconcile
        settled = False
        try:
            claim = dict(external_effect_events(self.store, self.work_id)[1]).get(receipt)
            slot = slots(self.store).get(claim.get('identity')) if isinstance(claim, dict) else None
            scratch = self.scratch_secrets
            if request is not None and slot is not None and scratch is not None and claim.get('kind') == 'api-slot':
                # The receipt names the set's host the request went under: a bare set host covers its ports.
                under = claim.get('host')
                copy = self._own_copy(request, under)
                if copy is not None and claim['identity'] in self._named:
                    url, headers = copy
                    api = ApiRequests(self.store, self.work_id, ledger=getattr(self.download_budget, 'ledger', None),
                                      reconcile=self.reconcile)
                    # Every set this run named on that host: the sandbox filled each one's masked values there.
                    # #1923: a receipt names the exact destination; its sets are those of the set host it matched.
                    covering = [owner for _name, owner in (self._owners.get(under) or self._owners.get(
                        _hostname(str(under or '')), ()))]
                    settled = api.code_status_read(slot, receipt, url, headers, host=under,
                                                   extra_values=tuple(scratch), covering=covering)
        except (ApiError, ValueError):
            settled = False
        result['reconciled_receipt' if settled else 'unreconciled_receipt'] = receipt

    def _line_of_work(self):
        """#1831: the entrusted line this Work runs for, or None."""
        from .agent_runtime import WorkLedger
        from .preparations import line_of_works
        try:
            with self.store.db() as db:
                return line_of_works(db, WorkLedger.request_chain(db, self.work_id))
        except Exception:
            return None

    def _explicit_ledger_line(self):
        """The line explicitly read in this typed Work, for setup observations only."""
        resolve = getattr(self.approvals, 'ledger_read_line', None)
        if callable(resolve):
            try:
                return resolve()
            except Exception:
                return None

    def _note_ledger_read(self, message):
        """#1831: keep a line run's GET that matches a named set's owner-reviewed ledger read (the last one per read)."""
        from .line_ledger import matching_reads
        destination = _destination(message)
        path = str(message.get('path') or '/')
        for under in dict.fromkeys((destination, _hostname(destination))):
            for name, slot in self._owners.get(under, ()):
                # #1922: a reviewed read names the exact destination (port included) the GET went to.
                for read in matching_reads(slot, destination, path):
                    self._ledger_requests[(name, slot['ledger_reads'].index(read))] = (under, read, message)

    def _note_balance_candidate(self, message):
        """Keep the last GET per endpoint under an unambiguous connection."""
        needed = getattr(self.approvals, 'ledger_capture_needed', None)
        if not callable(needed):
            return
        destination = _host(message.get('host'))
        candidates = [(under, name, slot) for under in dict.fromkeys((destination, _hostname(destination)))
                      for name, slot in self._owners.get(under, ())]
        if len(candidates) != 1:
            return
        under, name, slot = candidates[0]
        key = (name, str(message.get('path') or '/'))
        if slot.get('ledger_reads') or len(self._ledger_candidates) >= 4 and key not in self._ledger_candidates:
            return
        self._ledger_candidates[key] = (under, slot, message)

    def _capture_ledger_candidates(self, result):
        """Capture only Still's own response to a sent GET through the same connection."""
        from .api_requests import ApiRequests
        needed = getattr(self.approvals, 'ledger_capture_needed', None)
        observed = getattr(self.approvals, 'ledger_captured', None)
        if not self._ledger_candidates or not callable(needed) or not callable(observed):
            return
        from .api_requests import ApiError
        line = self._candidate_line
        captured = False
        refusals = []
        for under, slot, message in self._ledger_candidates.values():
            def eligible():
                return ((self._ledger_line is not None or self._explicit_ledger_line() == line)
                        and needed(line, slot['name']))

            try:
                if self.scratch_secrets is None:
                    refusals.append('ledger_candidate_state_unknown')
                    continue
                if not eligible():
                    refusals.append('ledger_candidate_ineligible')
                    continue
                copy = self._own_copy(message, under)
                if copy is None:
                    refusals.append('ledger_candidate_incomplete_request')
                    continue
                api = ApiRequests(self.store, self.work_id)
                sample = api.code_ledger_candidate(slot, *copy, host=under, extra_values=self.scratch_secrets,
                                                   eligible=eligible)
                if not eligible():
                    refusals.append('ledger_candidate_ineligible')
                elif observed(line, sample):
                    captured = True
                else:
                    refusals.append('ledger_candidate_observation_refused')
            except ApiError as exc:
                refusals.append(exc.code)
            except Exception as exc:
                refusals.append('ledger_candidate_unavailable')
                LOG.warning('ledger candidate capture unavailable kind=%s', type(exc).__name__)
        if refusals:
            result['ledger_capture_refusals'] = refusals
        if captured:
            propose = getattr(self.approvals, 'offer_ledger_setup', None)
            if callable(propose):
                try:
                    propose(line)
                except Exception as exc:
                    LOG.warning('ledger setup unavailable kind=%s', type(exc).__name__)

    def _own_copy(self, request, under):
        """#1446/#1831: ``(url, headers)`` of Still's own copy of a run's GET under the set host ``under``, or None.

        None when the runner may have cut the request's headers, or it did not go to that set host.
        """
        destination = _destination(request)
        pairs = request.get('headers') if isinstance(request.get('headers'), list) else []
        headers = [(pair[0], pair[1]) for pair in pairs if isinstance(pair, list) and len(pair) == 2
                   and isinstance(pair[0], str) and isinstance(pair[1], str)
                   and pair[0].lower() not in UNFORWARDED_HEADERS]
        # The runner bounds what it reports; a header list or value at its bound may be cut.
        whole = request.get('headersComplete') is not False and len(pairs) < RUNNER_HEADER_COUNT and all(
            len(str(pair[1])) < RUNNER_HEADER_CHARS for pair in pairs if isinstance(pair, list) and len(pair) == 2)
        if (not whole or request.get('literalMarkers') or request.get('protocol', 'https:') != 'https:'
                or under not in (destination, _hostname(destination))):
            return None
        query = str(request.get('query') or '')
        return f"https://{destination}{request.get('path') or '/'}" + (f'?{query}' if query else ''), headers

    def _ledger_before_change(self):
        """#2021: record the reviewed balance reads this run already sent before its next state change is judged.

        A run reads the balance and then orders.  Recorded only at the end of the run, that read did not count for
        the run's own order, and the first order of every settlement day was refused as an unmeasured loss.  The
        run waits for this decision, so the read is the account's state right before the order.  The values the run
        has put in its state files so far are redacted as at its end; while they cannot be read nothing is recorded.
        A read that could not be recorded stays for the end of the run and the gate judges without it, as before.
        """
        sent, earlier, noted = dict(self._ledger_requests), self._ledger_recorded, {}
        if not sent:
            return
        unknown = self._state_unknown
        try:
            scratch = self._scratch_values(self._run_states)
        finally:
            self._state_unknown = unknown  # the files are read again, and judged, at the end of the run
        if scratch is None:
            return
        self._ledger_observe(noted, scratch=scratch)
        if noted.get('ledger_reads_unrecorded'):
            self._ledger_requests, self._ledger_recorded = sent, earlier
        else:
            self._ledger_recorded = noted.get('ledger_reads_recorded', 0)

    def _ledger_observe(self, result, *, scratch=None):
        """#1831: record a line's ledger figures from Still's own read for each reviewed GET this run sent.

        The figures come only from the response Still received (``ApiRequests.code_own_read``), for the set's
        owner-reviewed read and fixed parameters; nothing the run printed or returned is read.  The run is told
        how many were recorded and the code of each refusal.  #1942: the owner's typed Work records too.
        #1947: its reading belongs to the account, so it goes to the lines whose loss caps cover that connection,
        not to whichever line the Work had open.  #2021: so does every other run's, besides the run's own line:
        another line's run or a condition check trades the same account and its caps read that ledger.
        """
        requests, self._ledger_requests = self._ledger_requests, {}
        line_id = self._ledger_line
        account_lines = getattr(self.approvals, 'ledger_account_lines', None)
        earlier, self._ledger_recorded = self._ledger_recorded, 0
        if earlier:
            result['ledger_reads_recorded'] = earlier
        if not requests or line_id is None and not callable(account_lines):
            return
        from .api_requests import ApiRequests
        from .line_ledger import LineLedger
        recorded = unrecorded = 0
        refusals = []
        scratch = self.scratch_secrets if scratch is None else scratch
        for (name, _index), (under, read, request) in sorted(requests.items(), key=lambda item: item[0]):
            # #1843 (C8): the run's effects already happened; a failed ledger read (a locked database, an
            # unexpected answer) is only an unrecorded read, never a failed run that invites a retry.
            try:
                lines = list(dict.fromkeys([*([line_id] if line_id is not None else []),
                                            *(account_lines(name) if callable(account_lines) else [])]))
                if not lines:
                    continue
                owners = dict(self._owners.get(under, ()))
                slot = owners.get(name)
                copy = self._own_copy(request, under) if scratch is not None and slot is not None else None
                observed = None
                if copy is not None and name in self._named:
                    observed = ApiRequests(self.store, self.work_id).code_own_read(
                        slot, copy[0], copy[1], host=read['host'], extra_values=tuple(scratch),
                        covering=list(owners.values()), required_query=read['params'], refusals=refusals)
                else:
                    refusals.append('ledger_candidate_incomplete_request')
                if observed is None:
                    unrecorded += 1
                    continue
                data, provenance = observed
                for line in lines:
                    LineLedger(self.store, time.time).record(line, name, read, data, provenance, work_id=self.work_id)
            except Exception:
                unrecorded += 1
                refusals.append('ledger_candidate_unavailable')
                continue
            recorded += 1
        if recorded or unrecorded:
            result['ledger_reads_recorded'] = earlier + recorded
        if unrecorded:
            result['ledger_reads_unrecorded'] = unrecorded
            result['ledger_read_refusals'] = refusals

    def _note_refused(self, message, reason):
        """#1250: keep a state-changing request to a secret set's host that Still refused before sending it.

        Not one the owner was asked to approve (``approval_requested``) and not a parameter-flow check.
        The run itself can still succeed (its code reads the refusal), so without this record a check
        that meant to change state and could not read as done.  The record says where Still refused it
        (``layer: still``, before any transport), and why in Still's own words; never a body or a value.
        """
        method = str(message.get('method') or '').upper()
        host = _destination(message)
        code = refusal_code(reason)
        if method in READ_METHODS:
            return
        known_host = host in self._owners or _hostname(host) in self._owners
        if not code and not known_host:
            return
        if len(self._refused) >= MAX_CHECKED_REQUESTS:
            # #1250 review: more than are kept; one unkeyed marker stands for them, so no later send clears them all.
            self._refused_overflow = True
            return
        # Held in memory as sent; redacted only once the run's own state values are known (``_redacted_refusals``).
        # Undeclared destinations are arbitrary worker input. Keep their
        # keyed identity and fixed problem without publishing an address.
        row = {'method': method[:10] if known_host else '', 'host': host[:253] if known_host else '',
               'path': str(message.get('path') or '/') if known_host else '',
               'layer': 'still', 'sent': False, 'reason': str(reason or '') if known_host else problem(code)['detail']}
        if code:
            row['problem'] = problem(code)
        if getattr(self, '_rehearsed', False):
            # #1274: recorded as rehearsed for a line in rehearsal, never as refused.
            row['rehearsal'] = True
        digest = self._request_digest(message, method, host if host in self._owners else _hostname(host))
        if digest:
            row['input_digest'] = digest
        self._refused.append(row)

    def _request_digest(self, message, method, host):
        """The keyed identity the dispatch ledger gives this exact request (``ApiRequests._effect_identities``), or None.

        Over the Work, the set, the method, the URL with its query and the body; a keyed digest, so it
        carries no value.  Computed as ``_state_change`` computes it, so a refused request and a later sent
        one compare by what they would change, not by their endpoint (#1250 review).  None when it cannot
        be computed: such a refusal is then never taken as made up by a later send.
        """
        from .api_requests import ApiRequests
        owners = self._owners.get(host) or ()
        if not owners:
            return None
        money = [owner for owner in owners if owner[1].get('money') is True]
        _name, slot = (money or owners)[0]
        path, query = str(message.get('path') or '/'), str(message.get('query') or '')
        # #1923 (Codex review): the exact destination, as ``_state_change`` binds it; ``host`` only finds the sets.
        url = f'https://{_destination(message)}{path}' + (f'?{query}' if query else '')
        try:
            identity, _keys = ApiRequests(self.store, self.work_id, approvals=self.approvals)._effect_identities(
                slot, method, url, message.get('bodyText'))
        except Exception:  # noqa: BLE001 - an unknown identity only keeps the refusal standing
            return None
        return identity if isinstance(identity, str) and identity else None

    def _redacted_refusals(self, *, unknown=None):
        """The refused requests with stored secrets and this run's own state values redacted (#1250 review).

        A run can obtain a token, keep it in its state file and put it in a refused path; that value is
        known only after the run (``scratch_secrets``).  When it is not known (``_state_unknown``), the
        path and reason are withheld rather than shown unredacted.
        """
        from .current_context import redact_known_secrets
        scratch = self.scratch_secrets
        if unknown is None:
            unknown = scratch is None and getattr(self, '_state_unknown', False)
        extra = {'extra_values': scratch} if scratch else {}

        def clean(text, limit):
            return '[withheld]' if unknown else redact_known_secrets(self.store, text, **extra)[:limit]
        rows = [{**row, 'path': clean(row['path'], 300), 'reason': clean(row['reason'], 300)} for row in self._refused]
        if self._refused_overflow:
            rows.append({'method': '', 'host': '', 'path': '', 'layer': 'still', 'sent': False, 'overflow': True,
                         'reason': f'more than {MAX_CHECKED_REQUESTS} refused requests; the rest are not listed',
                         'problem': problem('code_run_refusal_overflow')})
        return rows

    def _load_states(self, names, workdir, env):
        """#1380: each named set's run state as ``<SET>_STATE_FILE`` in the run directory.

        A small JSON object the code may read and rewrite (an access token and its expiry, for
        example), so a run reuses a valid token instead of requesting a new one each time.  It is
        kept encrypted between runs, bound to the set's exact metadata, and redacted from output.
        """
        from .api_credentials import ApiCredentials
        from .api_requests import env_name, slots
        self._state_unknown = False
        current, states = slots(self.store), {}
        for name in names:
            slot = current.get(name)
            if slot is None:
                continue
            path = Path(workdir, f'state-{name}.json')
            original = ApiCredentials(self.store).read_state(name, slot)
            path.write_text(original or '{}', encoding='utf-8')
            self._state_before[name] = hashlib.sha256((original or '{}').encode()).digest()
            env[env_name(name, 'STATE_FILE')] = str(path)
            states[name] = (slot, path)
        return states

    def _save_states(self, states):
        from .api_credentials import MAX_STATE_BYTES, ApiCredentials, secret_state_values
        saved, scratch_secrets = {}, set()
        for name, (slot, path) in states.items():
            text = read_run_file(path, MAX_STATE_BYTES)
            self._state_secrets(text, self._state_before[name], scratch_secrets)
            if not self.persist_states:
                continue
            saved[name] = text is not None and ApiCredentials(self.store).write_state(name, slot, text)
            if saved[name] and hashlib.sha256(text.encode()).digest() != self._state_before[name]:
                self.changed_state = True
        return saved, scratch_secrets | self._token_values

    def _scratch_values(self, states):
        """The state values of a run that stopped early, without saving them; None when not all are known."""
        from .api_credentials import MAX_STATE_BYTES
        scratch = set()
        for name, (_slot, path) in states.items():
            self._state_secrets(read_run_file(path, MAX_STATE_BYTES), self._state_before[name], scratch)
        return None if self._state_unknown else scratch | self._token_values

    def _state_secrets(self, text, before, scratch_secrets):
        """#1126 review: the values a run put in a state file are redacted from its output, saved or not.

        A state the run changed but that cannot be read for its values (too large, not JSON, a link) leaves
        them unknown, so the run's output is withheld rather than handed on unredacted.
        """
        from .api_credentials import secret_state_values
        from .api_requests import public_destination
        if text is not None and hashlib.sha256(text.encode()).digest() == before:
            return
        try:
            if text is None:
                raise ValueError('unreadable state file')
            public = public_destination(self.store)  # #1926
            scratch_secrets.update(value for value in secret_state_values(text) if not public(value))
        except ValueError:
            self._state_unknown = True

    def _decide(self, message, policy, check=False):
        """Reads only: GET/HEAD to a host this run may reach, or a non-GET request the owner reviewed as a read.

        ``check`` (#1486): a parameter-flow check, where every other request is refused unsent.
        #208 review: while work mode is on every request is refused unsent, a run already going included.
        """
        from . import intranet, work_mode
        method = str(message.get('method') or '').upper()
        host = _host(message.get('host'))
        # #209: a declared intranet host is reached only on a declared port, read again for every
        # request (a removed host is refused from the next one); in work mode it is the only destination.
        # #284 review: the runner reports the effective port (``url.host`` omits a default one); a request
        # that does not say is judged on the port its host names, else none is declared for it.
        name = _hostname(host)
        port = message.get('port')
        if not isinstance(port, int) or isinstance(port, bool):
            port = int(host.rsplit(':', 1)[1]) if host != name else None
        reached = (name, port) if port is not None and intranet.declared(self.store, name, port) else None
        refused = work_mode.refusal(self.store, 'code_run', reached)
        if refused:
            return _refuse_request('work_mode', refused)
        if name in self._intranet_hosts and reached is None:
            return _refuse_request('intranet_not_declared', msg('intranet.not_declared', host=host))
        # A host named without a port covers every port of that host, as in sandbox-runtime's
        # allowedDomains (live: an API served on :9443 under a set listing the bare host).
        if host not in policy:
            # The runner omits a default port (80) from the host, which the run itself may have named.
            explicit = f'{name}:{port}'
            host = explicit if explicit in policy and explicit not in self._owners else _hostname(host)
        if host not in policy:
            return _refuse_request('code_run_host_not_allowed',
                                   f'host not allowed in this run; allowed: {", ".join(sorted(policy)) or "none"}')
        # #1922: a reviewed read under a bare set host may name the port the request went to.
        path = message.get('path') or '/'
        if method in READ_METHODS or {f"{method} {host}{path}", f"{method} {_destination(message)}{path}"} & set(policy[host]):
            owners = self._owners.get(host) or ()
            if method == 'POST' and len(owners) == 1:
                binding = [str(getattr(self.store, 'private', '')), *owners[0][:1], self._set_bindings.get(owners[0][0])]
                self._sign_in = issued_tokens.request_key(binding, message)
            return True, ''
        if check:
            return _refuse_request('code_run_check_read_only', CHECK_TEXT)
        if self.approvals is not None and host in self._owners:
            self._ledger_before_change()
            return self._state_change(message, method, host)
        # Name what is allowed (live: a worker read a refused path as "POST is blocked" and gave up).
        reviewed = ', '.join(sorted(policy[host])) or 'none'
        return _refuse_request('code_run_read_only',
                               f'only GET/HEAD and owner-reviewed reads are allowed; reviewed reads here: {reviewed}. '
                               'Check the exact path, or propose the read in the secret set.')

    def _token_answer(self):
        """#2034: how the runner treats an allowed sign-in.

        ``answer``: the token already issued for it, returned unsent.  Otherwise the request goes out and the
        runner reports the response (``keep``); ``fallback`` is returned when the service refuses to issue
        another one now.  A sign-in a run makes again goes out: the first token may not have worked.
        """
        held = issued_tokens.ISSUED.held(self._sign_in)
        again = self._sign_in in self._signed_in
        self._signed_in.add(self._sign_in)
        if held is None:
            return {'keep': True}
        body, fresh = held
        self._token_values |= issued_tokens.token_values(body)
        return {'answer': body} if fresh and not again else {'keep': True, 'fallback': body}

    def _release_sign_ins(self, waiting, sign_ins, process):
        """#2038: answer the sign-ins that waited for another with its token; the next one goes out when it brought none."""
        now, left = self.clock(), []
        for identity, key, row, until in waiting:
            if any(key == other for other, _row in sign_ins.values()) and now < until:
                left.append((identity, key, row, until))
                continue
            held = issued_tokens.ISSUED.held(key)
            if held is not None:
                self._token_values |= issued_tokens.token_values(held[0])
                row['answered_by'], token = HELD_TOKEN, {'answer': held[0]}
            else:
                sign_ins[identity], token = (key, row), {'keep': True}
            process.stdin.write(json.dumps({'id': identity, 'allow': True, 'token': token}) + '\n')
            process.stdin.flush()
        waiting[:] = left

    def _token_settled(self, message, key, row):
        """The service's answer to a sign-in that went out."""
        if key is None:
            return
        status, body = message.get('status'), message.get('body')
        if message.get('fallback'):
            row['answered_by'] = HELD_TOKEN
        elif isinstance(status, int) and 200 <= status < 300:
            self._token_values |= issued_tokens.token_values(body)
            issued_tokens.ISSUED.keep(key, body)
        elif status in (400, 401):
            issued_tokens.ISSUED.forget(key)  # the credentials themselves were refused (RFC 6749 5.2)

    def _state_change(self, message, method, host):
        """#1456: a state-changing request to a secret set's host, sent once.

        Reuses ``api_request``'s machinery: the replay and currentness guard and the dispatch claim
        (``ApiRequests._effect_guard``), and for a payment the per-action approval binding
        (``step_binding`` over the set, method, URL with its query and the body with masked values as
        ``{{NAME}}``).  #619 (owner decision 2026-11-03): only a set the owner marked as moving money
        makes a request a payment, as for ``api_request``; a payment without a consumed approval is
        refused and the owner is asked to approve exactly it.  Any other state change follows the
        pilot posture: no per-action approval, still claimed once and never replayed.
        """
        from .agent_runtime import ToolError
        from .api_requests import ApiError, ApiRequests
        from .browser_session import step_binding
        from .current_context import redact_known_secrets
        # #619 (Codex P1 on #626): every loaded set's credentials reach the sandbox, and a request does not
        # say which one it used, so a host is money when any set loaded for it is (fail-closed). The
        # binding and the dispatch claim use that money set; a host only non-money sets cover is not.
        owners = self._owners[host]
        # #1923: ``host`` is the set host the request matched; a bare set host covers every port, so the owner's
        # preview, the binding, the claim and the order map name the exact destination the sandbox sends to.
        under, host = host, _destination(message)
        money = [owner for owner in owners if owner[1].get('money') is True]
        name, slot = (money or owners)[0]
        body = message.get('bodyText')
        if body is None or len(body) > APPROVAL_BODY_CHARS:
            return _refuse_request('code_run_approval_unrepresentable',
                                   'this request body cannot be shown to the owner for approval (not text, or too long)')
        path, query = str(message.get('path') or '/'), str(message.get('query') or '')
        url = f'https://{host}{path}' + (f'?{query}' if query else '')
        # #619: ``slots`` already reads a legacy set with no money mark as money; only a host whose every
        # loaded set is marked ``money: false`` has changes that are not labelled a payment.
        effect = 'payment' if money else 'mutate'
        api = ApiRequests(self.store, self.work_id, approvals=self.approvals,
                          ledger=getattr(self.download_budget,'ledger',None))
        binding = step_binding(self.work_id, 'code_run', url, f'{name}|{method}|{url}', argument=body,
                               state=f"code-effect-v1|{name}@{slot['revision']}|{effect}")
        destination = host
        pairs = message.get('headers')
        headers = {pair[0].lower(): pair[1] for pair in pairs if isinstance(pair, list) and len(pair) == 2
                   and isinstance(pair[0], str)} if isinstance(pairs, list) else {}
        check_request = (name if len(owners) == 1 else None, method, destination, path, headers)
        cap_binding = None
        bindings = getattr(self, '_set_bindings', None)
        exact_request = self._own_copy(message, under) if bindings and len(owners) == 1 else None
        if exact_request is not None:
            from .api_requests import content_digest
            exact_url, _ = exact_request
            cap_binding = step_binding(self.work_id, 'code_run', exact_url, f'{name}|{method}|{exact_url}',
                                       argument=body, state=content_digest({
                                           'kind': 'loss-unknown', 'sets': bindings, 'request': binding, 'headers': pairs}))
        ready = getattr(self.approvals, 'unknown_loss_ready', None)
        exact_cap = cap_binding is not None and callable(ready) and ready(cap_binding)
        if getattr(self, '_unknown_loss_replay', False) and not exact_cap:
            return _refuse_request('approval_required', APPROVAL_REQUESTED_TEXT)
        try:
            identity, replay_keys = api._effect_identities(slot, method, url, body)
            api._effect_guard(slot, identity, replay_keys, approved_next=exact_cap or api._exact_step_ready(binding, effect),
                              check_request=check_request)
        except ApiError as exc:
            from .agent_runtime import EFFECT_REHEARSAL
            self._rehearsed = exc.code == EFFECT_REHEARSAL
            if exc.code == 'loss_unknown' and cap_binding is not None:
                self._unknown_loss_request = (cap_binding, identity, slot, method, destination, path, query, body,
                                              message.get('literalMarkers'))
            return _request_error(exc)
        if exact_cap:
            try:
                # An offer written by an older preview must still pass today's marker check.
                _verify_approval_markers(body)
            except ValueError:
                return False, msg('code_run.approval_preview_unrepresentable')
            return self._claim_state_change(api, slot, identity, replay_keys, method, effect, host, path,
                                            approved_next=True, check_request=check_request, binding=cap_binding,
                                            spend=cap_binding)
        if effect == 'payment':
            # #1470: the AI's description comes first for the owner to read; the exact request below is
            # what is approved, so the description can never widen it.  Live 2026-10-14 (owner): plain
            # words first, money said plainly, no internal set or effect names.
            note = redact_known_secrets(self.store, getattr(self, '_note', ''))
            lines = [note] if note else []
            if effect == 'payment':
                lines.append(APPROVAL_MONEY_LINE)
            if getattr(self.approvals, 'request_content_after_run', False):
                # #1195 review: values this run fetches are known only after it; the record kept now names
                # where the request goes, and the notice made after the run shows it redacted.
                lines.append(f"{APPROVAL_EXACT_LABEL} {method} {host}")
            else:
                if self._fields:
                    shown_lines, check = approval_field_lines(self._fields, body, query,
                                                              lambda value: redact_known_secrets(self.store, value))
                    lines.append('\n'.join([APPROVAL_FIELDS_LABEL, *shown_lines, check]))
                lines.append(self._exact_request_label(method, host, path, query, body))
            label = '\n\n'.join(lines)
            mode = getattr(self.approvals, 'payment_autonomy', None)
            from .api_requests import order_amount
            # #1832: an owner-reviewed order map of the one set this request goes through computes its amount
            # from the sent body; two sets on one host, or a body off the map, leave it uncomputed (fail closed).
            scope = {'capability': check_request[0],
                     'amount': order_amount([owner[1] for owner in owners], method, (host, under), path, body, query)}
            if callable(getattr(self.approvals, 'api_effect_evidence', None)):
                scope['check_request'] = check_request
            try:
                ticket = mode(binding, label, **scope) if callable(mode) else None
                exact = not ticket and api._exact_step_ready(binding, effect)
            except (ToolError, ApiError) as exc:
                # A check whose row changed since the preflight is refused here, not raised through the run.
                return _request_error(exc)
            api._payment_ticket = (binding, label, ticket, scope) if ticket else None
            if ticket or exact:
                return self._claim_state_change(api, slot, identity, replay_keys, method, effect, host, path,
                                                approved_next=bool(exact), check_request=check_request,
                                                spend=binding if exact else None)
            unattended = getattr(self.approvals, 'unattended', None)
            if callable(unattended) and unattended():
                from .quickstart_service import UNATTENDED_APPROVAL_TEXT
                return _refuse_request('unattended_run', UNATTENDED_APPROVAL_TEXT)  # #619: a run with no owner present asks nothing.
            if not note:
                return _refuse_request('approval_note_required', APPROVAL_NOTE_REQUIRED)
            # #1849 review: while a loss cap holds on the set's account, the card names it.
            from .api_requests import cap_account_of
            cap_text = getattr(self.approvals, 'cap_text', None)
            held = cap_text(cap_account_of(slot, check_request)) if callable(cap_text) else ''
            try:
                self.approvals.request(binding, f'{label}\n\n{held}' if held else label)
            except ValueError as exc:
                # #619: a run with no owner present (a scheduled run) asks nothing and says why.
                return _request_error(exc)
            self._asked.append({'method': method, 'host': host, 'path': redact_known_secrets(self.store, path)})
            return _refuse_request('approval_required', APPROVAL_REQUESTED_TEXT)
        gate=getattr(self.approvals,'self_set_write',None)
        ticket=None
        if callable(gate):
            try:ticket=gate(binding,['slot:'+owner[0] for owner in owners],method,url,('body',),description=body,
                            values={'url': url, 'body': body},note=redact_known_secrets(self.store, self._note),require_note=True)
            except ValueError as exc:
                if getattr(exc,'code',None)=='approval_required':
                    self._asked.append({'method':method,'host':host,'path':redact_known_secrets(self.store,path)})
                return _request_error(exc)
        try:
            result=self._claim_state_change(api, slot, identity, replay_keys, method, effect, host, path,
                                            write_ticket=ticket, check_request=check_request)
        except Exception:
            if ticket:self.approvals.self_set_write_release(ticket)
            raise
        if result[0] and ticket:self.__dict__.setdefault('_write_tickets',[]).append(ticket)
        elif ticket:self.approvals.self_set_write_release(ticket)
        return result

    def _offer_unknown_loss(self):
        """Publish the refused request only when its exact order can be safely shown."""
        request = self._unknown_loss_request
        offer = getattr(self.approvals, 'request_unknown_loss', None)
        if request is None or not callable(offer):
            return
        from .api_requests import ApiRequests
        from .current_context import redact_known_secrets

        binding, identity, slot, method, host, path, query, body, literal_markers = request
        try:
            if literal_markers is True:
                raise UnverifiedApprovalMarker()
            if binding is None or self.scratch_secrets is None:
                raise ValueError('incomplete request')
            ApiRequests(self.store, self.work_id)._require_current_slot(slot)
            shown_query, shown_body, aliased = exact_approval_preview(
                self.store, slot, path, query, body, self.scratch_secrets, masked_body=literal_markers is False)
            label = self._format_request_label(method, host, path, shown_query, shown_body)
            if aliased:
                label += '\n' + msg('code_run.approval_preview_aliases')
            label = msg('owner_roots.exact_unknown_order') + '\n\n' + label
            redacted = redact_known_secrets(self.store, label, extra_values=self.scratch_secrets)
            if redacted != label:
                raise ValueError('protected approval label')
        except Exception as exc:
            code = ('code_approval_preview_unverified_marker' if isinstance(exc, UnverifiedApprovalMarker)
                    else 'code_approval_preview_unrepresentable')
            self._hidden_approval_path = path
            for row in self._refused:
                if row.get('input_digest') == identity:
                    row.update(code=code, path='[withheld]',
                               reason=msg('code_run.approval_preview_unrepresentable'))
            return
        offer(binding, redacted)
        self._asked.append({'method': method, 'host': host, 'path': path})

    @staticmethod
    def _format_request_label(method, host, path, query, body):
        shown = ' '.join(part for part in (f'?{query}' if query else '', body) if part)
        exact = f"{APPROVAL_EXACT_LABEL} {method} {host}{path}"
        return exact + (f"\n{APPROVAL_CONTENT_LABEL} {shown}" if shown else '')

    def _exact_request_label(self, method, host, path, query, body, extra_values=()):
        from .current_context import redact_known_secrets
        scratch = {'extra_values': extra_values} if extra_values else {}
        shown = ' '.join(part for part in (f'?{query}' if query else '', body) if part)
        shown = redact_known_secrets(self.store, shown, **scratch)
        exact = f"{APPROVAL_EXACT_LABEL} {method} {host}{redact_known_secrets(self.store, path, **scratch)}"
        return exact + (f"\n{APPROVAL_CONTENT_LABEL} {shown}" if shown else '')

    def _claim_state_change(self, api, slot, identity, replay_keys, method, effect, host, path, *,
                            approved_next=False, write_ticket=None, check_request=None, binding=None, spend=None):
        from .api_requests import ApiError
        from .current_context import redact_known_secrets
        try:
            claim = api._effect_guard(slot, identity, replay_keys, method=method, effect=effect, destination=host,
                                      approved_next=approved_next or bool(
                                          write_ticket and write_ticket.get('authorized_by') == 'owner-step'),
                                      check_request=check_request, binding=binding, spend=spend)
            if getattr(api, '_payment_ticket', None):
                binding, label, ticket, scope = api._payment_ticket
                try:
                    self.approvals.payment_autonomy(binding, label, ticket=ticket, **scope)
                except ValueError as exc:
                    api._release_effect(claim)
                    return _request_error(exc)
        except ApiError as exc:
            from .agent_runtime import EFFECT_REHEARSAL
            self._rehearsed = exc.code == EFFECT_REHEARSAL
            return _request_error(exc)
        if write_ticket:
            try:self.approvals.self_set_write_check(write_ticket)
            except ValueError as exc:
                api._release_effect(claim)
                return _request_error(exc)
        self._claims.append((claim, method, host, redact_known_secrets(self.store, path)))
        # #1250 review: the request's own keyed identity (the dispatch ledger's ``input_digest``), so a later
        # refused/sent comparison covers its query and body, never only its endpoint.
        self._claim_digests[claim] = identity
        return True, ''

    def _session(self, node, runtime, workdir, argv, policy, roots, timeout, requests, phase,
                 masked=(), plain=None, recorded=None, download_file=None, sandbox=None, watch=None):
        # #209: sandbox-runtime refuses loopback, link-local, metadata and this Mac's own addresses for every
        # allowed name; a session that reaches no declared intranet host is refused private-use space too.
        from . import intranet
        denied = [*intranet.SPECIAL_PURPOSE, *(() if any(_hostname(host) in self._intranet_hosts for host in policy)
                                              else intranet.PRIVATE_USE)]
        config = {'workdir': workdir, 'argv': argv, 'allowedDomains': sorted(policy), 'deniedResolvedAddresses': denied,
                  'denyRead': private_roots(), 'allowRead': roots,
                  'env': {**(plain or {}), 'PATH': '/usr/bin:/bin', 'HOME': workdir, 'LANG': 'en_US.UTF-8',
                          'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1'},
                  'masked': list(masked), 'timeoutMs': timeout * 1000, 'outputBytes': OUTPUT_BYTES}
        private = getattr(self.store, 'private', None)
        if private is not None:
            config['denyRead'].append(os.path.realpath(private))
        if download_file is not None:
            config['allowRead'] = [*roots, download_file]
            config['denyWrite'] = [os.path.dirname(download_file)]
            config['env']['STILL_DOWNLOAD_FILE'] = download_file
        # #1833 (review fix 4 on #1848): sandbox-runtime makes /tmp/claude writable for every sandbox and hands it to
        # the code as TMPDIR, so one run could leave a value there for another.  The run's own directory is its
        # TMPDIR instead (``CLAUDE_CODE_TMPDIR`` below, an empty folder Still owns), and every run is read-denied
        # /tmp/claude; on macOS none may write it either.  Review r5 on #1848: Still never removes /tmp/claude
        # (another tool, Claude Code, keeps its own live files there).  Linux limit, stated in the Secretary Agency
        # Contract: sandbox-runtime 0.0.79 grants /tmp/claude as its own write path whatever ``CLAUDE_CODE_TMPDIR``
        # says (only ``TMPDIR`` follows it), and on Linux binds it back writable over the read-deny when it exists.
        config['denyRead'] = [*config['denyRead'], *SHARED_TMP]
        if sys.platform == 'darwin':
            config['denyWrite'] = [*config.get('denyWrite', ()), *SHARED_TMP]
        if sandbox:
            # #1833: one line's workspace (read-write) and its package environment (read-only); every other
            # line's workspace stays read-denied with their common parent.
            config['allowRead'] = [*config['allowRead'], *sandbox.get('read', ())]
            config['denyRead'] = [*config['denyRead'], *sandbox.get('deny', ())]
            if sandbox.get('write'):
                config['allowWrite'] = list(sandbox['write'])
            if sandbox.get('pins') and sys.platform == 'darwin':
                # Review fix 1(a) on #1848: a write-denied name inside each writable directory, so the directory
                # itself (and each of its parents) can be neither removed, renamed nor replaced from inside.
                config['denyWrite'] = [*config.get('denyWrite', ()), *sandbox['pins']]
            if sandbox.get('write') and sys.platform == 'darwin':
                # Review r7 on #1848: the writable directories' own inodes keep their attributes, flags, mode and
                # ACL (the runner adds a literal deny to the profile), so code can grow or lock only what is inside.
                config['lockedRoots'] = list(sandbox['write'])
            config['env'].update(sandbox.get('env') or {})
            # Review fix 1(b,c) on #1848: the runner checks again, after it resolved the paths, right before it starts.
            config['pinned'] = [[path, str(dev), str(ino)] for path, dev, ino in sandbox.get('pinned') or ()]
        _sweep_in_background()
        runner_tmp = tempfile.mkdtemp(prefix=RUNNER_TMP_PREFIX, dir=RUNNER_TMP_PARENT)
        try:
            process = self.popen([node, str(Path(runtime) / 'runner.mjs')], cwd=str(runtime), stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                 env={'PATH': f'{Path(node).parent}:/usr/bin:/bin', 'HOME': workdir,
                                      'CLAUDE_CODE_TMPDIR': workdir, 'TMPDIR': runner_tmp})
        except BaseException:
            _remove_tree(runner_tmp)
            raise
        lines, sign_ins, waiting = queue.Queue(), {}, []

        def pump():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)
        threading.Thread(target=pump, daemon=True).start()
        deadline = self.clock() + timeout + RUNNER_GRACE
        on_claim = getattr(self.approvals, 'api_effect_claimed', None)
        try:
            # Codex P1 on #1848: a run stopped while it was being prepared is never handed to the runner.
            if self.interrupted is not None and self.interrupted():
                raise CodeRunError('작업이 중단되어 코드 실행을 멈췄어요.', 'code_run_interrupted')
            if sandbox and sandbox.get('pinned'):
                # Review fix 1(b,c) on #1848: every granted directory is still the one Still made, right before start.
                from .line_workspace import verify_identities
                verify_identities(sandbox['pinned'])
            process.stdin.write(json.dumps(config) + '\n')
            # #233: the runner process exists and has its configuration, so the code may run and send from
            # here; a failure to start it (``popen``) or to hand it the configuration let nothing out.  The
            # line is complete once written (line buffered), so the mark comes before the flush.
            from .agent_runtime import handed_off
            handed_off()
            self.started = True
            process.stdin.flush()
            while True:
                if self.interrupted is not None and self.interrupted():
                    raise CodeRunError('작업이 중단되어 코드 실행을 멈췄어요.', 'code_run_interrupted')
                if watch is not None:
                    watch()
                if self.clock() > deadline:
                    raise CodeRunError('코드 실행 환경이 제때 끝나지 않아 멈췄어요.', 'code_run_timeout')
                if waiting:
                    self._release_sign_ins(waiting, sign_ins, process)
                try:
                    line = lines.get(timeout=0.5)
                except queue.Empty:
                    continue
                if line is None:
                    raise CodeRunError('코드 실행 환경이 결과 없이 끝났어요.', 'code_run_failed')
                message = json.loads(line)
                if message.get('type') == 'request':
                    # #1486: a parameter-flow check records what each call would send.
                    if recorded is not None and len(recorded) < MAX_CHECKED_REQUESTS:
                        entry = {key: str(message.get(field) or '')[:APPROVAL_BODY_CHARS] for key, field in
                                 (('method', 'method'), ('host', 'host'), ('path', 'path'), ('query', 'query'),
                                  ('body', 'bodyText'))}
                        # #1489: an argument may travel in a header (a token, an account), as the request sends it.
                        pairs = message.get('headers') if isinstance(message.get('headers'), list) else []
                        entry['headers'] = '\n'.join(f'{pair[0]}: {pair[1]}' for pair in pairs[:64]
                                                     if isinstance(pair, list) and len(pair) == 2)[:APPROVAL_BODY_CHARS]
                        recorded.append(entry)
                    claims, asked = len(self._claims), len(self._asked)
                    self._rehearsed, self._sign_in = False, None
                    allow, reason = self._decide(message, policy, check=recorded is not None)
                    token = self._token_answer() if allow and self._sign_in else {}
                    if 'answer' in token:
                        # #2034: answered with the token the service already issued; nothing was sent.
                        requests.append({'phase': phase, 'method': str(message.get('method') or '')[:10],
                                         'host': _host(message.get('host'))[:253],
                                         'path': str(message.get('path') or '/')[:300],
                                         'allowed': True, 'answered_by': HELD_TOKEN})
                        process.stdin.write(json.dumps({'id': message.get('id'), 'allow': True, 'token': token}) + '\n')
                        process.stdin.flush()
                        continue
                    if not allow and phase == 'run' and recorded is None and len(self._asked) == asked:
                        self._note_refused(message, reason)
                    if len(self._claims) > claims:
                        self._claim_requests[self._claims[-1][0]] = message
                    if (allow and phase == 'run' and self._reconcile is not None and recorded is None
                            and str(message.get('method') or '').upper() == 'GET'
                            and str(message.get('path') or '/') == self._reconcile[1]):
                        self._status_read = message
                    if (allow and phase == 'run' and recorded is None
                            and str(message.get('method') or '').upper() == 'GET'):
                        self._note_ledger_read(message)
                        if self._candidate_line is not None:
                            self._note_balance_candidate(message)
                    if callable(on_claim) and len(self._claims) > claims:
                        receipt, method, host, path = self._claims[-1]
                        # Rendered after the run, once its state values are known (#1195 review).
                        on_claim(receipt, (method, host, path, message.get('query'), message['bodyText']))
                    if allow and phase == 'run':
                        allowed_host = _host(message.get('host'))[:253]
                        self.allowed_hosts.add(allowed_host)
                        if self.count_allowed_requests:
                            name = _hostname(allowed_host)
                            if name in self.allowed_requests or len(self.allowed_requests) < MAX_HOSTS:
                                self.allowed_requests[name] = self.allowed_requests.get(name, 0) + 1
                    if allow and len(self.sent) < MAX_CHECKED_REQUESTS:
                        pairs = message.get('headers') if isinstance(message.get('headers'), list) else []
                        parts = [message.get('path'), message.get('query'), message.get('bodyText'),
                                 *(pair[1] for pair in pairs[:64] if isinstance(pair, list) and len(pair) == 2)]
                        self.sent.append(('\n'.join(str(part) for part in parts if part)[:APPROVAL_BODY_CHARS],
                                          _host(message.get('host'))[:253]))
                    requests.append({'phase': phase, 'method': str(message.get('method') or '')[:10],
                                     'host': _host(message.get('host'))[:253], 'path': str(message.get('path') or '/')[:300],
                                     'allowed': allow})
                    if token:
                        if any(key == self._sign_in for key, _row in sign_ins.values()):
                            # #2038: one sign-in at a time: this one waits for the answer of the one on its way.
                            waiting.append((message.get('id'), self._sign_in, requests[-1], self.clock() + SIGN_IN_WAIT_SECONDS))
                            continue
                        sign_ins[message.get('id')] = (self._sign_in, requests[-1])
                    process.stdin.write(json.dumps({'id': message.get('id'), 'allow': allow, 'reason': reason,
                                                    **({'token': token} if token else {})}) + '\n')
                    process.stdin.flush()
                elif message.get('type') == 'token':
                    self._token_settled(message, *sign_ins.pop(message.get('id'), (None, {})))
                    self._release_sign_ins(waiting, sign_ins, process)
                elif message.get('type') == 'result':
                    output = {stream: str(message.get(stream) or '') for stream in ('stdout', 'stderr')}
                    if self.withhold_truncated_output:
                        for stream in message.get('truncated') or ():
                            if stream in output:
                                output[stream] = '[output exceeded capture limit]'
                    return {'exit_status': message.get('exit'), 'timed_out': bool(message.get('timedOut')), **output}
                elif message.get('type') == 'error':
                    raise CodeRunError('코드 실행 환경을 시작하지 못했어요.', 'code_run_failed')
        except (OSError, ValueError) as exc:
            if isinstance(exc, CodeRunError):
                raise
            raise CodeRunError('코드 실행 환경과 통신하지 못했어요.', 'code_run_failed') from None
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            # #2138: the runner cleans its own folders before it reports or leaves; this covers one killed.
            _remove_tree(runner_tmp)

    def _result(self, code, packages, hosts, outcome, requests, names=(), failed=None, *, scratch_secrets=()):
        from .current_context import redact_known_secrets
        # An in_code value can appear in a request path; the log keeps it redacted like the output.
        hidden = getattr(self, '_hidden_approval_path', None)
        requests = [{**row, 'path': '[withheld]' if row['path'] == hidden else
                     redact_known_secrets(self.store, row['path'])} for row in requests[:200]]
        scratch = {'extra_values': scratch_secrets} if scratch_secrets else {}
        result = {'exit_status': outcome['exit_status'], 'timed_out': outcome['timed_out'],
                  'stdout': redact_known_secrets(self.store, outcome['stdout'], **scratch),
                  'stderr': redact_known_secrets(self.store, outcome['stderr'], **scratch),
                  'requests': requests, 'packages': packages, 'hosts': hosts, 'secrets': list(names),
                  'sandbox': f'sandbox-runtime {RUNTIME_VERSION}',
                  'code_digest': hashlib.sha256(code.encode()).hexdigest()[:16],
                  # #989: URL strings like every other tool's sources; the Work's source list is deduplicated as one list.
                  'sources': [f"https://{row['host']}{row['path']}" for row in requests
                              if row['allowed'] and row['phase'] == 'run' and not row.get('answered_by')][:20]}
        if failed:
            result['failed_phase'] = failed
        return result


def evidence(result):
    """What Evidence keeps of a run: never its output, code or request bodies.

    #1456: the state-changing requests it sent (``effects``), an unresolved one (``effect: unknown``)
    and the ones waiting for the owner (``refused_because``), by method, host and path only.
    """
    kept = {key: result.get(key) for key in ('exit_status', 'timed_out', 'packages', 'hosts', 'secrets', 'sandbox', 'code_digest',
                                             'failed_phase', 'effects', 'effect_digests', 'effect', 'download_artifact', 'check_proof',
                                             'workspace', 'ledger_capture_refusals', 'ledger_reads_recorded',
                                             'ledger_reads_unrecorded', 'ledger_read_refusals')
            if key in result}
    if result.get('approval_requested'):
        kept['refused_because'] = 'owner-approval-requested'
        kept['approval_requested'] = result['approval_requested']
    if result.get('refused_effects'):
        # #1250: refused unsent by Still, nobody asked; by method, host, path and Still's reason only.
        kept['refused_effects'] = [{key: row.get(key) for key in ('method', 'host', 'path', 'layer', 'sent', 'reason', 'input_digest',
                                                         'overflow', 'rehearsal', 'code', 'problem') if key in row}
                                   for row in result['refused_effects'][:MAX_CHECKED_REQUESTS] if isinstance(row, dict)]
    if isinstance(result.get('library'), dict):
        # #1486: what happened to each set's library, never its source.  #1489: and why a proposal was not
        # kept (Still's own text naming functions and arguments), so the Work's records can show it.
        kept['library'] = {name: {key: (str(item[key])[:300] if key == 'reason' else item[key])
                                  for key in ('state', 'version', 'functions', 'dropped', 'failed', 'reason') if item.get(key) is not None}
                           for name, item in result['library'].items() if isinstance(item, dict)}
    return kept | {'requests': [{**{key: row.get(key) for key in ('phase', 'method', 'host', 'path', 'allowed')},
                                 **({'answered_by': row['answered_by']} if row.get('answered_by') else {})}
                                              for row in (result.get('requests') or [])[:50]]}
