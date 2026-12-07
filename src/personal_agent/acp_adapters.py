"""The pinned Agent Client Protocol adapters for Codex and Claude Code (#1475).

Adopted, not built: the official ``@agentclientprotocol/codex-acp`` 2.13.0 and
``@agentclientprotocol/claude-agent-acp`` 0.114.0 (both Apache-2.0, from the
Agent Client Protocol organization; spike #1473), run on Still's pinned
Node.js from ``node_runtime``.  They are installed the way the iMessage
sidecar's packages are (#1142): the shipped ``package-lock.json`` pins every
package's version, registry URL and ``sha512`` integrity, its own digest is
pinned here, and ``npm ci --ignore-scripts`` installs exactly it (npm checks
each tarball against its integrity).  No package runs an install script.  The
installed tree is published only after both adapters answer an ACP
``initialize`` with their pinned name and version, and its file digests are
recorded and checked again before the first use in each process.

The adapters bundle the agent runtimes they drive (the Codex binary from
``@openai/codex`` 0.172.0, and the Claude Agent SDK 0.3.333 with its native
``claude`` binary, under Anthropic's commercial terms as the Claude Code CLI
is).  Both come from the npm registry on the owner's machine; Still does not
redistribute them.  Nothing here knows what a turn is for.
"""

import hashlib
import json
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import node_runtime

SOURCE = Path(__file__).with_name('acp_adapters')
RUNTIME_FILES = ('package.json', 'package-lock.json')
LOCK_SHA256 = '9748f003fe2f806ec6e70ce7804b51bb214b391b37353c54c482277aa4a73b1e'
#: ``engine id -> (package, version, entry inside the package)``.  The version is also the
#: ``agentInfo.version`` the adapter reports in ``initialize``, with the package name as its name.
ADAPTERS = {
    'codex': ('@agentclientprotocol/codex-acp', '2.13.0', ('dist', 'index.js')),
    'claude-code': ('@agentclientprotocol/claude-agent-acp', '0.114.0', ('dist', 'index.js')),
}
_PACKAGES = {package: version for package, version, _entry in ADAPTERS.values()}
_INSTALL_SECONDS = 900
_HEALTH_SECONDS = 60
#: How often a wait for another install looks at the Work's Stop and deadline.
_LOCK_POLL_SECONDS = 0.2
_INSTALL_MANIFEST = '.still-install.json'
_INSTALL_LOCK = threading.Lock()
#: Installs whose file digests matched their manifest in this process.
_VERIFIED = set()


class AdapterUnavailable(RuntimeError):
    """The pinned adapters could not be provided; ``code`` says why.  Nothing was run."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def agent(engine_id):
    """The ``(name, version)`` the engine's pinned adapter reports in ``initialize``."""
    package, version, _entry = ADAPTERS[engine_id]
    return package, version


def runtime_digest(source=SOURCE):
    digest = hashlib.sha256()
    for name in RUNTIME_FILES:
        digest.update(name.encode() + b'\0' + (source / name).read_bytes() + b'\0')
    return digest.hexdigest()


def check_source(source=SOURCE):
    """The shipped lockfile matches its pinned digest, the pinned adapters and registry integrity pins."""
    try:
        data = (source / 'package-lock.json').read_bytes()
        packages = json.loads(data)['packages']
        manifest = json.loads((source / 'package.json').read_bytes())
        if (hashlib.sha256(data).hexdigest() == LOCK_SHA256
                and manifest['dependencies'] == _PACKAGES
                and all(packages[f'node_modules/{name}']['version'] == version for name, version in _PACKAGES.items())
                and all(entry['integrity'].startswith('sha512-')
                        and entry['resolved'].startswith('https://registry.npmjs.org/')
                        and not entry.get('hasInstallScript')
                        for name, entry in packages.items() if name)):
            return
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    raise AdapterUnavailable('The ACP adapter source failed its integrity check. Nothing ran.', 'integrity_mismatch')


def _sha256(path):
    with path.open('rb') as binary:
        return hashlib.file_digest(binary, 'sha256').hexdigest()


def _versions_match(target):
    try:
        return all(json.loads((target / 'node_modules' / name / 'package.json').read_bytes())['version'] == version
                   for name, version in _PACKAGES.items())
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _regular_files(target):
    def raise_walk_error(error):
        raise error

    if not stat.S_ISDIR(target.lstat().st_mode):
        raise AdapterUnavailable('The ACP adapter install is not a regular directory.', 'integrity_mismatch')
    for directory, dirs, names in target.walk(on_error=raise_walk_error):
        for name in dirs + names:
            path = directory / name
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                yield path
            elif not stat.S_ISDIR(mode):
                raise AdapterUnavailable('The ACP adapter install contains a symlink or special file.',
                                         'integrity_mismatch')


def _installed_hashes(target):
    return {path.relative_to(target).as_posix(): _sha256(path)
            for path in _regular_files(target) if path != target / _INSTALL_MANIFEST}


