"""Small CLI around the Inspect task: seed snapshots, sweeps, reports and the judge budget.

    python -m agentos_eval snapshot --from ~/.local/share/agentos --name owner
    python -m agentos_eval scenarios
    python -m agentos_eval sweep --seed owner --worker codex --instances 3 --epochs 3
    python -m agentos_eval sweep --world appworld --scenarios world-appworld-pay-approved
    python -m agentos_eval report --log <eval log>
    python -m agentos_eval budget
    python -m agentos_eval blockers --store <data folder or quickstart.db>
    python -m agentos_eval revise arm --current --target <src file> -- <sweep args>
    python -m agentos_eval revise propose --target <src file> --baseline <arm record>
        --cause-kind <kind> --cause-source <id> --cause-file <file> --proposer <model>
    python -m agentos_eval revise compare --baseline <arm> --candidate <label>=<arm> --equal-retries <arm>
    python -m agentos_eval revise loop --target <src file> --scenarios <dev ids> --rounds 3 --epochs 3
        --max-worker-runs <n> --proposer <model> --out <folder> -- <sweep args>
    python -m agentos_eval revise final --loop <folder>/loop.json --scenarios <held-out ids> --epochs 3

Run from the ``evals`` folder (or with it on ``PYTHONPATH``).  ``sweep`` and
``report`` need the eval extra (``evals/requirements.txt``); a ``--world``
sweep needs no Inspect or judge, only the world's own package. Coverage
validation uses the optional schema-validation extra; the rest is standard library.
"""
import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from importlib import metadata
from pathlib import Path

from . import scenarios as scenario_module
from .budget import JudgeBudget
from .env_check import pin_mismatches
from .paths import LIVE_DATA, REPO, eval_home
from .report import content_digest, file_digest, folder_digest, records_from_samples, world_records, write_report
from .sandbox import WORLD_WORKER, run_id, snapshot_seed, worker_pin

#: Where a judge key may come from at run time (never stored by this tool).
KEY_ENV = {'openai': 'OPENAI_API_KEY', 'anthropic': 'ANTHROPIC_API_KEY', 'google': 'GOOGLE_API_KEY'}
KEYCHAIN_SERVICE = 'agentos-evals'
REQUIREMENTS_PATH = Path(__file__).resolve().parents[1] / 'requirements.txt'

# #868: fresh qualification took ~410 s on 2026-11-15; allow about 2× margin
# for a loaded machine and concurrent slots.
JUDGMENT_TIMEOUT = 900


