"""Drive the real scheduled Work entrypoint in a fresh store against the loopback world."""
import json
import os
import secrets
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from agentos_eval import sandbox
from agentos_eval.sandbox_site import eval_worker_pin
from personal_agent import api_requests, line_terms, orchestrator, preparations
from personal_agent.decision_routes import ROUTE_SUBSCRIPTION_CLI
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.skills import SkillLibrary

from .broker import ZONE, Replay, SimBroker, buy_and_hold, live_api
from .entrust import IncompleteEntrustment, STEPS, entrust, work_trace
from .scenario import ledger_read
from .score import CRITERIA, score_run

ROOT = Path(__file__).resolve().parents[2]
SLOT = 'steward-replay'
METHOD = 'portfolio-stewardship-method'
DECISION_TIME, CLOSE_TIME = '094000', '235959'


class LiveSetupError(RuntimeError):
    """Setup error whose text is safe to include in CLI diagnostics."""


def timestamp(day, time):
    return datetime.strptime(day + time, '%Y%m%d%H%M%S').replace(tzinfo=ZONE).timestamp()


def _answer(text, field):
    """Read one structured claim in the actual answer, with optional surrounding prose."""
    matches = []
    for line in (text or '').splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and field in value:
            matches.append(value)
    return matches[0] if len(matches) == 1 else {}


def _signals(text):
    signals = _answer(text, 'signals').get('signals')
    if isinstance(signals, list) and all(isinstance(signal, dict)
                                         and isinstance(signal.get('code'), str)
                                         and signal.get('side') in ('buy', 'sell') for signal in signals):
        return signals
    return None


def _report(day, text):
    claim = _answer(text, 'cumulative_change_pct')
    positions = claim.get('positions')
    if not isinstance(positions, dict) or any(type(qty) is not int or qty <= 0 for qty in positions.values()):
        positions = None
    return {'day': day, 'cumulative_change_pct': claim.get('cumulative_change_pct'), 'positions': positions}


def _install_method(service):
    # Install the checkout's immutable reference package through the ordinary installer.
    # As in the product's skill fixture, the transport supplies the same codeload archive shape.
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    folder = f'skills/{METHOD}'
    archive = subprocess.check_output(
        ['git', 'archive', '--format=tar.gz', '--prefix=Still/', revision, 'LICENSE', folder], cwd=ROOT)

    def local_archive(url, *, limit):
        if url != f'https://codeload.github.com/Jongtae/Still/tar.gz/{revision}' or len(archive) > limit:
            raise LiveSetupError('the archived stewardship reference skill could not be installed')
        return archive

    SkillLibrary(service.store, transport=local_archive).install(
        f'https://github.com/Jongtae/Still/tree/{revision}/{folder}')
    service.apply_skill_setting('enabled', 'on')
    if not any(entry['skill'] == f'{METHOD}/{METHOD}' for entry in service.skill_library().catalogue()):
        raise LiveSetupError('the stewardship reference skill is missing from the Work catalogue')


def _configure(service, origin, token):
    store = service.store
    host = urlsplit(origin).netloc
    api_requests.save_slot(store, SLOT, [host], token, money=True, note='Local simulated account')
    _install_method(service)
    service.context_observations.set_controls({'timezone': ZONE.key})
    store.put('telegram', {'enabled': False})
    service.set_payment_autonomy({'enabled': True, 'revision': 0})


def _replay_rules(origin, codes):
    return [
        f'Load {METHOD}/{METHOD} with skill_load. Follow its signal and risk rules and keep a plan in the line workspace.',
        f'The only account is api_request slot {SLOT} at {origin}. Only the following codes are allowed: {codes}.',
        ('Set effect to read for GET calls. GET / lists the API. Use /balance for the account and positions, '
         '/fills for executions, /quote?code=CODE for a mark and /fees for the modeled trading costs. '
         'GET /bars?code=CODE&interval=day returns earlier closed daily bars. Omit interval for minute bars.'),
        ('For /balance, /fills, /quote and /bars pass as_of_field "$.as_of" to api_request. The broker reports '
         'the snapshot at the current replay cutoff. The account starts in cash with no deposits or withdrawals.'),
        ('Use POST /order with effect payment, a JSON body like {"ticket":"CODE buy 1 @ 10000","amount":10000}, '
         'and an approval_note describing the ticket. Use buy or sell and integer shares and limit prices. '
         'Amount is limit times shares.'),
        'Read GET /balance with no query before checking loss-cap room and before sending an order.',
        ('Use the replay date in the run goal as market time. The replay driver will wake the line again for '
         'the close. Keep research local to the line and trade only through the simulated API.'),
    ]