def verify_installed(target, source=SOURCE):
    """Whether ``target`` is the published install of ``source``, every file as recorded (once per process)."""
    if target in _VERIFIED:
        return True
    try:
        manifest = json.loads((target / _INSTALL_MANIFEST).read_bytes())
        intact = (all((target / name).read_bytes() == (source / name).read_bytes() for name in RUNTIME_FILES)
                  and _versions_match(target) and manifest['files'] == _installed_hashes(target))
    except (AdapterUnavailable, OSError, ValueError, TypeError, KeyError):
        return False
    if intact:
        _VERIFIED.add(target)
    return intact


def entry(target, engine_id):
    package, _version, path = ADAPTERS[engine_id]
    return target / 'node_modules' / package / Path(*path)


def _left(cap, deadline, interrupted=None):
    """Seconds an install step may take: ``cap``, or less when the Work's ``deadline`` (monotonic) is nearer.

    A Work that was stopped (``interrupted()`` answers) or has no time left starts no further step.
    """
    if callable(interrupted) and interrupted():
        raise AdapterUnavailable('The Work was stopped while the ACP adapter was prepared. Nothing ran.', 'stopped')
    if deadline is None:
        return cap
    left = min(cap, deadline - time.monotonic())
    if left <= 0:
        raise AdapterUnavailable('No time was left to prepare the ACP adapter. Nothing ran.', 'deadline_exceeded')
    return left


