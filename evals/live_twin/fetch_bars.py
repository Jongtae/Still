"""Fetch read-only KIS bars into the private twin data directory."""
import json
import ssl
import time
import urllib.parse
import urllib.request
from pathlib import Path

from tempfile import NamedTemporaryFile

from .config import data_dir, inside
from .profiles.kis import HOST

INDEXES = ['0001', '2001', '1001', '3003']


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def private_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as handle:
        staged = Path(handle.name)
    try:
        staged.write_text(json.dumps(value, ensure_ascii=False))
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def call(path, params, headers, method='GET', body=None):
    url = 'https://' + HOST + ':9443' + path + ('?' + urllib.parse.urlencode(params) if params else '')
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={'content-type': 'application/json; charset=utf-8', **headers})
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    with opener.open(request, timeout=20) as response:
        return json.loads(response.read())


def fetch(args):
    data_dir_path = data_dir(args.data)
    out_path = inside(data_dir_path, args.output)
    credentials = inside(data_dir_path, args.credentials)
    cache = inside(data_dir_path, 'bars/.kis_token.json')
    if out_path in (cache, credentials):
        raise ValueError('bars output must differ from credentials and token cache')
    if credentials.stat().st_mode & 0o077:
        raise ValueError('quotation credentials file must be private')
    values = json.loads(credentials.read_text())
    if cache.exists():
        cache.chmod(0o600)
    token = json.loads(cache.read_text()) if cache.exists() else None
    if not token or token.get('_at', 0) < time.time() - 6 * 3600:
        response = call('/oauth2/tokenP', None, {}, 'POST', {'grant_type': 'client_credentials',
                                                           'appkey': values['APP_KEY'], 'appsecret': values['APP_SECRET']})
        token = {'access_token': response['access_token'], '_at': time.time()}
        private_json(cache, token)
    auth = {'authorization': 'Bearer ' + token['access_token'], 'appkey': values['APP_KEY'],
            'appsecret': values['APP_SECRET'], 'custtype': 'P'}
    del values
    out = {'fetched_at': time.time(), 'stock': {}, 'index': {}, 'errors': []}

    def pace():
        time.sleep(0.12)  # stay under the API's per-second limit

    for symbol in args.symbols:
        bars = {}
        for day in (value.replace('-', '') for value in args.days):
            hour = '200000' if args.market != 'J' else '153000'
            for _page in range(12):
                try:
                    data = call('/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice',
                                {'FID_COND_MRKT_DIV_CODE': args.market, 'FID_INPUT_ISCD': symbol,
                                 'FID_INPUT_HOUR_1': hour, 'FID_INPUT_DATE_1': day, 'FID_PW_DATA_INCU_YN': 'N',
                                 'FID_FAKE_TICK_INCU_YN': ''}, {**auth, 'tr_id': 'FHKST03010230'})
                except Exception as exc:  # noqa: BLE001
                    out['errors'].append(type(exc).__name__)
                    break
                pace()
                rows = [r for r in data.get('output2') or [] if r.get('stck_bsop_date') == day]
                if data.get('rt_cd') != '0' or not rows:
                    if data.get('rt_cd') != '0':
                        out['errors'].append('quotation_refused')
                    break
                for row in rows:
                    bars[row['stck_bsop_date'] + row['stck_cntg_hour']] = row
                last = min(r['stck_cntg_hour'] for r in rows)
                if last <= '080000':
                    break
                t = time.strptime(last, '%H%M%S')
                hour = time.strftime('%H%M%S', time.gmtime(t.tm_hour * 3600 + t.tm_min * 60 - 60))
        out['stock'][symbol] = [bars[k] for k in sorted(bars)]

    for code in (INDEXES if args.market == 'J' else ()):
        try:
            data = call('/uapi/domestic-stock/v1/quotations/inquire-time-indexchartprice',
                        {'FID_COND_MRKT_DIV_CODE': 'U', 'FID_INPUT_ISCD': code, 'FID_INPUT_HOUR_1': '60',
                         'FID_PW_DATA_INCU_YN': 'Y', 'FID_ETC_CLS_CODE': '0'}, {**auth, 'tr_id': 'FHKUP03500200'})
            out['index'][code] = data

        except Exception as exc:  # noqa: BLE001
            out['errors'].append(type(exc).__name__)
        pace()
    private_json(out_path, out)
    print(json.dumps({'stock_series': len(out['stock']), 'index_series': len(out['index']),
                      'errors': len(out['errors'])}))
    return 2 if out['errors'] else 0


def run(args):
    try:
        return fetch(args)
    except Exception:  # A transport, parsing or credential error can contain remote data.
        raise SystemExit('fetch-bars failed while loading credentials or requesting quotations') from None


def configure(parser):
    parser.add_argument('--credentials', type=Path, default=Path('bars/credentials.json'))
    parser.add_argument('--output', type=Path, default=Path('bars/real_bars.json'))
    parser.add_argument('--days', nargs='+', required=True)
    parser.add_argument('--symbols', nargs='+', required=True)
    parser.add_argument('--market', choices=('J', 'NX'), default='J')
    parser.set_defaults(run=run)