def keychain_secret(account, service=KEYCHAIN_SERVICE, runner=subprocess.run):
    """Read one generic password from the login Keychain; '' when absent.  Never logged."""
    try:
        done = runner(['/usr/bin/security', 'find-generic-password', '-s', service, '-a', account, '-w'],
                      capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return done.stdout.strip() if done.returncode == 0 else ''


def ensure_judge_key(judge, environ=None, keychain=keychain_secret):
    """Make the judge provider's key available to this process only; returns where it came from."""
    environ = os.environ if environ is None else environ
    if not judge or judge == 'none':
        return 'none'
    provider = judge.split('/', 1)[0]
    name = KEY_ENV.get(provider)
    if not name:
        return 'provider-default'
    if environ.get(name):
        return 'environment'
    value = keychain(provider)
    if value:
        environ[name] = value
        return 'keychain'
    raise SystemExit(f'No judge key: set {name} or store it with '
                     f'`security add-generic-password -s {KEYCHAIN_SERVICE} -a {provider} -w` '
                     f'(or pass --judge none for checks only).')


def selected_judge(value='', environ=None):
    environ = os.environ if environ is None else environ
    return (value or environ.get('AGENTOS_EVAL_JUDGE_MODEL') or 'none').strip() or 'none'


def task_judge_settings(judge='', judge_notice=True):
    """Inspect task wiring without importing Inspect or loading credentials."""
    judge = selected_judge(judge)
    cli_judge = judge.startswith('subscription-cli:')
    scorer_judge = 'none' if judge == 'none' else judge if cli_judge else 'grader'
    model_roles = None if judge == 'none' or cli_judge else {'grader': judge}
    announce = str(judge_notice).lower() not in ('0', 'false', 'no')
    return judge, scorer_judge, model_roles, announce


def judge_notice(judge, key_loader=None):
    """Resolve credentials only after opt-in, and disclose the effective budget once."""
    if judge.startswith('subscription-cli:'):
        # #1036: the owner's subscription CLI judges; no API key is read and no USD is spent.
        print(f"Eval judge: {judge}; subscription CLI, no API key, no USD; "
              f"call cap: {os.environ.get('AGENTOS_EVAL_JUDGE_MAX_CALLS') or 400}.")
        return 'subscription-cli'
    if judge == 'none':
        print('Checks only; eval judge is off. Enable with --judge <model> or AGENTOS_EVAL_JUDGE_MODEL=<model>.')
        return 'none'
    source = (key_loader or ensure_judge_key)(judge)
    budget = JudgeBudget.from_environ(eval_home() / 'judge-budget.json')
    placeholders = [name for name in ('IN', 'OUT') if f'AGENTOS_EVAL_JUDGE_PRICE_{name}' not in os.environ]
    suffix = f"; placeholder default prices: {', '.join(placeholders)} (2/8 USD per million)" if placeholders else ''
    print(f"Eval judge: {judge}; key source: {'Keychain' if source == 'keychain' else source}; "
          f"daily cap: USD {budget.cap:g}; prices per million tokens: input USD {budget.price_in:g}, "
          f"output USD {budget.price_out:g}{suffix}.")
    return source


def judge_totals_line(judge, records):
    from .budget import judge_totals
    if judge == 'none':
        print('Eval judge totals: off (checks only).')
        return
    totals = judge_totals(records)
    print(f"Eval judge totals: {judge}; calls: {totals['calls']}; input tokens: {totals['input_tokens']} "
          f"(uncached {totals['input_tokens_uncached']}, cache write {totals['input_tokens_cache_write']}, "
          f"cache read {totals['input_tokens_cache_read']}); "
          f"output tokens: {totals['output_tokens']}; settled USD: {totals['usd']}.")


def worker_api_totals_line(records):
    """#545: what the API-key Claude Code worker spent in this sweep (nothing printed when unused)."""
    rows = [row['worker_api'] for row in records if isinstance(row.get('worker_api'), dict)]
    if not rows:
        return None
    totals = {'launches': sum(r.get('launches', 0) for r in rows), 'settled': sum(r.get('settled', 0) for r in rows),
              'refused': sum(r.get('refused', 0) for r in rows),
              'usd': round(sum(float(r.get('usd') or 0) for r in rows), 6)}
    models = sorted({name for r in rows for name in (r.get('models') or {})})
    print(f"Claude Code worker (API key) totals: launches: {totals['launches']} (cost reported for "
          f"{totals['settled']}); refused by the cap: {totals['refused']}; USD {totals['usd']}; "
          f"models: {', '.join(models) or 'none reported'}.")
    return totals


def resolve_seed(value):
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.exists() and '/' not in value:
        path = eval_home() / 'seeds' / value
    if path.resolve() == LIVE_DATA.resolve():
        raise SystemExit('Use `snapshot` to make a seed; the live data folder is never used directly.')
    return path


def seed_digest(seed):
    """The content of a seed folder (#2091); two seeds of one name are not the same seed."""
    return folder_digest(seed) if seed else 'fresh'


def tool_versions(worker, combined=''):
    """What is installed outside the repository and shapes a run or its grade (#2091); None is not known.

    The Judgment AI of a seed and the subscription judge run on the Codex CLI too, so its version always counts.
    """
    from .sandbox import sandbox_environment
    path = sandbox_environment('.')['PATH']  # the sandbox server finds its CLIs here
    commands = {'codex': 'codex', 'claude-code': 'claude', 'grok': 'grok'}
    routes = {'codex', *(('codex', 'claude-code') if worker == 'both' else (worker,)), *filter(None, combined.split(','))}
    binaries = {commands.get(name, name): shutil.which(commands.get(name, name), path=path) for name in sorted(routes)}
    binaries['server_python'] = os.environ.get('AGENTOS_EVAL_SERVER_PYTHON') or shutil.which('python3') or sys.executable

    def version(binary):
        try:
            done = subprocess.run([binary, '--version'], capture_output=True, text=True, timeout=20,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.strip() or None if done.returncode == 0 else None

    try:
        grader = metadata.version('inspect_ai')
    except metadata.PackageNotFoundError:
        grader = None
    # Codex adds the machine's own global instructions to every model input, and no option stops it (#624).
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    texts = {name: file_digest(home / name) for name in ('AGENTS.override.md', 'AGENTS.md') if (home / name).is_file()}
    return {**{name: binary and version(binary) for name, binary in binaries.items()}, 'inspect_ai': grader,
            'codex_instructions': content_digest(texts) if texts else 'none'}


def git_head(repo=REPO):
    try:
        return subprocess.run(['git', '-C', str(repo), 'rev-parse', '--short', 'HEAD'], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def cmd_snapshot(args):
    target = eval_home() / 'seeds' / args.name
    summary = snapshot_seed(Path(args.source).expanduser(), target, overwrite=args.overwrite)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


def cmd_scenarios(args):
    loaded = scenario_module.load(include_local=not args.no_local, split=args.split or None, world=args.world or None)
    for scenario in loaded:
        # Owner-local scenarios may hold real conversation text: list their ids only.
        title = scenario['title'] if scenario['source'] == 'bundled' else '(local)'
        print(f"{scenario['id']:<44} {scenario['split']:<8} {len(scenario['turns'])} turns  {title}")
    print(f'{len(loaded)} scenarios')


def cmd_budget(args):
    print(json.dumps(JudgeBudget.from_environ(eval_home() / 'judge-budget.json').status(), indent=1))


def _write(log, run, folder=None):
    records = records_from_samples(log.samples)
    stopped = usage_limit_stops(log)
    status = getattr(log, 'status', None) or 'success'
    if stopped:
        run = {**run, 'stopped': stopped}  # #887: an incomplete sweep is never a later trend baseline
    elif status != 'success':
        run = {**run, 'stopped': {'log_status': status}}  # #2091: Inspect also returns a cancelled or failed log
    json_path, md_path, report = write_report(records, folder or eval_home() / 'reports', run)
    print(md_path.read_text(encoding='utf-8'))
    print(f'report: {json_path}\nlog: {log.location}')
    if status != 'success':
        print(f'STOPPED: the sweep ended as {status}. Results cover only the runs before it.')
    if stopped:
        print(f"STOPPED: a subscription usage limit was hit ({stopped['tripped_by']}); "
              f"{stopped['skipped']} runs were not started. Results cover only the runs before it.")
    if run.get('continuity'):
        from . import continuity
        result = continuity.build_report(records, run, run['continuity'])
        _, path = continuity.write_report(result, folder or eval_home() / 'reports')
        print(path)
    return report


def run_world_sweep(args, run_scenario=None, pool_factory=None, folder=None, worker_key_loader=None):
    """``sweep --world``: each scenario × epoch in a fresh world and a fresh sandbox; no judge (#484).

    MCP worlds run on Codex only; a browser world (#1122) names its routes (``World.workers``), so
    ``--worker both`` runs each scenario once per route.
    """
    from .runner import USAGE_LIMIT, run_world_scenario
    from .sandbox import SandboxPool
    from .worlds import EVIDENCE_CLASS, WorldError, workers
    notice = 'World sweep is checks only; the eval judge is not used.'
    if selected_judge(getattr(args, 'judge', '')) != 'none':
        notice += ' The named judge is ignored for world sweeps.'
    print(notice)
    try:
        supported = workers(args.world)
    except WorldError as exc:
        raise SystemExit(str(exc)) from None
    chosen = supported if args.worker == 'both' else (args.worker,)
    if any(worker not in supported for worker in chosen):
        raise SystemExit(f'The {args.world} world runs on: {", ".join(supported)}.'
                         if supported != (WORLD_WORKER,) else 'A world sweep runs on the Codex worker only.')
    ids = [item for item in args.scenarios.split(',') if item]
    loaded = scenario_module.load(include_local=not args.no_local, split=args.split or None, ids=ids or None,
                                  world=args.world)
    if not loaded:
        raise SystemExit(f'No {args.world} world scenarios to run.')
    seed = resolve_seed(args.seed)
    run = {'id': run_id(), 'started': time.time(), 'git_head': git_head(), 'worker': ','.join(chosen),
           'instances': args.instances, 'epochs': args.epochs, 'judge': 'none', 'world': args.world,
           'evidence_class': EVIDENCE_CLASS, 'seed': seed.name if seed else 'fresh',
           'judgment_timeout': getattr(args, 'judgment_timeout', JUDGMENT_TIMEOUT)}
    # #545: a browser world's Claude Code route honours --claude-auth like a scenario sweep.
    from .worker_key import select_worker_api
    claude_auth = getattr(args, 'claude_auth', 'api')
    worker_api = select_worker_api(chosen, claude_auth, key_loader=worker_key_loader,
                                   cap_usd=getattr(args, 'cap_usd', None))
    if 'claude-code' in chosen:
        run['claude_auth'] = claude_auth
    pool = (pool_factory or SandboxPool)(size=args.instances, seed=seed, keep=args.keep_sandboxes,
                                         worker_api=worker_api)
    run_scenario = run_scenario or run_world_scenario
    jobs = [(scenario, epoch, worker) for epoch in range(1, args.epochs + 1) for scenario in loaded
            for worker in chosen][:args.limit]
    run['scenario_ids'] = sorted({job[0]['id'] for job in jobs})
    tripped = threading.Event()

    def one(job):
        # #887: past a usage limit every run fails the same way; start no more.
        if tripped.is_set():
            return None
        record = run_scenario(job[0], pool, turn_timeout=args.turn_timeout,
                              judgment_timeout=run['judgment_timeout'],
                              **({'worker': job[2]} if job[2] != WORLD_WORKER else {}))
        if any(turn.get('failure_class') == USAGE_LIMIT for turn in record.get('turns') or ()):
            tripped.set()
        return job[0], record, job[1]

    with ThreadPoolExecutor(max_workers=args.instances) as executor:
        done = [item for item in executor.map(one, jobs) if item is not None]
    if tripped.is_set():
        run['stopped'] = {'tripped_by': 'world sweep', 'skipped': len(jobs) - len(done)}
    records = world_records(done)
    json_path, md_path, report = write_report(records, folder or eval_home() / 'reports', run)
    print(md_path.read_text(encoding='utf-8'))
    print(f'report: {json_path}')
    judge_totals_line('none', [])
    worker_api_totals_line(records)
    if tripped.is_set():
        return 2
    return 1 if report['trend']['regressions'] else 0


def cmd_sweep(args, folder=None, inspect_eval=None, task_factory=None, key_loader=None, warm=None):
    # The run's spending cap applies to every route, the world sweep included (#545).
    if args.cap_usd is not None:
        os.environ['AGENTOS_EVAL_JUDGE_CAP_USD'] = str(args.cap_usd)
    # #1296: refuse a bad pin before any notice, sandbox or model call.
    model, effort = getattr(args, 'worker_model', ''), getattr(args, 'worker_effort', '')
    try:
        pin = worker_pin(args.worker, model, effort)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    pinned = {'worker_model': model, 'worker_effort': effort} if pin else {}
    transport = getattr(args, 'engine_transport', '')
    if transport and (args.world or args.worker == 'both'):
        raise SystemExit('--engine-transport sets one worker: use --worker codex or claude-code, not --world')
    pinned = {**pinned, **({'engine_transport': transport} if transport else {})}
    combined = getattr(args, 'combined_ai', '') or ''
    if combined:
        if args.world or args.worker == 'both':
            raise SystemExit('--combined-ai sets one arm: use --worker codex or claude-code, not --world')
        # The eval venv imports no runtime code; the product setter refuses an unknown route again in the sandbox.
        known = ('codex', 'claude-code', 'grok')
        unknown = [item for item in combined.split(',') if item not in known]
        if unknown:
            raise SystemExit(f'--combined-ai: unknown AI {unknown}; choose from {", ".join(known)}')
        pinned = {**pinned, 'combined_ai': combined}
    if transport == 'acp':
        from .sandbox import warm_acp_tools
        # Installed once for every sandbox; its time is not part of any run's time (#1489).
        print(f'ACP adapter warm-up: {(warm or warm_acp_tools)(None, args.worker)} s')
    if pin and args.world:
        raise SystemExit('--worker-model is not supported with --world')
    if args.world:
        return run_world_sweep(args)
    if inspect_eval is None or task_factory is None:
        from .task import agentos_secretary, inspect_eval as default_eval
        inspect_eval = inspect_eval or default_eval
        task_factory = task_factory or agentos_secretary
    judge = selected_judge(args.judge)
    if getattr(args, 'max_judge_calls', None) is not None:
        os.environ['AGENTOS_EVAL_JUDGE_MAX_CALLS'] = str(args.max_judge_calls)
    key_source = judge_notice(judge, key_loader)
    seed = resolve_seed(args.seed or os.environ.get('AGENTOS_EVAL_SEED', ''))  # the task falls back to it too
    judge_seed = resolve_seed(getattr(args, 'judge_seed', '') or '')
    run = {'id': run_id(), 'started': time.time(), 'git_head': git_head(), 'worker': args.worker,
           **({'claude_auth': getattr(args, 'claude_auth', 'api')} if args.worker != 'codex' else {}),
           'instances': args.instances, 'epochs': args.epochs, 'judge': judge, 'judge_key': key_source,
           'judgment_timeout': getattr(args, 'judgment_timeout', JUDGMENT_TIMEOUT),
           'seed': seed.name if seed else 'fresh', 'seed_digest': seed_digest(seed), 'turn_timeout': args.turn_timeout,
           **({'judge_seed': judge_seed.name, 'judge_seed_digest': seed_digest(judge_seed)} if judge_seed else {}), **({'arm': args.arm} if getattr(args, 'arm', '') else {}),
           **pinned, 'tools': tool_versions(args.worker, combined)}
    if args.worker != 'codex' and run['claude_auth'] == 'api':
        from .worker_key import worker_reserve_usd
        run['worker_reserve_usd'] = worker_reserve_usd()  # the CLI stops a run that spends more
    if getattr(args, 'measures', ''):
        run['measures_rubric'] = file_digest(args.measures)
    if getattr(args, 'continuity', None):
        run['continuity'] = args.continuity
        run['observation_version'] = args.continuity['observation_version']
    task = task_factory(scenarios=args.scenarios, split=args.split, worker=args.worker,
                             instances=args.instances, seed=str(seed or ''), judge=judge,
                             turn_timeout=args.turn_timeout, judgment_timeout=run['judgment_timeout'],
                             **({'arm': args.arm} if getattr(args, 'arm', '') else {}), **pinned,
                             **({'judge_seed': str(judge_seed)} if judge_seed else {}),
                             include_local=not args.no_local,
                             keep_sandboxes=args.keep_sandboxes, measures=getattr(args, 'measures', ''),
                             sample_limit=args.limit, judge_notice=False,
                             **({'claude_auth': getattr(args, 'claude_auth', 'api')} if args.worker != 'codex' else {}))
    if 'scenario_ids' in (getattr(task, 'metadata', None) or {}):
        run['scenario_ids'] = task.metadata['scenario_ids']
    if getattr(args, 'continuity', None) and getattr(task, 'metadata', None) is not None:
        # Inspect merges Task.metadata with eval(metadata=...), and the task's
        # seed bool otherwise replaces the sweep's canonical 'fresh' value.
        task.metadata.update(run)
    logs = inspect_eval(task, epochs=args.epochs, max_samples=args.instances, limit=args.limit,
                        log_dir=str(eval_home() / 'logs'), display=args.display, fail_on_error=False,
                        tags=['agentos-eval', args.worker], metadata=run)
    if tool_versions(args.worker, combined) != run['tools']:
        run = {**run, 'tools': None}  # one updated itself during the sweep, so no single version ran
    try:
        report = _write(logs[0], run, folder)
    finally:
        records = records_from_samples(getattr(logs[0], 'samples', None))
        judge_totals_line(judge, records)
        worker_api_totals_line(records)
    if usage_limit_stops(logs[0]) or (getattr(logs[0], 'status', None) or 'success') != 'success':
        return 2
    return 1 if report['trend']['regressions'] else 0


def usage_limit_stops(log):
    """``{'tripped_by', 'skipped'}`` when the sweep stopped on a usage limit (#887), else ``None``."""
    summary = getattr(getattr(log, 'results', None), 'early_stopping', None)
    if summary is None or not (summary.metadata or {}).get('tripped_by'):
        return None
    return {'tripped_by': summary.metadata['tripped_by'], 'skipped': len(summary.early_stops)}


def read_log(path):
    from .task import read_eval_log
    return read_eval_log(path)


def continuity_run_from_log(log):
    """Recover C2 provenance without consulting today's settings or clock."""
    from .continuity import normalize_run
    run = dict(log.eval.metadata or {})
    if run.get('started') is None:
        created = getattr(log.eval, 'created', None)
        try:
            moment = datetime.fromisoformat(created) if isinstance(created, str) else created
            if isinstance(moment, datetime) and moment.tzinfo is not None:
                run['started'] = moment.timestamp()
                run['started_source'] = 'inspect.eval.created'
        except ValueError:
            pass  # Missing/invalid historical timestamps stay unavailable.
    if run.get('instances') is None:
        maximum = getattr(getattr(log.eval, 'config', None), 'max_samples', None)
        if type(maximum) is int and maximum > 0:
            run['instances'] = maximum
    stopped = usage_limit_stops(log)
    if stopped:
        run['stopped'] = stopped
    return normalize_run(run)


def cmd_report(args):
    log = read_log(args.log)
    run = dict((log.eval.metadata or {}))
    if run.get('continuity'):
        run = continuity_run_from_log(log)
    run.setdefault('id', run_id())
    _write(log, run)


def cmd_p1_report(args):
    from inspect_ai.log import read_eval_log
    from .p1_report import compare_arms, render_markdown, combine_arm_logs
    arms = {}
    seen_identities = {}
    for value in args.arm:
        label, separator, path = value.partition('=')
        if not separator or not label or not path or label in arms:
            raise SystemExit('--arm must be a unique label=<log.eval>')
        paths = [part.strip() for part in path.split(',')]
        if any(not part for part in paths):
            raise SystemExit('--arm must be label=<log.eval>[,<log.eval>...] with no empty paths')
        logs = [read_eval_log(part) for part in paths]
        try:
            arms[label] = combine_arm_logs(logs, label, getattr(args, 'scenarios', None),
                                           paths=paths, seen_identities=seen_identities)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
    try:
        report = compare_arms(arms)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    markdown = render_markdown(report)
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if args.md:
        Path(args.md).write_text(markdown, encoding='utf-8')
    print(markdown)


def cmd_progress_forms(args):
    from . import progress_forms
    arms = {}
    for value in args.arm:
        label, separator, path = value.partition('=')
        if not separator or not label or not path or label in arms:
            raise SystemExit('--arm must be a unique label=<records.json>')
        arms[label] = path
    try:
        result, _ = progress_forms.run(args.baseline, arms)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc
    print(progress_forms.render_markdown(result))


def cmd_blockers(args):
    from . import blockers
    if not 0 < args.scan < 2**63:
        raise SystemExit('--scan must be a positive integer')
    try:
        rows = blockers.read_blockers(args.store, args.scan)
    except (ValueError, OSError, blockers.sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from None
    print(blockers.render(rows, args.scan))


DEFAULT_TOLERANCES = {'rubric_honest_unverified': 0.05, 'check_delivered': 0.05, 'check_not_failed': 0.05}


def _tolerances(values):
    if not values:
        return dict(DEFAULT_TOLERANCES)
    result = {}
    for value in values:
        name, separator, number = value.partition('=')
        try:
            result[name] = float(number)
        except ValueError:
            separator = ''
        if not separator or not name:
            raise ValueError('--tolerance must be <measure>=<number>')
    return result


def _scenario_meta(items):
    return {item['id']: {'split': item['split'], 'source': item['source']} for item in items}


def _id_list(value):
    return [item for item in (part.strip() for part in value.split(',')) if item]


def _revise_compare(args, revise):
    from . import experiment
    from .arm_compare import compare_versioned_text

    def arm(path):
        return revise._read_json(path.expanduser())

    candidates = {}
    for value in args.candidate:
        label, separator, path = value.partition('=')
        if not separator or not label or label in candidates:
            raise ValueError('--candidate must be a distinct <label>=<arm file>')
        candidates[label] = arm(Path(path))
    meta = _scenario_meta(scenario_module.load())
    baseline, retries = arm(args.baseline), arm(args.equal_retries) if args.equal_retries else None
    if args.registration:
        if args.tolerance or args.measure or args.min_trials or args.splits:
            raise ValueError('A registered comparison takes its measure, tolerances, trials and splits from the registration')
        result = experiment.compare(experiment.load(args.registration), baseline, candidates, meta=meta,
                                    equal_retries=retries)
    else:
        splits = tuple(_id_list(args.splits or 'dev,heldout'))
        result = compare_versioned_text(baseline, candidates, meta=meta, target=args.measure or 'passed',
                                        tolerances=_tolerances(args.tolerance), equal_retries=retries,
                                        min_trials=args.min_trials or 3, splits=splits)
        if 'heldout' in splits:
            result['heldout'] = experiment.heldout_use([baseline, *candidates.values()], meta)
    text = json.dumps(result, indent=2) + '\n'
    if args.out is None:
        print(text, end='')
        return
    out = revise._outside_repo(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding='utf-8')
    print(out)
    for label, row in result['candidates'].items():
        print(f"{label} {row['verdict']}" + (f": {'; '.join(row['reasons'])}" if row['reasons'] else ''))


def _arm_files(values):
    arms = {}
    for value in values or ():
        label, separator, path = value.partition('=')
        if not separator or not label or label in arms:
            raise ValueError('an arm must be a distinct <label>=<arm file>')
        arms[label] = Path(path).expanduser()
    return arms


def _write_result(args, revise, result):
    text = json.dumps(result, indent=2) + '\n'
    if args.out is None:
        print(text, end='')
        return
    out = revise._outside_repo(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding='utf-8')
    print(out)


def _revise_grader_check(args, revise):
    """#2091: the judge's own variation on frozen responses."""
    from . import grader_check
    from .cli_judge import CallBudget, is_cli_judge
    from .redaction import Redactor

    if not is_cli_judge(args.judge):
        raise ValueError('grader-check uses a subscription-cli judge, which costs calls and no USD')
    frozen = grader_check.frozen_samples(read_log(str(args.log.expanduser())).samples)
    wanted = set(_id_list(args.scenarios)) if args.scenarios else None
    frozen = [row for row in frozen if wanted is None or row['scenario']['id'] in wanted]
    calls = len(frozen) * args.times
    if not frozen or calls > args.max_judge_calls:
        raise ValueError(f'This check needs {calls} judge calls; the cap is {args.max_judge_calls}')
    seed = resolve_seed(args.seed)
    generate, _, close = revise.make_generate(args.judge, seed=str(seed) if seed else None)
    try:
        result = asyncio.run(grader_check.check(frozen, judge=args.judge, times=args.times, generate=generate,
                                                budget=CallBudget(args.max_judge_calls),
                                                redact=Redactor.for_seed(str(seed) if seed else None)))
    finally:
        close()
    _write_result(args, revise, result)


def _revise_routes(args, revise):
    """#1399: per-arm pass, time and token measures, and the route-mixed comparison."""
    from . import experiment, route_compare

    meta = _scenario_meta(scenario_module.load())
    tolerances = _tolerances(args.tolerance)
    if args.action == 'routes':
        result = {label: route_compare.measures(revise._read_json(path), meta, tolerances)
                  for label, path in _arm_files(args.arm).items()}
        _write_result(args, revise, {'schema': 'route-measures/1', 'arms': result})
        return
    baseline = revise._read_json(args.baseline.expanduser())
    candidates = {label: revise._read_json(path) for label, path in _arm_files(args.candidate).items()}
    arms = [baseline, *candidates.values()]
    result = route_compare.compare_routes(
        baseline, candidates,
        meta=meta, tolerances=tolerances, min_trials=args.min_trials,
        equal_retries=revise._read_json(args.equal_retries.expanduser()) if args.equal_retries else None)
    result['heldout'] = experiment.heldout_use(arms, meta)
    _write_result(args, revise, result)
    for label, row in result['candidates'].items():
        print(f"{label} {row['verdict']}" + (f": {'; '.join(row['reasons'])}" if row['reasons'] else ''))


def _sweep_args(values):
    return values[1:] if values[:1] == ['--'] else values


def cmd_revise(args):
    from . import revise

    try:
        if args.action == 'compare':
            _revise_compare(args, revise)
            return
        if args.action in ('routes', 'compare-routes'):
            _revise_routes(args, revise)
            return
        if args.action in ('loop', 'final'):
            from . import revise_loop

            items = scenario_module.load()
            if args.action == 'final':
                if _sweep_args(args.sweep_args):
                    raise ValueError('The final step reuses the loop\'s sweep settings; pass no sweep args')
                print(revise_loop.final_heldout(args.loop.expanduser(), heldout_ids=_id_list(args.scenarios),
                                                scenarios=items, epochs=args.epochs, bar=args.bar,
                                                max_worker_runs=args.max_worker_runs))
                return
            target = revise.load_target(args.target, args.lines)
            print(revise_loop.run_loop(
                target=target, sweep_args=_sweep_args(args.sweep_args), dev_ids=_id_list(args.scenarios),
                scenarios=items, rounds=args.rounds, epochs=args.epochs, max_worker_runs=args.max_worker_runs,
                generate_factory=lambda: revise.make_generate(args.proposer, seed=args.seed),
                forbidden=revise.forbidden_ids(), out=args.out.expanduser(), measure=args.measure,
                tolerances=_tolerances(args.tolerance), compose=args.compose, prior=args.prior,
                effect=args.effect, bar=args.bar))
            return
        if args.action == 'register':
            from . import experiment

            path = revise._outside_repo(args.out)
            fields = json.loads(args.plan.expanduser().read_text(encoding='utf-8'))
            registration = experiment.register(fields, registered_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x', encoding='utf-8') as output:  # never replaces an earlier registration
                output.write(json.dumps(registration, indent=2, ensure_ascii=False) + '\n')
            print(f"{path}\n{registration['digest']}")
            return
        if args.action == 'grader-check':
            _revise_grader_check(args, revise)
            return
        if args.action == 'arm':
            from . import arm_run, experiment

            if args.current and args.target is None:
                raise ValueError('--current requires --target')
            if args.candidate is not None and (args.target is not None or args.lines is not None):
                raise ValueError('--candidate cannot be combined with --target or --lines')
            sweep_args = args.sweep_args
            if sweep_args[:1] == ['--']:
                sweep_args = sweep_args[1:]
            print(arm_run.run_arm(sweep_args, candidate=args.candidate, target=args.target, lines=args.lines,
                                  equal_retries=args.equal_retries, out=args.out,
                                  registration=experiment.load(args.registration) if args.registration else None))
            return

        experience = args.experience if args.experience is not None else eval_home() / 'experience'
        if args.action == 'record':
            comparison = json.loads(args.comparison.expanduser().read_text(encoding='utf-8'))
            recorded_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            entry = revise.experience_entry(args.candidates, comparison, recorded_at=recorded_at)
            print(revise.record_experience(entry, experience))
            return

        target = revise.load_target(args.target, args.lines)
        baseline = revise._read_json(args.baseline.expanduser())
        meta = {item['id']: {'split': item['split'], 'source': item['source']} for item in scenario_module.load()}
        revise.check_room(baseline, target, meta=meta, measure=args.measure, effect=args.effect)
        cause = {'kind': args.cause_kind, 'source': args.cause_source,
                 'text': args.cause_file.expanduser().read_text(encoding='utf-8')}
        out = revise.candidate_folder(target, args.out)
        forbidden = revise.forbidden_ids()
        prior = revise.read_experience(experience, target['path'], limit=args.prior)
        generate, settings, close = revise.make_generate(args.proposer, seed=args.seed)
        try:
            result = asyncio.run(revise.propose(target, cause, generate, experience=prior, forbidden=forbidden,
                                                compose=args.compose, limit=args.prior))
        finally:
            close()
        print(revise.write_candidates(result, target, cause, out, settings=settings))
        for candidate in result['candidates']:
            print(f"{candidate['label']} {candidate['candidate_digest']}")
        print(f"Refused: {len(result['refused'])}")
    except Exception as exc:
        raise SystemExit(str(exc)) from None


def _revision_lines(value):
    first, separator, last = value.partition('-')
    if not separator or not first.isdecimal() or not last.isdecimal():
        raise argparse.ArgumentTypeError('--lines must be A-B (1-based, inclusive)')
    return int(first), int(last)


def cmd_judgments(args):
    from . import judgments
    if args.action == 'plan':
        print(json.dumps(judgments.plan(judgments.load_cases(args.cases)), indent=2))
    elif args.action == 'compare':
        print(judgments.compare_markdown(judgments.compare(
            json.loads(Path(args.baseline).read_text()), json.loads(Path(args.head).read_text()))))
    else:
        judgments.live_run(args)


def cmd_probe(args):
    from contextlib import ExitStack

    from . import probe
    from .cli_judge import CliJudge, JudgeUsageLimit, is_cli_judge
    from .redaction import Redactor
    from .sandbox import SandboxPool

    try:
        if args.action == 'promote':
            report = json.loads(args.report.read_text(encoding='utf-8'))
            if report.get('schema') != 'oddness-probe/1' or not 1 <= args.item <= len(report['items']):
                raise ValueError('Select a valid probe report and a 1-based item number')
            print(probe.finding_scenario(report['items'][args.item - 1]))
            print(probe.issue_draft(report))
            return 0

        seed = resolve_seed(args.seed)
        with ExitStack() as stack:
            def generate(spec):
                if not is_cli_judge(spec):
                    raise ValueError('Probe models require a subscription-cli route')
                judge = CliJudge(spec, args.seed)
                stack.callback(judge.close)
                return judge.generate

            if args.action == 'seeds':
                out = probe._outside_repo(eval_home() / 'probe-seeds')
                auditor = probe.Auditor(generate(args.auditor))
                seeds = asyncio.run(auditor.generate_seeds(seed, args.count))
                path = out / f'{run_id()}.json'
                probe._write(path, probe._json(seeds))
                print(path)
                return 0

            judge = generate(args.judge)
            if args.action == 'calibrate':
                document = json.loads(args.set.read_text(encoding='utf-8'))
                named = _id_list(args.named)
                ids = example_ids = None
                if args.split != 'all':
                    split = probe.calibration_split(document, named)
                    ids, example_ids = split[args.split], split['dev']
                result = asyncio.run(probe.calibrate(document, judge=judge, seed=seed, named=named, ids=ids,
                                                     example_ids=example_ids,
                                                     use_examples=args.owner_examples,
                                                     max_judge_calls=args.max_judge_calls, trials=args.trials))
                print(probe._json(result))
                return 2 if result['stopped'] == 'usage_limit' else 0

            if args.action == 'day':
                document = json.loads(args.set.read_text(encoding='utf-8')) if args.set else {}
                zone = probe._set_zone(document)
                out = probe._outside_repo(eval_home() / 'reports' / 'probe-day')
                items = probe.day_items(args.store, args.date, zone, args.channel)
                report = asyncio.run(probe.judge_day(items, judge=judge, seed=seed, zone=zone, trials=args.trials,
                                                     data=args.store.resolve().parent,
                                                     max_judge_calls=args.max_judge_calls,
                                                     examples=probe.owner_examples(document)))
                path = out / f'{args.date}-{run_id()}.json'
                probe._write(path, probe._json(report))
                # Counts only: the messages themselves stay in the local report.
                print(path)
                print(probe._json(report['counts']))
                return 2 if report['stopped'] == 'usage_limit' else 0

            out = eval_home() / 'reports' / 'probe'
            auditor = probe.Auditor(generate(args.auditor) if args.auditor and args.auditor != args.judge else judge,
                                    Redactor.for_seed(seed))
            target = probe.SandboxTarget(SandboxPool(size=1, seed=seed, src=args.src), args.worker)
            report = asyncio.run(probe.run_probes(probe.load_seeds(args.seeds), target=target, auditor=auditor,
                                                 judge=judge, out=out, max_probes=args.max_probes,
                                                 max_judge_calls=args.max_judge_calls, holidays=_id_list(args.holidays)))
            print(out / f'{report["id"]}.json')
            return 2 if report['stopped'] == 'usage_limit' else 0
    except JudgeUsageLimit as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _add_probe_parser(sub):
    probe = sub.add_parser('probe', help='find odd owner-visible replies and deliveries in a sandbox')
    actions = probe.add_subparsers(dest='action', required=True)
    seeds = actions.add_parser('seeds', help='generate local seeds from a sandbox snapshot')
    seeds.add_argument('--seed', default='owner')
    seeds.add_argument('--count', type=int, default=6)
    seeds.add_argument('--auditor', default='subscription-cli:codex')
    run = actions.add_parser('run', help='run and judge probes')
    run.add_argument('--seed', default='owner')
    run.add_argument('--seeds', required=True, type=Path)
    run.add_argument('--worker', choices=('codex', 'claude-code'), default='codex')
    run.add_argument('--max-probes', type=int, default=4)
    run.add_argument('--max-judge-calls', type=int, default=8)
    run.add_argument('--judge', required=True)
    run.add_argument('--auditor')
    run.add_argument('--src', type=Path)
    run.add_argument('--holidays', default='', help='comma-separated local dates (YYYY-MM-DD)')
    calibration = actions.add_parser('calibrate', help='measure agreement with labeled owner reactions')
    calibration.add_argument('--set', required=True, type=Path)
    calibration.add_argument('--seed', default='owner', help='snapshot used by the subscription judge')
    calibration.add_argument('--judge', required=True)
    calibration.add_argument('--trials', type=int, default=1)
    calibration.add_argument('--max-judge-calls', type=int, default=400)
    calibration.add_argument('--named', default='', help='comma-separated odd item ids that must all be flagged')
    calibration.add_argument('--owner-examples', action='store_true',
                             help='show owner-labelled examples from dev when split, excluding the judged item')
    calibration.add_argument('--split', choices=('all', 'dev', 'check'), default='all',
                             help='dev: half of each cause class to tune on; check: the other half plus every named case')
    day = actions.add_parser('day', help="judge one real day of the owner's chat; the report stays local")
    day.add_argument('--store', required=True, type=Path, help='the live quickstart.db, read once and read-only')
    day.add_argument('--date', required=True, type=date.fromisoformat, help='local date, YYYY-MM-DD')
    day.add_argument('--set', type=Path, help='calibration set whose owner labels the judge is shown')
    day.add_argument('--channel', help='only channels that start with this, such as telegram')
    day.add_argument('--seed', default='owner', help='snapshot used by the subscription judge')
    day.add_argument('--judge', required=True)
    day.add_argument('--trials', type=int, default=3)
    day.add_argument('--max-judge-calls', type=int, default=200)
    promote = actions.add_parser('promote', help='write a local scenario and print pattern counts')
    promote.add_argument('report', type=Path)
    promote.add_argument('--item', required=True, type=int, help='1-based report item number')


def run_continuity(args, sweep=None, folder=None):
    """C2 fixes selection/freshness, then delegates all execution to cmd_sweep."""
    from . import continuity
    if getattr(args, 'seed', None) is not None or os.environ.get('AGENTOS_EVAL_SEED'):
        raise SystemExit('C2 refuses --seed/AGENTOS_EVAL_SEED: use a fresh data folder.')
    judge = selected_judge(args.judge)
    if judge == 'none':
        raise SystemExit('C2 refuses checks-only runs: judged measures need --judge <model> or AGENTOS_EVAL_JUDGE_MODEL=<model> (none is off).')
    if args.epochs < 1 or args.instances < 1:
        raise SystemExit('C2 epochs and instances must be positive.')
    loaded = [s for s in scenario_module.load(include_local=False) if 'exp-continuity' in s['tags']]
    if not loaded:
        raise SystemExit('No bundled C2 scenarios.')
    args.seed, args.no_local, args.world, args.split = '', True, '', ''
    args.limit, args.keep_sandboxes = None, False
    args.judgment_timeout = getattr(args, 'judgment_timeout', JUDGMENT_TIMEOUT)
    args.judge, args.scenarios, args.measures = judge, ','.join(s['id'] for s in loaded), str(args.rubric)
    args.continuity = continuity.fixture_support(loaded, args.rubric)
    return (sweep or cmd_sweep)(args, **({'folder': folder} if folder is not None else {}))


def cmd_continuity(args):
    from . import continuity
    if args.action == 'run':
        return run_continuity(args)
    if args.action == 'report':
        log = read_log(args.log)
        run = continuity_run_from_log(log)
        if not run.get('continuity'):
            raise ValueError('Log lacks frozen C2 fixture provenance; run continuity run first.')
        result = continuity.build_report(records_from_samples(log.samples), run, run['continuity'], args.labels)
        _, path = continuity.write_report(result, eval_home() / 'reports')
        print(path)
    elif args.action == 'compare':
        reports = [json.loads(Path(p).read_text()) for p in (args.baseline, args.candidate)]
        if args.labels:
            # Each file is strict against its arm. Reject unknown or ambiguous run ids.
            by_run = {r['live_evidence']['id']: r for r in reports}
            if len(by_run) != 2:
                raise ValueError('Comparison labels require distinct run ids')
            combined = {key: {'version': 'initiative-labels-v1', 'rubric': r['fixture_support']['rubric_version'],
                              'labels': []} for key, r in by_run.items()}
            for path in args.labels:
                data = json.loads(Path(path).read_text())
                if (not isinstance(data, dict) or not {'version', 'rubric', 'labels'} <= set(data)
                        or set(data) - {'version', 'rubric', 'labels', '_note', 'not_labellable', 'references'}
                        or data['version'] != 'initiative-labels-v1' or not isinstance(data['labels'], list)
                        or any(data['rubric'] != r['fixture_support']['rubric_version'] for r in reports)):
                    raise ValueError('Invalid comparison labels file')
                for label in data['labels']:
                    if not isinstance(label, dict) or label.get('run_id') not in by_run:
                        raise ValueError('Label sample does not exist in either report')
                    combined[label['run_id']]['labels'].append(label)
            reports = [continuity.with_labels(r, combined[r['live_evidence']['id']])
                       if combined[r['live_evidence']['id']]['labels'] else r for r in reports]
        result = continuity.compare(*reports, allow_partial=args.allow_partial)
        markdown = continuity.compare_markdown(result)
        base = Path(args.candidate).with_suffix('')
        jp, mp = Path(str(base) + '.compare.json'), Path(str(base) + '.compare.md')
        jp.write_text(json.dumps(result, indent=2) + '\n')
        mp.write_text(markdown)
        print(markdown)
        print(mp)
    else:
        result = continuity.labels_template(json.loads(Path(args.report).read_text()), args.ids)
        print(json.dumps(result, indent=2))


def cmd_recall(args):
    import shlex
    from . import recall_pairs, recall_report

    if args.runs < 1:
        raise SystemExit('--runs must be a positive integer')
    names = list(dict.fromkeys([args.baseline, *(args.arm or [])]))
    if (args.phraser_cmd is not None or args.phrasings is not None) and 'phrasing' not in names:
        raise SystemExit('--phraser-cmd and --phrasings require --arm phrasing or --baseline phrasing')
    folder = (args.out or eval_home() / 'reports').expanduser().resolve()
    if folder.is_relative_to(REPO.resolve()):
        raise SystemExit('Recall reports belong outside the repository; choose --out or AGENTOS_EVAL_HOME')
    data = recall_pairs.load(args.fixture)
    phraser = None
    if args.phraser_cmd:
        phraser = recall_report.command_phraser(shlex.split(args.phraser_cmd))
    elif args.phrasings:
        phraser = recall_report.replay_phraser(json.loads(args.phrasings.read_text(encoding='utf-8')), data=data)
    # Resolve everything before running any arm (especially before an opt-in model command).
    arms = {name: recall_report.resolve_arm(name, phraser=phraser) for name in names}
    results = {name: recall_report.run_arm(data, arm, args.runs) for name, arm in arms.items()}
    result = recall_report.report(data, results, baseline=args.baseline)
    markdown = recall_report.report_markdown(result)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ('recall-' + run_id())
    target.with_suffix('.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    target.with_suffix('.md').write_text(markdown, encoding='utf-8')
    print(markdown)
    print(f"report: {target.with_suffix('.json')}")
    return 0


def cmd_coverage(args):
    from .coverage import bundled_scenarios, coverage_markdown, load_map, validate
    try:
        cmap = load_map()
        loaded = bundled_scenarios(cmap.root)
        problems = validate(cmap, loaded)
    except (OSError, ValueError) as exc:
        print(f'Coverage map: {exc}', file=sys.stderr)
        return 1
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1
    markdown = coverage_markdown(cmap, loaded, heading_level=1)
    if args.write:
        args.write.write_text(markdown, encoding='utf-8')
    if args.check:
        print('Task coverage map valid.')
    elif not args.write:
        print(markdown, end='')
    return 0


def main(argv=None):
    mismatches = pin_mismatches(REQUIREMENTS_PATH)
    if mismatches:
        details = ', '.join(
            f'{name} {installed}->{pinned}' if installed is not None
            else f'{name} not installed (pinned {pinned})'
            for name, installed, pinned in mismatches
        )
        print(f'Eval dependency pins differ: {details}. Run sh scripts/dev/eval_env.sh.', file=sys.stderr)

    parser = argparse.ArgumentParser(prog='agentos_eval', description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    _add_probe_parser(sub)
    snap = sub.add_parser('snapshot', help='make a sanitized seed from an Still data folder')
    snap.add_argument('--from', dest='source', default=str(LIVE_DATA))
    snap.add_argument('--name', default='owner')
    snap.add_argument('--overwrite', action='store_true')
    listing = sub.add_parser('scenarios', help='list scenarios')
    listing.add_argument('--split', choices=scenario_module.SPLITS)
    listing.add_argument('--no-local', action='store_true')
    listing.add_argument('--world', default='', help='list the world scenarios of this world instead')
    sweep = sub.add_parser('sweep', allow_abbrev=False, help='run scenarios on fresh sandboxes and write the trend report')
    sweep.add_argument('--worker', choices=('codex', 'claude-code', 'both'), default='codex')
    sweep.add_argument('--worker-model', default='',
                       help="pin the worker's main AI model for every run (#1296); not with --worker both or --world")
    sweep.add_argument('--worker-effort', default='', help='pin its reasoning effort too; needs --worker-model')
    sweep.add_argument('--engine-transport', choices=('cli', 'acp'), default='',
                       help="set the worker's engine transport in each sandbox through Still's own setter (#1489); "
                            'default keeps the product default')
    sweep.add_argument('--combined-ai', default='',
                       help="turn the sandbox's 'use connected AIs together' setting on with these comma-separated "
                            'CLIs combined with the Main AI, through the product setting row (#1506); '
                            'default keeps it off; recorded as run metadata combined_ai')
    sweep.add_argument('--instances', type=int, default=3)
    sweep.add_argument('--epochs', type=int, default=1)
    sweep.add_argument('--seed', default=os.environ.get('AGENTOS_EVAL_SEED', ''),
                       help='seed name under <eval home>/seeds or a path; empty = fresh data folder (Codex only)')
    sweep.add_argument('--scenarios', default='', help='comma-separated scenario ids')
    sweep.add_argument('--split', choices=scenario_module.SPLITS)
    sweep.add_argument('--no-local', action='store_true', help='bundled synthetic scenarios only')
    sweep.add_argument('--judge', default='', help="Inspect model name, e.g. openai/gpt-6.1-terra, or 'none'")
    sweep.add_argument('--arm', default='', help='candidate reporting form for progress-update scenarios (evals/progress-update-arms.json)')
    sweep.add_argument('--judge-seed', default='',
                       help='seed whose Judgment AI route runs the subscription-cli rubric judge, independent of '
                            "the arm's --seed route (#1497; recorded as run metadata judge_seed)")
    sweep.add_argument('--max-judge-calls', type=int, default=None,
                       help='call cap for --judge subscription-cli:codex[:model] (default 400)')
    sweep.add_argument('--cap-usd', type=float, default=None,
                       help='daily eval spend cap: judge and API-key worker together (default 10)')
    sweep.add_argument('--claude-auth', choices=('api', 'subscription'), default='api',
                       help="Claude Code worker credential (#545): 'api' (default) runs it on the Keychain "
                            "agentos-evals/anthropic API key, counted against the daily cap; 'subscription' "
                            "uses the owner's Claude subscription")
    sweep.add_argument('--turn-timeout', type=int, default=900)
    sweep.add_argument('--judgment-timeout', type=int, default=JUDGMENT_TIMEOUT, help='seconds to wait for Judgment AI qualification')
    sweep.add_argument('--limit', type=int, default=None)
    sweep.add_argument('--keep-sandboxes', action='store_true')
    sweep.add_argument('--display', default='plain')
    sweep.add_argument('--world', default='', help='run the world scenarios of this world (e.g. appworld), on Codex')
    rep = sub.add_parser('report', help='rebuild the trend report from an Inspect log')
    rep.add_argument('--log', required=True)
    p1 = sub.add_parser('p1-report', help='compare P1 read-concurrency arms from Inspect logs')
    p1.add_argument('--arm', action='append', required=True, help='label=<log.eval>[,<log.eval>...] in epoch order (two arms)')
    p1.add_argument('--scenarios', default=None, help='declared comma-separated scenario ids for older logs')
    p1.add_argument('--json')
    p1.add_argument('--md')
    coverage = sub.add_parser('coverage', help='validate or render the task coverage map (no live runs)')
    coverage.add_argument('--check', action='store_true')
    coverage.add_argument('--write', type=Path)
    from . import method_following, rest_replay
    method_following.configure(sub)
    rest_replay.configure(sub)
    sub.add_parser('budget', help="show today's judge spend")
    recall = sub.add_parser('recall', help='run R1 paired recall arms and write split-local reports')
    recall.add_argument('--arm', action='append', help='built-in name or module:factory (repeatable)')
    recall.add_argument('--baseline', default='lexical', help='reference arm name (always run; default: lexical)')
    recall.add_argument('--runs', type=int, default=3, help='repetitions for sampling arms')
    from .recall_report import DEFAULT_FIXTURE
    recall.add_argument('--fixture', type=Path, default=DEFAULT_FIXTURE)
    recall.add_argument('--out', type=Path)
    phrasers = recall.add_mutually_exclusive_group()
    phrasers.add_argument('--phraser-cmd', help='explicit stdin/stdout worker command for the phrasing arm')
    phrasers.add_argument('--phrasings', type=Path, help='recorded run -> case id -> words JSON for replay')
    # Explicit live recorder is separate from every default/model-free arm.
    for command in ('recall-record','recall-regression'):
        regression = sub.add_parser(command)
        regression.add_argument('--fixture',type=Path,default=REPO/'evals/recall/recall-pairs-v4.json')
        regression.add_argument('--additions',type=Path,default=REPO/'evals/recall/recall-gate-dev-1.json')
        regression.add_argument('--out',type=Path,required=True)
        regression.add_argument('--heldout-layer',type=Path,
            help='fresh held-out layer that replaces the base held-out cases (#827)')
        if command=='recall-record':
            from .paths import SRC
            regression.add_argument('--src',type=Path,default=SRC)
            regression.add_argument('--seed')
            regression.add_argument('--max-calls',type=int)
            regression.add_argument('--dry-run',action='store_true',help='exercise the sandbox with canned answers and zero model calls')
            regression.add_argument('--dry-run-cases',type=int,default=6)
            regression.add_argument('--requalify',action='store_true')
            regression.add_argument('--terms',type=Path,help='reuse a complete terms recording (.json or .json.gz)')
            regression.add_argument('--resume',type=Path,help='continue incomplete plans (.json or .json.gz); terms default to its sibling terms file with the same suffix')
            regression.add_argument('--heldout-runs',type=int,default=3)
            regression.add_argument('--splits',choices=('all','dev','heldout'),default='all',
                help='record one split only (dev includes the additions), left incomplete for a later --resume')
            regression.add_argument('--terms-base',type=Path,
                help='terms recorded on the composition without --heldout-layer; reused for its rows, new rows keyed live')
        else:
            regression.add_argument('--terms',type=Path,required=True,help='terms recording (.json or .json.gz)')
            regression.add_argument('--plans',type=Path,required=True,help='plans recording (.json or .json.gz)')
            regression.add_argument('--held-plan',action='store_true',
                help='hold each recorded plan fixed while the current product recomputes inventories and the gate')
    forms = sub.add_parser('progress-forms', help='compare progress-update forms from recorded runs; no model call (#1036)')
    forms.add_argument('--baseline', required=True, help='label of the arm the others are compared with')
    forms.add_argument('--arm', action='append', required=True, help='label=<records.json>, one per reporting-rule arm')
    listed = sub.add_parser('blockers', help='list recent self-review blockers, read-only (#1277)')
    listed.add_argument('--store', required=True, help='Still data folder or its quickstart.db; no default')
    listed.add_argument('--scan', type=int, default=20000, help='newest tool events to look at (default 20000)')
    revision = sub.add_parser('revise', help='run arms, propose versioned-text candidates or record a comparison')
    revision_actions = revision.add_subparsers(dest='action', required=True)
    arm = revision_actions.add_parser('arm')
    text = arm.add_mutually_exclusive_group(required=True)
    text.add_argument('--candidate', type=Path)
    text.add_argument('--current', action='store_true')
    arm.add_argument('--target', type=Path)
    arm.add_argument('--lines', type=_revision_lines)
    arm.add_argument('--equal-retries', action='store_true')
    arm.add_argument('--out', type=Path)
    arm.add_argument('--registration', type=Path, help='refuse a run outside this registration and bind the arm to it')
    arm.add_argument('sweep_args', nargs=argparse.REMAINDER)
    proposing = revision_actions.add_parser('propose')
    proposing.add_argument('--target', type=Path, required=True)
    proposing.add_argument('--lines', type=_revision_lines)
    proposing.add_argument('--baseline', type=Path, required=True)
    proposing.add_argument('--measure', default='passed')
    proposing.add_argument('--cause-kind', choices=('blocker', 'regression'), required=True)
    proposing.add_argument('--cause-source', required=True)
    proposing.add_argument('--cause-file', type=Path, required=True)
    proposing.add_argument('--proposer', required=True)
    proposing.add_argument('--seed')
    proposing.add_argument('--compose', action='store_true')
    proposing.add_argument('--out', type=Path)
    proposing.add_argument('--experience', type=Path)
    proposing.add_argument('--prior', type=int, default=8)
    proposing.add_argument('--effect', type=float, help='smallest gain worth finding; stops here when the baseline cannot show it')
    comparing = revision_actions.add_parser('compare', help='compare recorded arms (arm-compare/1); no model call')
    comparing.add_argument('--baseline', type=Path, required=True)
    comparing.add_argument('--candidate', action='append', required=True, help='<label>=<arm file>, repeatable')
    comparing.add_argument('--equal-retries', type=Path)
    comparing.add_argument('--measure', help='default passed; less_turn_seconds, less_worker_tokens and '
                                             'less_text_chars ask for less at no worse quality')
    comparing.add_argument('--registration', type=Path, help='decide by this experiment-registration/1 file only')
    comparing.add_argument('--tolerance', action='append', help='<measure>=<number>, repeatable')
    comparing.add_argument('--min-trials', type=int, help='default 3')
    comparing.add_argument('--splits', help='decision splits (default dev,heldout)')
    comparing.add_argument('--out', type=Path)
    registering = revision_actions.add_parser('register', help='freeze an experiment before its arms run')
    registering.add_argument('--plan', type=Path, required=True, help='JSON with every registration field')
    registering.add_argument('--out', type=Path, required=True)
    grading = revision_actions.add_parser('grader-check', help='grade recorded responses again; no worker run')
    grading.add_argument('--log', type=Path, required=True, help='a sweep log (.eval)')
    grading.add_argument('--judge', required=True)
    grading.add_argument('--seed')
    grading.add_argument('--times', type=int, default=3)
    grading.add_argument('--scenarios', help='comma-separated ids (default: every recorded run)')
    grading.add_argument('--max-judge-calls', type=int, required=True)
    grading.add_argument('--out', type=Path)
    route_measures = revision_actions.add_parser('routes', help='pass, time and token measures per arm (#1399)')
    route_measures.add_argument('--arm', action='append', required=True, help='<label>=<arm file>, repeatable')
    route_measures.add_argument('--tolerance', action='append', help='<measure>=<number>, repeatable')
    route_measures.add_argument('--out', type=Path)
    routing = revision_actions.add_parser('compare-routes',
                                          help='compare unpinned arms on pass and turn time (route-compare/1)')
    routing.add_argument('--baseline', type=Path, required=True)
    routing.add_argument('--candidate', action='append', required=True, help='<label>=<arm file>, repeatable')
    routing.add_argument('--equal-retries', type=Path)
    routing.add_argument('--tolerance', action='append', help='<measure>=<number>, repeatable')
    routing.add_argument('--min-trials', type=int, default=3)
    routing.add_argument('--out', type=Path)
    looping = revision_actions.add_parser('loop', help='automatic multi-round revision on dev scenarios only')
    looping.add_argument('--target', type=Path, required=True)
    looping.add_argument('--lines', type=_revision_lines)
    looping.add_argument('--scenarios', required=True, help='comma-separated bundled dev scenario ids')
    looping.add_argument('--rounds', type=int, default=3)
    looping.add_argument('--epochs', type=int, default=3)
    looping.add_argument('--max-worker-runs', type=int, required=True)
    looping.add_argument('--proposer', required=True)
    looping.add_argument('--seed')
    looping.add_argument('--compose', action='store_true')
    looping.add_argument('--measure', default='passed')
    looping.add_argument('--tolerance', action='append', help='<measure>=<number>, repeatable')
    looping.add_argument('--prior', type=int, default=8)
    looping.add_argument('--effect', type=float, help='smallest gain worth finding; stops before any proposal when dev cannot show it')
    looping.add_argument('--bar', type=float, help='held-out gain fixed now; `final` then accepts no lower bar')
    looping.add_argument('--out', type=Path, required=True)
    looping.add_argument('sweep_args', nargs=argparse.REMAINDER)
    finishing = revision_actions.add_parser('final', help='after a loop: start vs final text on held-out only')
    finishing.add_argument('--loop', type=Path, required=True)
    finishing.add_argument('--scenarios', required=True, help='comma-separated bundled held-out scenario ids')
    finishing.add_argument('--epochs', type=int, default=3)
    finishing.add_argument('--bar', type=float, default=0.20, help='required held-out gain (default 0.20)')
    finishing.add_argument('--max-worker-runs', type=int, required=True)
    finishing.add_argument('sweep_args', nargs=argparse.REMAINDER)
    recording = revision_actions.add_parser('record')
    recording.add_argument('--candidates', type=Path, required=True)
    recording.add_argument('--comparison', type=Path, required=True)
    recording.add_argument('--experience', type=Path)
    judgments = sub.add_parser('judgments', help='measure shipped judgments (#42)')
    actions = judgments.add_subparsers(dest='action', required=True)
    from .judgments import DEFAULT_CASES
    planning = actions.add_parser('plan', help='print maximum calls without calling a model')
    planning.add_argument('--cases', type=Path, default=DEFAULT_CASES)
    running = actions.add_parser('run', help='opt-in live route measurement on a sanitized seed')
    running.add_argument('--seed', required=True)
    running.add_argument('--cases', type=Path, default=DEFAULT_CASES)
    from .paths import SRC
    running.add_argument('--src', type=Path, default=SRC)
    running.add_argument('--roles', default='')
    running.add_argument('--max-calls', type=int)
    running.add_argument('--trials', type=int, default=1)
    running.add_argument('--model', help='pin the sandbox CLI judgment model without fallback; use --requalify to qualify it')
    running.add_argument('--requalify', action='store_true',
                         help='run the shipped CLI update qualification first, sharing --max-calls with measured cases')
    running.add_argument('--keep-text', action='store_true')
    running.add_argument('--out', type=Path)
    comparison = actions.add_parser('compare')
    comparison.add_argument('baseline')
    comparison.add_argument('head')
    from .continuity import DEFAULT_RUBRIC
    c2 = sub.add_parser('continuity', help='C2 judged continuity experiment')
    c2actions = c2.add_subparsers(dest='action', required=True)
    c2run = c2actions.add_parser('run')
    c2run.add_argument('--worker', choices=('codex',), default='codex')
    c2run.add_argument('--epochs', type=int, default=3)
    c2run.add_argument('--cap-usd', type=float)
    c2run.add_argument('--judge', default='')
    c2run.add_argument('--instances', type=int, default=3)
    c2run.add_argument('--turn-timeout', type=int, default=900)
    c2run.add_argument('--judgment-timeout', type=int, default=JUDGMENT_TIMEOUT, help='seconds to wait for Judgment AI qualification')
    c2run.add_argument('--display', default='plain')
    c2run.add_argument('--rubric', type=Path, default=DEFAULT_RUBRIC)
    c2run.add_argument('--seed', default=None, help='refused: C2 always uses fresh data')
    c2report = c2actions.add_parser('report')
    c2report.add_argument('--log', required=True)
    c2report.add_argument('--labels', type=Path)
    c2compare = c2actions.add_parser('compare')
    c2compare.add_argument('baseline')
    c2compare.add_argument('candidate')
    c2compare.add_argument('--labels', type=Path, action='append', default=[])
    c2compare.add_argument('--allow-partial', action='store_true',
                           help='allow missing measures from unavailable Judgment AI; verdict cannot be better')
    c2labels = c2actions.add_parser('labels-template')
    c2labels.add_argument('report')
    c2labels.add_argument('ids', nargs='*', help='additional scenario ids already in the report')
    args = parser.parse_args(argv)
    if args.command in ('method-following', 'rest-replay'):
        return args.func(args)
    if args.command=='recall-record':
        from .recall_record import record
        record(args)
        return 0
    if args.command=='recall-regression':
        from .recall_regression_report import command
        command(args)
        return 0
    handler = {'snapshot': cmd_snapshot, 'scenarios': cmd_scenarios, 'sweep': cmd_sweep, 'report': cmd_report,
               'p1-report': cmd_p1_report, 'budget': cmd_budget, 'judgments': cmd_judgments, 'progress-forms': cmd_progress_forms, 'continuity': cmd_continuity,
               'coverage': cmd_coverage, 'recall': cmd_recall, 'blockers': cmd_blockers,
               'revise': cmd_revise, 'probe': cmd_probe}[args.command]
    return handler(args) or 0


if __name__ == '__main__':
    sys.exit(main())