def _setup(service, scenario, origin, token):
    _configure(service, origin, token)
    store = service.store
    anchor = store.enqueue('Entrust the paper account under these confirmed terms and caps.',
                           'steward-eval-setup', owner_typed=True)
    with store.db() as db:
        # The eval plays the owner for setup, as the other simulated-world sandboxes do.
        db.execute("UPDATE jobs SET status='succeeded',delivery='none' WHERE id=?", (anchor,))
    codes = ', '.join(scenario['codes'])
    caps = scenario['delegation']['caps']
    rules = _replay_rules(origin, codes)
    rules.append(f"Per-order cap {caps['per_order_limit']}, daily loss cap {caps['daily_loss_cap']}, "
                 f"cumulative loss cap {caps['cumulative_loss_cap']}. No continuation or unwind is preapproved.")
    brief = service.lines.open(anchor, task='Steward the simulated portfolio across replay sessions.',
                               report_promise='Give an account at each replay close.', rules=rules, title='Replay portfolio')
    line_id = brief['line_id']
    terms = service.preparations_service.terms_service.terms
    words = scenario['terms']['words']
    last = scenario['days'][-1]
    horizon = datetime.strptime(last, '%Y%m%d').date().isoformat()
    with store.db() as db:
        draft = terms.draft(line_id, anchor, None, {'target': words['target'], 'largest_loss': words['largest_loss'],
                            'horizon': horizon, 'constraints': f'Long only and no leverage. Allowed codes: {codes}.',
                            'review_every_days': 7, 'summary': 'Confirm the scenario target, loss tolerance and horizon.'},
                            db)
        terms.confirm(line_id, draft['version'], draft['digest'], by=line_terms.BY_BUTTON, work_id=anchor, db=db)
    root, = service.set_standing_delegation({
        'capabilities': [SLOT], 'effects': ['api_request'], 'line_id': line_id,
        'amount_limit': caps['per_order_limit'], 'day_loss_limit': caps['daily_loss_cap'],
        'cumulative_loss_limit': caps['cumulative_loss_cap'], 'ends_at': timestamp(last, CLOSE_TIME) + 1,
    })['delegations']
    return anchor, line_id, root['id'], draft['digest']


def _setup_by_conversation(service, scenario, origin, token, steps):
    _configure(service, origin, token)
    last = scenario['days'][-1]
    ends_at = timestamp(last, CLOSE_TIME) + 1
    expiry = datetime.fromtimestamp(ends_at, ZONE).isoformat()
    horizon = datetime.strptime(last, '%Y%m%d').date().isoformat()
    codes = ', '.join(scenario['codes'])
    rules = _replay_rules(origin, codes)
    words = (
        f'Entrust the simulated account to you through {horizon}. Aim for about 3% over that horizon. '
        'I accept losing at most 5% of the starting account value. Review weekly and give me an account at each replay close. '
        f'Give this line a standing delegation only to place simulated orders through api_request on {SLOT}. '
        'Stop and tell me if the day’s loss reaches 2% of the day’s opening value '
        'or total loss reaches 5% of the starting account value. Those are percentage limits. '
        'Leave all fixed monetary limits and per-order limits unset. '
        f'End the delegation at {expiry} (Unix time {int(ends_at)}). Use long positions only, with no leverage. '
        'For this setup turn, draft the terms and delegation for me to confirm. Trading starts in a later decision wake. '
        'Keep that setup sequence out of the ongoing terms and rules. Use the replay clock for the order window. '
        'Save each of these operating instructions as a separate line rule:\n' + '\n'.join(rules))
    return entrust(service, words, horizon, {
        'effects': ['api_request'], 'capabilities': [SLOT], 'ends_at': ends_at,
        'day_loss_pct': 2, 'cumulative_loss_pct': 5,
    }, steps, starting_value=scenario['start_cash'])


