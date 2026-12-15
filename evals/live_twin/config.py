"""Private paths and the recorded-day manifest."""
from datetime import date, datetime
import json
import os
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[1]
KST = ZoneInfo('Asia/Seoul')
WINDOW = 25 * 60
LIVE_STORE = Path('~/.local/share/agentos').expanduser().resolve()


def add_data_option(parser, *, default=None):
    parser.add_argument('--data', type=Path, default=default, help='Private live twin data directory')


def private_dir(path):
    path = Path(path).expanduser().resolve()
    if path == LIVE_STORE or LIVE_STORE in path.parents or path in LIVE_STORE.parents:
        raise ValueError('choose a dedicated directory outside the live Still store')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid():
        raise ValueError('live twin directory must be owned by the current user')
    path.chmod(0o700)
    return path


def data_dir(value=None):
    path = Path(value or os.environ.get('STILL_TWIN_DATA') or '~/.still-twin').expanduser().resolve()
    if path == CHECKOUT or CHECKOUT in path.parents:
        raise ValueError('keep private live twin data outside the checkout')
    return private_dir(path)


def inside(root, value):
    path = (root / value).expanduser().resolve()
    if root not in path.parents:
        raise ValueError('path must be inside the private live twin data directory')
    return path


def runtime_dir():
    path = Path(os.environ.get('STILL_TWIN_RT') or '/private/tmp/still-twin-rt').expanduser().resolve()
    home = Path.home().resolve()
    temporary = Path('/tmp').resolve()
    scratch = path.is_relative_to(temporary) and any(
        part.startswith('claude') for part in path.relative_to(temporary).parts)
    if path == home or home in path.parents or path == temporary or scratch:
        raise ValueError('twin runtime must be outside home and /tmp/claude*')
    return private_dir(path)


def load_day(data, day):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('day must be YYYY-MM-DD')
    manifest = json.loads(inside(data, f'days/{day}.json').read_text())
    if manifest.get('version') != 1:
        raise ValueError('unsupported live twin manifest version')
    for bar in manifest.get('bars', []):
        inside(data, bar['file'])
    for change in manifest.get('operations', []):
        kst(day, change['at'])
        if change['op'] != 'cancel_all_scheduled':
            raise ValueError('unknown recorded Settings operation')
    return manifest


def readonly(path, *, capture=False):
    # Read-only SQLite cannot create a WAL index; a store with no pending WAL is opened immutable.
    # A capture never changes; a twin store still running keeps a -wal file and is opened normally.
    path = Path(path).resolve()
    still = capture or not Path(f'{path}-wal').exists()
    query = '?mode=ro&immutable=1' if still else '?mode=ro'
    return sqlite3.connect(path.as_uri() + query, uri=True, timeout=2)


def kst(day, clock):
    return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=KST).timestamp()


def short_time(stamp):
    return datetime.fromtimestamp(stamp, KST).strftime('%H:%M:%S')