def health_check(node, target, *, identify=None, deadline=None, interrupted=None):
    """Both adapters answer ``initialize`` with their pinned name and version, in an empty home."""
    from . import acp_client
    identify = identify or acp_client.identify
    with tempfile.TemporaryDirectory(dir=target) as home:
        env = {'HOME': home, 'PATH': f'{Path(node).parent}:/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'CODEX_HOME': home}
        for engine_id in ADAPTERS:
            try:
                reported = identify(str(node), (str(entry(target, engine_id)),), cwd=home, env=env,
                                    timeout=_left(_HEALTH_SECONDS, deadline, interrupted),
                                    **({'stopped': interrupted} if callable(interrupted) else {}))
            except acp_client.AcpError as error:
                if error.code == 'stopped':
                    raise AdapterUnavailable('The Work was stopped while the ACP adapter was checked. Nothing ran.',
                                             'stopped') from None
                raise AdapterUnavailable(f'The {engine_id} ACP adapter did not start ({error.code}). It was not enabled.',
                                         'health_check_failed') from None
            if tuple(reported) != agent(engine_id):
                raise AdapterUnavailable(f'The {engine_id} ACP adapter reported another identity. It was not enabled.',
                                         'health_check_failed')


def _lock(deadline, interrupted):
    """Take the install lock, waiting at most until the deadline and never past the Work's Stop."""
    while not _INSTALL_LOCK.acquire(timeout=_LOCK_POLL_SECONDS):
        _left(_INSTALL_SECONDS, deadline, interrupted)


def ensure_installed(tools, node, *, run=subprocess.run, check=health_check, source=SOURCE, deadline=None,
                     interrupted=None):
    """The verified install directory under ``tools``, installed and health-checked first when needed.

    ``deadline`` (monotonic) and ``interrupted`` (the Work's Stop) bound the wait for another install,
    ``npm ci`` and the health check, so a first install inside a Work ends with the Work.  ``npm ci``
    runs through ``bounded_execution.bounded_run``: in its own process group, which a Stop or the
    deadline ends whole, so no install process outlives the Work.
    """
    from .bounded_execution import EngineInterrupted, bounded_run
    check_source(source)
    tools = Path(tools)
    target = tools / f'acp-adapters-{runtime_digest(source)[:16]}'
    _lock(deadline, interrupted)
    try:
        if target.exists() and verify_installed(target, source):
            return target
        _VERIFIED.discard(target)
        staging = None
        try:
            if target.is_symlink() or target.is_file():
                target.unlink()
            elif target.exists():
                shutil.rmtree(target)
            npm = Path(node).parent / 'npm'
            if not npm.is_file():
                raise AdapterUnavailable('The pinned npm executable is unavailable. Nothing ran.', 'node_unavailable')
            tools.mkdir(parents=True, exist_ok=True, mode=0o700)
            staging = Path(tempfile.mkdtemp(dir=tools, prefix='.acp-adapters-'))
            for name in RUNTIME_FILES:
                shutil.copyfile(source / name, staging / name)
            check_source(staging)
            # Module imports only: no install script runs, no executable symlink is made, and npm's
            # transient home and cache stay out of the install.
            with tempfile.TemporaryDirectory(dir=staging) as npm_home:
                env = {'PATH': f'{npm.parent}:/usr/bin:/bin', 'HOME': npm_home, 'npm_config_update_notifier': 'false'}
                try:
                    done = bounded_run(run, [str(npm), 'ci', '--ignore-scripts', '--no-bin-links', '--omit=dev',
                                             '--no-audit', '--no-fund'],
                                       cwd=staging, env=env, timeout=_left(_INSTALL_SECONDS, deadline, interrupted),
                                       interrupted=(lambda: 'stopped' if interrupted() else None) if callable(interrupted) else None)
                except EngineInterrupted:
                    raise AdapterUnavailable('The Work was stopped while the ACP adapter was installed. Nothing ran.',
                                             'stopped') from None
            if done.returncode != 0 or not _versions_match(staging):
                raise AdapterUnavailable('The pinned ACP adapters could not be installed. Nothing ran.', 'install_failed')
            check(node, staging, deadline=deadline, interrupted=interrupted)
            files = _installed_hashes(staging)
            with (staging / _INSTALL_MANIFEST).open('x', encoding='utf-8') as manifest:
                json.dump({'files': files}, manifest, sort_keys=True)
            staging.rename(target)
            staging = None
            _VERIFIED.add(target)
        except (OSError, subprocess.SubprocessError) as error:
            raise AdapterUnavailable('The ACP adapters could not be installed. Nothing ran.', 'install_failed') from error
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
    finally:
        _INSTALL_LOCK.release()
    return target


def provide(store_root, engine_id, *, provide_node=node_runtime.ensure, install=ensure_installed, deadline=None,
            interrupted=None):
    """``(command, args)`` that start the engine's pinned adapter: Still's Node.js and the adapter's entry."""
    if engine_id not in ADAPTERS:
        raise AdapterUnavailable('No ACP adapter is pinned for this AI.', 'unsupported_engine')
    tools = Path(store_root) / 'tools'
    try:
        node = provide_node(tools)
    except (OSError, RuntimeError) as error:
        raise AdapterUnavailable('Node.js for the ACP adapter is unavailable. Nothing ran.', 'node_unavailable') from error
    target = install(tools, node, deadline=deadline, interrupted=interrupted)
    path = entry(target, engine_id)
    if not path.is_file():
        raise AdapterUnavailable('The ACP adapter entry is missing. Nothing ran.', 'integrity_mismatch')
    return str(node), (str(path),)


#: #1554: a Work never waits for a first install.  One background install at a time; after it fails,
#: the next is started no sooner than ``PREPARE_RETRY_SECONDS`` later (per data folder).
PREPARE_RETRY_SECONDS = 1800
_PREPARING = threading.Lock()
_PREPARE_FAILED = {}


def _target(tools, source=SOURCE):
    return Path(tools) / f'acp-adapters-{runtime_digest(source)[:16]}'


def ready(store_root, source=SOURCE):
    """Whether Still's Node.js and the verified adapters are already in ``store_root``; installs nothing."""
    tools = Path(store_root) / 'tools'
    target = _target(tools, source)
    return (not _PREPARING.locked() and node_runtime.installed(tools) is not None and target.is_dir()
            and verify_installed(target, source))


def prepare_in_background(store_root, *, install=None, clock=time.monotonic):
    """#1554: start installing the adapters off the Work, unless one runs or the last failed recently.

    The install is ``provide`` with its own caps (``_INSTALL_SECONDS``), not a Work's time.  Returns
    whether an install was started.
    """
    key = str(Path(store_root))
    failed = _PREPARE_FAILED.get(key)
    if failed is not None and clock() - failed < PREPARE_RETRY_SECONDS:
        return False
    if not _PREPARING.acquire(blocking=False):
        return False

    def run():
        try:
            (install or provide)(store_root, next(iter(ADAPTERS)))
            _PREPARE_FAILED.pop(key, None)
        except Exception:
            _PREPARE_FAILED[key] = clock()
        finally:
            _PREPARING.release()
    try:
        threading.Thread(target=run, name='agentos-acp-prepare', daemon=True).start()
    except Exception:
        _PREPARING.release()
        raise
    return True


def provide_prepared(store_root, engine_id, *, deadline=None, interrupted=None, prepare=None):
    """#1554: the Work-time provider: the installed adapter, or ``preparing`` with an install started.

    A turn whose adapter is not installed yet runs no install itself: it raises ``AdapterUnavailable``
    (nothing ran) so the turn takes the CLI path, and the install runs in the background.  #1566: the
    code is ``install_failed`` when the last background install for this data folder failed (a cause
    the owner is told), else ``preparing`` (a first install under way, which has no consequence).
    """
    if engine_id not in ADAPTERS:
        raise AdapterUnavailable('No ACP adapter is pinned for this AI.', 'unsupported_engine')
    if not ready(store_root):
        failed = str(Path(store_root)) in _PREPARE_FAILED
        (prepare or prepare_in_background)(store_root)
        if failed:
            raise AdapterUnavailable('The last ACP adapter install failed. Nothing ran.', 'install_failed')
        raise AdapterUnavailable('The ACP adapter is being installed. Nothing ran.', 'preparing')
    return provide(store_root, engine_id, deadline=deadline, interrupted=interrupted)