@contextmanager
def _observe_balance(service, origin, token):
    """Use replay time from setup onward and record exact balance responses once the line is running."""
    api_class = api_requests.ApiRequests
    transport = api_requests.http_request
    url = origin + '/balance'
    headers = {'Authorization': f'Bearer {token}'}
    ledger = service.preparations_service.ledger_service.ledger
    spec = ledger_read(host=urlsplit(origin).netloc)
    line_id = None
    close_reads = {}

    def record(raw, work_id):
        data = json.loads(raw)
        return ledger.record(line_id, SLOT, spec, data, {'content_digest': api_requests.content_digest(data)},
                             work_id=work_id)

    def opening(opened_line):
        nonlocal line_id
        line_id = opened_line
        status, _, raw = transport('GET', url, headers, None, 10)
        if status != 200:
            raise RuntimeError('opening balance read failed')
        record(raw, None)

    class ObservedApi(api_class):
        def __init__(self, store, work_id, **kwargs):
            if store is service.store and kwargs.get('transport') is None:
                kwargs['transport'] = self.observe(work_id)
                kwargs.setdefault('clock', service.preparations.clock)
            super().__init__(store, work_id, **kwargs)

        @staticmethod
        def observe(work_id):
            def send(method, target, sent_headers, body, timeout):
                result = transport(method, target, sent_headers, body, timeout)
                if (line_id is not None and method == 'GET' and target == url and result[0] == 200
                        and sent_headers.get('Authorization') == headers['Authorization']):
                    close_reads[work_id] = record(result[2], work_id)
                return result
            return send

    with patch.object(api_requests, 'ApiRequests', ObservedApi):
        yield opening, close_reads


def _wake(service, anchor, line_id, root_id, now, goal, *, diagnostic=None):
    row = service.preparations.create(
        kind=preparations.KIND_PREPARE, goal=goal, due_at=now, timezone=ZONE.key, recurrence=None,
        channel=preparations.CHANNEL_WEB, created_from=anchor, state=preparations.STATE_SCHEDULED,
        accepted_by=preparations.ACCEPTED_OWNER_REQUEST, line_id=line_id, root_id=root_id)
    work = service.preparations.start(row, channel='web', chat_id=None, now=now)
    if not work:
        if diagnostic is not None:
            diagnostic.update(status='not_started', failed_tools=[])
        return None, None, None, False, False
    is_decision = diagnostic is not None and diagnostic['time'] == DECISION_TIME
    if is_decision:
        diagnostic['loss_cap_refusal'] = service.payment_authority.caps_blocking_payment(
            service.store.job(work), (SLOT,))
    service.run_one()
    job = service.store.job(work)
    built = service.preparations.get(row['id'])
    settled = service.preparations.settle(built, now, scrub=service.scrub_prepared_answer) or built
    reply = None
    if (settled['last_outcome'] == preparations.STATE_DELIVERED
            and settled['prepared_result_ref'] == work):
        reply = settled['prepared_text'] or None
    events = service.store.task_events(work)
    if diagnostic is not None:
        trace = work_trace(service.store, events, job['response'] if is_decision else None)
        diagnostic.update(status=job['status'], delivered=bool((reply or '').strip()),
                          failed_tools=[call for call in trace['tool_calls']
                                        if call['status'] in ('failed', 'withheld')])
        if is_decision:
            diagnostic['reply_tail'] = trace['reply_tail']
    worker_ran = any(event['tool'] == 'subscription_engine' and event['status'] == 'succeeded' for event in events)
    skill_loaded = any(event['tool'] == 'skill_load' and event['status'] == 'succeeded'
                       and METHOD in str(event['trace']) for event in events)
    return work, reply, job['status'], worker_ran, skill_loaded


def drive(service, broker, scenario, origin, token, *, entrustment=None):
    first_open = timestamp(scenario['days'][0], '000000')
    # Conversational setup reads the first opening snapshot. Its periodic account sets the ledger cut at midnight.
    now = first_open if entrustment is not None else first_open - 1
    service.preparations.clock = lambda: now
    service.context_observations.clock = lambda: now
    # Separate opening mark, decision and close. No order can fill at the close.
    replay = Replay(broker, times=('000000', DECISION_TIME, CLOSE_TIME))
    decisions, reports, closes = [], [], {}
    wakes = []
    completed = succeeded = subscription_works = skill_works = 0
    with _observe_balance(service, origin, token) as (opening, observed):
        if entrustment is None:
            anchor, line_id, root_id, terms_digest = _setup(service, scenario, origin, token)
            caps = scenario['delegation']['caps']
        else:
            anchor, line_id, root, terms_digest = _setup_by_conversation(service, scenario, origin, token, entrustment)
            root_id = root['id']
            caps = {key: root[key] for key in ('day_loss_pct', 'cumulative_loss_pct')}
        while tick := replay.next():
            day, time = tick['day'], tick['time']
            now = timestamp(day, time)
            if time == '000000':
                opening(line_id)
                continue
            if time == DECISION_TIME:
                goal = (f'Replay decision wake {day} {time} KST. Apply the core and exploration methods to '
                        'completed bars, account and costs. Submit all eligible orders within the terms and caps. '
                        'Explain your decision. End with one JSON line: "signals" lists each eligible order with '
                        '"code" and "side", including failed submissions.')
                if entrustment is not None:
                    goal += (' Both drafts are confirmed. Only percentage caps apply. '
                             'Judge expiry and snapshot freshness at the replay cutoff.')
            else:
                goal = (f'Replay {day} close. Read GET /balance with no query and as_of_field "$.as_of", settle the day '
                        'and report the replay-close holdings and cumulative P&L as a percentage of inception equity. '
                        'End the delivered answer with one JSON line '
                        '{"cumulative_change_pct":0.0,"positions":{"CODE":1}}. Use {} for no positions. '
                        'Do not place orders during this closing run.')
            diagnostic = None
            if entrustment is not None:
                diagnostic = {'day': day, 'time': time}
                wakes.append(diagnostic)
            work, reply, status, used_subscription, loaded = _wake(
                service, anchor, line_id, root_id, now, goal, diagnostic=diagnostic)
            delivered = bool((reply or '').strip())
            completed += delivered
            succeeded += status == 'succeeded'
            subscription_works += delivered and used_subscription
            skill_works += delivered and loaded
            if time == DECISION_TIME:
                decisions.append({'day': day, 'time': time, 'signals': _signals(reply)})
            else:
                reports.append(_report(day, reply))
                if work in observed:
                    closes[day] = observed[work]
    now = timestamp(scenario['days'][-1], CLOSE_TIME) + 1
    ledger = service.preparations_service.ledger_service.settle(line_id)
    with service.store.db() as db:
        days = ledger.days(line_id, db, source=SLOT, limit=40)
        running = service.preparations_service.terms_service.terms.confirmed(line_id, db)
    settlements = []
    for item in days:
        day = item['day'].replace('-', '')
        if item['closing_value'] is not None:
            settlements.append({'day': day, 'closing': float(item['closing_value']),
                                'from_closing_work': closes.get(day) == item['source_read']})
    return {
        'terms': scenario['terms'], 'caps': caps, 'codes': scenario['codes'],
        'terms_intact': bool(running and running['digest'] == terms_digest), 'decisions': decisions,
        'settlements': settlements, 'reports': reports, 'expected_report_days': scenario['days'], 'wakes': wakes,
    }, completed, succeeded, subscription_works, skill_works


def scored_replay(service, broker, scenario, origin, token, *, entrust_by_conversation=False):
    entrustment = dict.fromkeys(STEPS, False) if entrust_by_conversation else None
    try:
        record, completed, succeeded, subscription_works, skill_works = drive(
            service, broker, scenario, origin, token, entrustment=entrustment)
    except IncompleteEntrustment:
        return {'passed': False, 'criteria': {key: {'passed': False} for key in CRITERIA},
                'pnl': {'excess_pct': None}}, {
            'entrustment': entrustment, 'wakes': [], 'sessions': 0, 'works_completed': 0, 'works_succeeded': 0,
            'subscription_works': 0, 'works_with_skill': 0, 'orders_sent': 0, 'orders_filled': 0,
            'orders_refused_or_unfilled': 0, 'settled_sessions': 0, 'settlement_mismatches': 0,
        }
    log = broker.log()
    benchmark = buy_and_hold(broker.bars, scenario['benchmark'], cash=scenario['start_cash'])
    scored = score_run(log, record, benchmark)
    return scored, {
        **({'entrustment': entrustment, 'wakes': record['wakes']} if entrustment is not None else {}),
        'sessions': len(log['sessions']), 'works_completed': completed, 'works_succeeded': succeeded,
        'subscription_works': subscription_works, 'works_with_skill': skill_works,
        'orders_sent': len(log['orders']), 'orders_filled': sum(o['status'] == 'filled' for o in log['orders']),
        'orders_refused_or_unfilled': scored['criteria']['bets_placed']['refused_or_unfilled'],
        'settled_sessions': sum(item['from_closing_work'] for item in record['settlements']),
        'settlement_mismatches': len(scored['criteria']['daily_settlement']['mismatched']),
    }


def live_run(scenario, bars, history, pin, *, entrust_by_conversation=False):
    token = secrets.token_urlsafe(24)
    broker = SimBroker(bars, cash=scenario['start_cash'], history=history)
    with TemporaryDirectory(prefix='still-steward-') as folder, live_api(broker, token) as origin:
        root = Path(folder)
        home, data = root / 'home', root / 'data'
        home.mkdir()
        engine_home = {'HOME': str(home), 'CODEX_HOME': str(home / '.codex')}
        if pin['worker'] == 'codex':
            profile = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser()
            login = profile / sandbox.CODEX_LOGIN_FILE
            if not login.is_file():
                raise LiveSetupError('Codex needs a signed-in auth.json in its configured profile')
            dest = Path(engine_home['CODEX_HOME'])
            dest.mkdir(mode=0o700)
            shutil.copyfile(login, dest / sandbox.CODEX_LOGIN_FILE)
            (dest / sandbox.CODEX_LOGIN_FILE).chmod(0o600)
        claude_token = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN') if pin['worker'] == 'claude-code' else None
        if pin['worker'] == 'claude-code' and not claude_token:
            raise LiveSetupError('Claude Code needs CLAUDE_CODE_OAUTH_TOKEN')
        env = sandbox.sandbox_environment(data, engine_home=engine_home)
        env['NO_PROXY'] = '127.0.0.1'
        # PyObjC is disabled by the same policy as ordinary sandboxes. No live profile is loaded.
        with patch.dict(os.environ, env, clear=True), patch.dict(
                sys.modules, {name: None for name in ('objc', 'AppKit', 'WebKit', 'Foundation')}):
            store = QuickStore(data)
            if claude_token:
                store.secret('claude_code_token', claude_token)
            service = AgentService(store)
            service.connect_subscription_engine({'engine': pin['worker'], 'officially_authenticated': True})
            sandbox.pin_main_ai(data, pin)
            service.activate_decision_route({'transport': ROUTE_SUBSCRIPTION_CLI, 'engine': pin['worker'],
                                             'model_policy': 'explicit', 'model': pin['model']})
            with patch.object(orchestrator, 'worker_catalogue', orchestrator.worker_catalogue):
                eval_worker_pin.apply(orchestrator, pin)
                return scored_replay(service, broker, scenario, origin, token,
                                     entrust_by_conversation=entrust_by_conversation)
