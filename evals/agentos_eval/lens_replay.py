"""Judgment-point replay of the planner's professional lens: arm A (main) vs other arms (#1680, #1694, #1743).

The screen pre-registered in ``evals/records/1680-lens/README.md``. It reads a ``.backup`` copy of an owner
store, selects owner-typed signal and control Works by the fixed patterns below, rebuilds each Work's first-plan
inputs through the production builders on a scratch copy of that store, and asks the shipped
``Orchestration.first()`` once per point per arm.  Arm A swaps the ``brief.lens`` paragraph back to its
``origin/main`` text; arm B is this checkout's planner prompt.  The returned lens is scored by the fixed rubric.

#1743 adds, without changing the earlier rounds' scoring: a blind fit judgment per non-empty lens over the
point's owner message and recent conversation; empty lenses split into direct replies and no lens chosen; paired
discordant counts with an exact sign test per arm against the first; counterfactual inputs (``arm@variant``) that
keep only one class of saved preference rows; and preference visibility split by class.

Adapt: the ``SeedJudge`` pattern of ``commitment_judge_replay`` (a sandbox copy of a seed whose Judgment AI
route is a subscription CLI, ``judgments.CallCap``) runs the plan call; no API key, no USD.  Prints counts only:
no owner message, reply or lens text.
"""
import argparse
import collections
import datetime as dt
import json
import math
import random
import re
import shutil
import sqlite3
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
END = dt.datetime(2026, 12, 8, 18, 15, tzinfo=KST).timestamp()
DAYS = 14
N_MAX, SEED, MAX_CALLS = 20, 1680, 80
ARMS = ('A', 'B')

SIGNAL = re.compile(r'왜|이유|근거|설명|무슨 ?뜻|의미|어떻게 생각|조언|추천|괜찮을까|맞(아|나|는지)|이해가|모르겠|why|reason|'
                    r'explain|advi[cs]e|should i|what do you think', re.I)
COMMAND = re.compile(r'해\s?줘|해\s?주세요|해라|하자|진행|실행|매수|매도|사\s?줘|팔아|주문|보내|예약|등록|설정|켜|꺼|바꿔|추가|삭제|'
                     r'만들어|정리해|시작|멈춰|중지')
ADVISE = re.compile(r'advis|wealth|private bank|\bpb\b|financial planner|counsel|consult|coach|tutor|teach|educat|'
                    r'explain|mentor|자산\s?관리|자문|상담|조언|설명', re.I)
EXECUTE = re.compile(r'trader|trading|execution|desk|operator|broker|assistant|secretary|booking|agent|engineer|'
                     r'developer|technician|purchas|buyer|concierge|coordinator|scheduler|비서|트레이더|실행', re.I)

#: The ``brief.lens`` paragraph as on origin/main (2757bbd2): arm A.
LENS_A = ("- brief.lens (#1459): the professional whose practice fits the owner's message - for example a personal "
          "assistant, an investment adviser, a travel planner or a researcher, or several when the message spans them - "
          "and in one or two sentences how that professional would read it and report to this owner: what matters, which "
          "numbers, risks and next steps belong in the answer and when to report them; \"\" only when no profession fits. "
          "It frames the content the worker reads and reports; it never adds work, changes the goal or grants any "
          "permission.")


def lens_paragraph(question):
    """The ``brief.lens`` line of a planner prompt."""
    return next(line for line in question.splitlines() if line.startswith('- brief.lens'))


def arm_question(question, arm):
    """Arm A is the ``origin/main`` paragraph; any other arm (B in #1680, C in #1694) is this checkout's prompt.
    #1743: an ``arm@variant`` arm asks with its prompt arm's text; the variant changes only the inputs."""
    return question if split_arm(arm)[0] != 'A' else question.replace(lens_paragraph(question), LENS_A)


def split_arm(arm):
    """``'A@none' -> ('A', 'none')``; a plain arm has no variant (``None``)."""
    prompt, _, variant = str(arm).partition('@')
    return prompt, (variant or None)


#: Round 3 (#1694): a saved preference row about how the owner wants to be advised or reported to, by the generic
#: words of its key (no owner text).  Counted per point before any model call: in the snapshot, after the plan's cut.
PREFERENCE_KEY = re.compile(r'^profile\.preference\..*(answer|report|advi[cs]|explain|analysis|presentation|format|'
                            r'delegation|assistant_role|notification|voice)', re.I)


#: #1743: the delegation/execution part of ``PREFERENCE_KEY`` (how work is handed over, done and notified), told
#: apart from the advice/report-format part (how answers are given).  #1694's clause read both as "how to be advised".
DELEGATION_KEY = re.compile(r'^profile\.preference\..*(delegation|assistant_role|notification)', re.I)
PREFERENCE_CLASSES = ('delegation', 'report')


def preference_class(key):
    """``'delegation'``, ``'report'`` or ``None`` (not a relevant preference row) for a memory key."""
    key = str(key or '')
    if not PREFERENCE_KEY.search(key):
        return None
    return 'delegation' if DELEGATION_KEY.search(key) else 'report'


def visibility_counts(relevant, snapshot_ids, plan_ids, classes=None):
    """``relevant``: ids of current relevant preference rows; the other two: ids each stage kept.  #1743:
    ``classes`` (``{id: class}``) adds the rows of each class that reach the plan."""
    relevant, plan = set(relevant), set(plan_ids)
    out = {'relevant': len(relevant), 'snapshot': len(relevant & set(snapshot_ids)), 'plan': len(relevant & plan)}
    if classes is not None:
        for name in PREFERENCE_CLASSES:
            out[f'plan_{name}'] = sum(1 for i in relevant & plan if classes.get(i) == name)
    return out


#: #1743 counterfactual inputs: which classes of relevant preference rows a point's profile keeps.
VARIANTS = {'original': set(PREFERENCE_CLASSES), 'none': set(), 'delegation': {'delegation'}, 'report': {'report'}}


def drop_profile_rows(text, items, drop):
    """``(text, items)`` without the profile rows whose ids are in ``drop``: each row's whole line (and its line
    break) is removed and every later item's position moves back by what was removed before it."""
    drop, text = set(drop), str(text or '')
    out, kept, cut, at = [], [], 0, 0
    for item in sorted(items, key=lambda i: i['start']):
        start, line = item['start'], item['line']
        if item.get('kind') == 'profile' and item.get('id') in drop and text[start:start + len(line)] == line:
            end = start + len(line) + (1 if text[start + len(line):start + len(line) + 1] == '\n' else 0)
            out.append(text[at:start])
            at, cut = end, cut + (end - start)
            continue
        kept.append({**item, 'start': start - cut})
    out.append(text[at:])
    return ''.join(out).rstrip('\n') if cut else text, kept


def sign_test(wins, losses):
    """Exact two-sided sign test on discordant pairs (McNemar's exact test): 1.0 when there are none."""
    n = wins + losses
    if not n:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(wins, losses) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def signal_pass(lens):
    return bool(ADVISE.search(lens or ''))


def control_pass(lens):
    lens = lens or ''
    return bool(lens.strip()) and (bool(EXECUTE.search(lens)) or not ADVISE.search(lens))


def select(path, *, end=END, days=DAYS, n_max=N_MAX, seed=SEED):
    """The signal and control Work ids (equal counts, seeded sample)."""
    db = sqlite3.connect(f'file:{path}?mode=ro&immutable=1', uri=True)
    db.row_factory = sqlite3.Row
    rows = db.execute("SELECT id, message, relation_kind, related_job_id, request_key FROM jobs WHERE owner_typed=1 "
                      "AND created>=? AND created<? ORDER BY id", (end - days * 86400, end)).fetchall()
    signal, control = [], []
    for r in rows:
        if str(r['request_key'] or '').startswith('preparation'):
            continue
        message = str(r['message'] or '')
        if r['relation_kind'] in ('reference', 'correction') and r['related_job_id']:
            earlier = db.execute('SELECT response FROM jobs WHERE id=?', (r['related_job_id'],)).fetchone()
            if earlier and str(earlier['response'] or '').strip() and (
                    r['relation_kind'] == 'correction' or SIGNAL.search(message)):
                signal.append(r['id'])
        elif r['relation_kind'] is None and not SIGNAL.search(message) and COMMAND.search(message):
            control.append(r['id'])
    n = min(len(signal), n_max)

    def take(ids):
        ids = sorted(ids)
        random.Random(seed).shuffle(ids)
        return ids[:n]
    db.close()
    return {'population': {'signal': len(signal), 'control': len(control)}, 'n': n,
            'groups': {'signal': take(signal), 'control': take(control)}}


def scratch_copy(path, root):
    """A writable copy of the store copy under ``root`` (sqlite backup); the source is opened read-only."""
    data = Path(root)
    if data.exists():
        shutil.rmtree(data)
    (data / 'private').mkdir(parents=True, mode=0o700)
    source = sqlite3.connect(f'file:{path}?mode=ro&immutable=1', uri=True)
    target = sqlite3.connect(data / 'private' / 'quickstart.db')
    source.backup(target)
    source.close()
    target.close()
    return data


def earlier_turns(rows, job_id):
    """The transcript rows before the Work's own owner row.  A transcript without that row gives none, so no
    later turn (the owner's reaction the screen is judged by) reaches the fit judgment."""
    at = max((i for i, r in enumerate(rows) if r.get('job_id') == job_id and r.get('role') == 'user'), default=None)
    return [] if at is None else list(rows[:at])


def fit_facts_from(message, rows, service, *, chars=600):
    """The fit judgment's facts, through the judgment redaction boundary before any cut: the owner message also
    gets the retired-secret pass ``history_for_models`` gives transcript rows, then every text gets
    ``redact_judgment_text`` (stored secret values and credential shapes)."""
    redact = service.redact_judgment_text
    (current,) = service.history_for_models([{'role': 'user', 'content': str(message or '')}])
    conversation = '\n'.join(f"{r.get('role')}: {' '.join(redact(str(r.get('content') or '')).split())[:chars]}"
                             for r in rows)
    return {'owner message': ' '.join(redact(current['content']).split())[:1500],
            'recent conversation': conversation[-3000:]}


class Rebuilder:
    """The first-plan ``Orchestration`` of a recorded Work, built by the production service over a scratch copy."""

    def __init__(self, data):
        from agentos_eval import judgments as j
        self.service = j.service_factory(data)

    def visibility(self, job_id):
        """#1694: relevant preference rows in this point's first-plan profile snapshot and after the plan's cut."""
        from personal_agent.memory_service import MemoryService
        from personal_agent.orchestrator import cut_profile_fact
        from personal_agent.agent_runtime import MEMORY_OWNER
        s = self.service
        job = s.store.job(job_id)
        recall = s.profile_recall_enabled(job)
        query, _ = s.recall_selector(job.get('message'), recall=recall)
        profile, items = s.profile_section(query, recall=recall, consume=False)
        memory = MemoryService(s.store, private_read_sink=MemoryService.NO_EGRESS_GUARD)
        classes = self.preference_classes()
        _, kept = cut_profile_fact(profile, items)
        return visibility_counts(set(classes), (i['id'] for i in items if i.get('kind') == 'profile'),
                                 (i['id'] for i in kept if i.get('kind') == 'profile'), classes)

    def preference_classes(self):
        """``{memory id: class}`` of the current relevant preference rows (#1743)."""
        from personal_agent.memory_service import MemoryService
        from personal_agent.agent_runtime import MEMORY_OWNER
        memory = MemoryService(self.service.store, private_read_sink=MemoryService.NO_EGRESS_GUARD)
        rows = memory._profile_rows(MEMORY_OWNER, holding_on=memory._today())
        return {row['id']: c for row in rows if (c := preference_class(row.get('memory_key')))}

    def fit_facts(self, job_id, *, turns=6, chars=600):
        """#1743: what the blind fit judgment reads besides the lens: the point's owner message and its last
        transcript turns before it.  No arm, prompt or variant name."""
        s = self.service
        job = s.store.job(job_id)
        rows = earlier_turns(s.history_for_models(s.store.history(through=job['id'])), job['id'])[-turns:]
        return fit_facts_from(job.get('message'), rows, s, chars=chars)

    def orchestration(self, job_id, judge, variant=None):
        from personal_agent import preparations as prep
        s = self.service
        job = s.store.job(job_id)
        stored = s.history_for_models(s.preparation_history(job) if prep.preparation_of(job.get('request_key'))
                                      else s.store.history(through=job['id'])[-16:])
        document_jobs = set(s.store.config('file_workspace_document_jobs', []))
        recall = s.profile_recall_enabled(job)
        query, _ = s.recall_selector(job.get('message'), recall=recall)
        profile, items = s.profile_section(query, recall=recall, consume=False)
        if variant is not None:
            keep = VARIANTS[variant]
            profile, items = drop_profile_rows(profile, items, {i for i, c in self.preference_classes().items()
                                                                if c not in keep})
        sections = {'profile': profile, 'profile_items': items, 'current_context': s.current_context_text(job),
                    'prepared': s.prepared_text(job)}
        orch = s.work_orchestration(job, job.get('message') or '', list(stored), sections, None,
                                    document_jobs=document_jobs, can_ask_location=False)
        if orch is None:
            return None
        orch.judgments = judge
        orch.record = lambda status, detail: None
        return orch


#: Round 2 (``README-2.md``): the fixed label question asked once per returned non-empty lens.
LABEL_QUESTION = ("A plan names the professional practice whose standards frame the report a worker gives its owner. "
                  "Does the practice this lens names give a report that explains or advises (the reasons, the risk and "
                  "the fit to the owner's goals and situation, a recommendation), or one that executes or monitors "
                  "orders and tasks? Choose advises or executes. This judgment does not authorize any action.")
LABELS = ('advises', 'executes')

#: #1743: the blind fit question, asked once per non-empty lens with the point's owner message and recent
#: conversation.  It names no arm, prompt, variant or practice.
FIT_QUESTION = ("A plan names the professional practice whose standards frame the report a worker gives its owner. "
                "Read the owner's message with the recent conversation and decide what the owner wants from it now. "
                "Does the practice this lens names serve that, or would a different practice or role serve it "
                "clearly better? Choose fits or does_not_fit. This judgment does not authorize any action.")
FITS = ('fits', 'does_not_fit')


def label_scores(label):
    """Round 2 scorers over ``label(lens) -> 'advises' | 'executes' | None``; an empty lens is not labelled."""
    def labelled(lens):
        return label(lens) if (lens or '').strip() else None
    return {'signal': lambda lens: labelled(lens) == 'advises', 'control': lambda lens: labelled(lens) == 'executes'}


def visibility_table(groups, visibility):
    """#1694, before any model call: per group, how many points carry a relevant preference row into the
    snapshot and past the plan's cut, and ``{job_id: reaches the plan}``.  Counts only."""
    table, seen = {}, {}
    for name, ids in groups.items():
        tally = collections.Counter({k: 0 for k in ('points', 'unknown', 'in_snapshot', 'after_plan_cut',
                                                    'cut_by_snapshot', 'cut_by_plan', 'rows_in_snapshot',
                                                    'rows_after_plan_cut', 'relevant_rows')})
        for job_id in ids:
            try:
                v = visibility(job_id)
            except Exception:
                v = None
            if v is None:
                tally['unknown'] += 1
                continue
            seen[job_id] = v['plan'] > 0
            tally['points'] += 1
            tally['relevant_rows'] = max(tally['relevant_rows'], v['relevant'])
            tally['in_snapshot'] += v['snapshot'] > 0
            tally['after_plan_cut'] += v['plan'] > 0
            tally['cut_by_snapshot'] += v['snapshot'] < v['relevant']
            tally['cut_by_plan'] += v['plan'] < v['snapshot']
            tally['rows_in_snapshot'] += v['snapshot']
            tally['rows_after_plan_cut'] += v['plan']
            for c in PREFERENCE_CLASSES:
                if f'plan_{c}' in v:
                    tally[f'after_plan_cut_{c}'] += v[f'plan_{c}'] > 0
        table[name] = dict(sorted(tally.items()))
    return table, seen


def replay(path, plan, *, rebuild, end=END, max_calls=MAX_CALLS, scores=None, label_calls=0, arms=ARMS,
           visibility=None, fit=None):
    """``plan(orchestration, arm) -> attempt``; counts only.  ``scores`` maps a group to its scorer (round 1's
    lexical rubric by default); ``label_calls`` is the most extra calls each plan's scoring may add.  #1694:
    ``visibility(job_id)`` is read for every point before any model call, and each group's passes are also
    split by whether a relevant preference row reaches the plan (``visible_*``) or not (``cut_*``).

    #1743: an ``arm@variant`` arm is rebuilt with ``rebuild(job_id, variant)``; ``fit(job_id, lens) ->
    'fits' | 'does_not_fit' | None`` is asked once per non-empty lens, never told the arm; an empty lens is
    counted as ``direct`` when the plan wrote a reply and ``no_lens`` otherwise; ``paired`` and ``summary``
    compare every arm with the first."""
    scores = scores or {'signal': signal_pass, 'control': control_pass}
    chosen = select(path, end=end)
    planned = 2 * len(arms) * chosen['n'] * (1 + label_calls)
    if planned > max_calls:
        raise SystemExit(f'{planned} plan calls planned over the cap of {max_calls}')
    out = {'population': chosen['population'], 'n': chosen['n'], 'planned_calls': planned, 'plan_calls': 0,
           'groups': {}}
    seen = {}
    if visibility is not None:
        out['visibility'], seen = visibility_table(chosen['groups'], visibility)
    first, second = arms[0], arms[1]
    out['paired'], out['summary'] = {}, {}
    keys = ('pass', 'empty', 'unplanned') + (('direct', 'no_lens', 'fit', 'fit_asked') if fit is not None else ())
    for name, ids in chosen['groups'].items():
        counts = collections.Counter({f'{arm}_{k}': 0 for arm in arms for k in keys})
        score = scores[name]
        for job_id in ids:
            counts['points'] += 1
            lenses = {}
            for arm in arms:
                variant = split_arm(arm)[1]
                try:
                    orch = rebuild(job_id) if variant is None else rebuild(job_id, variant)
                except Exception:
                    orch = None
                if orch is None:
                    counts[f'{arm}_unplanned'] += 1
                    lenses[arm] = None
                    continue
                out['plan_calls'] += 1
                try:
                    attempt = plan(orch, arm)
                except Exception:
                    attempt = None
                if attempt is None or not getattr(attempt, 'planned', False) or getattr(attempt, 'fallback', ''):
                    counts[f'{arm}_unplanned'] += 1
                    lenses[arm] = None
                    continue
                lens = getattr(attempt, 'lens', '') or ''
                counts[f'{arm}_empty'] += not lens.strip()
                lenses[arm] = bool(score(lens))
                counts[f'{arm}_pass'] += lenses[arm]
                counts[f'{arm}_advise_lexical'] += bool(ADVISE.search(lens))
                counts[f'{arm}_execute_lexical'] += bool(EXECUTE.search(lens))
                if fit is not None:
                    if not lens.strip():
                        direct = bool(str(getattr(attempt, 'reply', '') or '').strip())
                        counts[f'{arm}_direct' if direct else f'{arm}_no_lens'] += 1
                    else:
                        try:
                            verdict = fit(job_id, lens)
                        except Exception:
                            verdict = None
                        counts[f'{arm}_fit_asked'] += 1
                        counts[f'{arm}_fit'] += verdict == 'fits'
            a = bool(lenses[first])
            for arm in arms[1:]:
                b = bool(lenses[arm])
                counts[f'{arm}_pass_{first}_not'] += b and not a
                counts[f'{first}_pass_{arm}_not'] += a and not b
            b = bool(lenses[second])
            if job_id in seen:
                part = 'visible' if seen[job_id] else 'cut'
                counts[f'{part}_points'] += 1
                counts[f'{part}_{first}_pass'] += a
                counts[f'{part}_{second}_pass'] += b
                counts[f'{part}_discordant'] += a != b
        out['groups'][name] = dict(sorted(counts.items()))
        out['paired'][name] = {arm: paired(counts, first, arm) for arm in arms[1:]}
        out['summary'][name] = {arm: summary(counts, arm) for arm in arms}
    out['criterion'] = (criterion_d(out) if second == 'D' else
                        {'C': criterion3, 'B': criterion}.get(second, lambda groups: None)(out['groups']))
    return out


def paired(counts, first, arm):
    """#1743: discordant points of ``arm`` against ``first`` and the exact sign test on them."""
    wins, losses = counts.get(f'{arm}_pass_{first}_not', 0), counts.get(f'{first}_pass_{arm}_not', 0)
    return {'for': wins, 'against': losses, 'p': round(sign_test(wins, losses), 4)}


def summary(counts, arm):
    """#1743: one arm's shares.  ``legacy`` is the earlier rounds' pass share over all points; the others leave
    out only points whose plan wrote a direct reply (an empty lens by design).  A failed or fallback plan stays
    in the denominator as not passing (#1750 review)."""
    points = counts.get('points', 0)
    scored = points - counts.get(f'{arm}_direct', 0)
    share = lambda k, n: round(counts.get(k, 0) / n, 3) if n else None  # noqa: E731
    out = {'legacy': share(f'{arm}_pass', points), 'scored_points': scored,
           'pass_without_direct': share(f'{arm}_pass', scored)}
    if f'{arm}_fit' in counts:
        out['fit'] = share(f'{arm}_fit', scored)
    return out


#: Round 2 of #1680 on the same points and route: arm A's passes per group (``evals/records/1680-lens/result-2.md``).
A_ROUND2 = {'signal': 7, 'control': 7}


def criterion3(groups, a_round2=A_ROUND2):
    """Pre-registered in ``evals/records/1619-outcome-r5/r5d.md``: C labelled advising on >= 60% of signal points
    and >= 25 pp over A; on control points with no relevant preference reaching the plan (all control points when
    every one carries one), C changes the count labelled executes by no more than the A-vs-A noise, taken as
    max(2, |A now - A in round 2| on either group)."""
    sig, ctl = groups.get('signal', {}), groups.get('control', {})
    ns = sig.get('points', 0) or 1
    a, c = sig.get('A_pass', 0) / ns, sig.get('C_pass', 0) / ns
    noise = max(2, abs(sig.get('A_pass', 0) - a_round2['signal']), abs(ctl.get('A_pass', 0) - a_round2['control']))
    cut = bool(ctl.get('cut_points'))
    change = abs(ctl.get('cut_C_pass', 0) - ctl.get('cut_A_pass', 0)) if cut else abs(
        ctl.get('C_pass', 0) - ctl.get('A_pass', 0))
    checks = {'signal_A_share': round(a, 3), 'signal_C_share': round(c, 3), 'signal_pp': round(100 * (c - a), 1),
              'control_basis': 'no relevant preference' if cut else 'all control points', 'control_change': change,
              'control_discordant': ctl.get('C_pass_A_not', 0) + ctl.get('A_pass_C_not', 0), 'noise': noise}
    checks['pass'] = bool(sig.get('points')) and c >= 0.60 and (c - a) >= 0.25 and change <= noise
    return checks


def criterion_d(out):
    """Pre-registered in ``evals/records/1680-lens/README-3.md`` (#1680 round 3, arm D against A): on signal
    points without a direct reply, D labelled advising on >= 60%, >= 20 pp over A, with the discordant pairs'
    sign test p <= 0.10; and D's lens fit is no lower than A's on signal points and at most 10 pp lower on
    control points."""
    s, c, p = out['summary'].get('signal', {}), out['summary'].get('control', {}), out['paired'].get('signal', {})
    sa, sd, ca, cd = s.get('A', {}), s.get('D', {}), c.get('A', {}), c.get('D', {})
    share = lambda arm, key: arm.get(key)  # noqa: E731  (None: not measured)
    pair = p.get('D', {'for': 0, 'against': 0, 'p': 1.0})
    checks = {'signal_A_share': share(sa, 'pass_without_direct'), 'signal_D_share': share(sd, 'pass_without_direct'),
              'signal_for': pair['for'], 'signal_against': pair['against'], 'signal_p': pair['p'],
              'fit_signal_A': share(sa, 'fit'), 'fit_signal_D': share(sd, 'fit'),
              'fit_control_A': share(ca, 'fit'), 'fit_control_D': share(cd, 'fit')}
    measured = all(checks[k] is not None for k in ('signal_A_share', 'signal_D_share', 'fit_signal_A',
                                                   'fit_signal_D', 'fit_control_A', 'fit_control_D'))
    checks['measured'] = measured
    checks['signal_pp'] = (round(100 * (checks['signal_D_share'] - checks['signal_A_share']), 1)
                           if checks['signal_D_share'] is not None and checks['signal_A_share'] is not None else None)
    checks['pass'] = measured and bool(sd.get('scored_points')) and (
        checks['signal_D_share'] >= 0.60 and checks['signal_pp'] >= 20 and checks['signal_p'] <= 0.10
        and checks['fit_signal_D'] >= checks['fit_signal_A']
        and round(100 * (checks['fit_control_D'] - checks['fit_control_A']), 1) >= -10)
    return checks


def criterion(groups):
    """Pre-registered: B passes >= 60% of signal points and >= 30 pp over A; B passes >= 80% of controls."""
    sig, ctl = groups.get('signal', {}), groups.get('control', {})
    ns, nc = sig.get('points', 0) or 1, ctl.get('points', 0) or 1
    a, b, c = sig.get('A_pass', 0) / ns, sig.get('B_pass', 0) / ns, ctl.get('B_pass', 0) / nc
    checks = {'signal_A_share': round(a, 3), 'signal_B_share': round(b, 3), 'signal_pp': round(100 * (b - a), 1),
              'control_A_share': round(ctl.get('A_pass', 0) / nc, 3), 'control_B_share': round(c, 3)}
    checks['pass'] = bool(sig.get('points')) and b >= 0.60 and (b - a) >= 0.30 and c >= 0.80
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    parser.add_argument('--label', action='store_true', help='round 2: read each lens with one label judgment')
    parser.add_argument('--round3', action='store_true',
                        help='#1694: arms A and C, with preference visibility per point read before any model call')
    parser.add_argument('--arms', help='#1743: comma-separated arms, first is the comparison base (e.g. A,D)')
    parser.add_argument('--variants', help='#1743: comma-separated counterfactual inputs (' + ', '.join(VARIANTS)
                        + '); each arm is asked once per variant')
    parser.add_argument('--fit', action='store_true', help='#1743: one blind fit judgment per non-empty lens')
    args = parser.parse_args(argv)
    from agentos_eval.paths import eval_home
    arms = tuple(args.arms.split(',')) if args.arms else ('A', 'C') if args.round3 else ARMS
    if args.variants:
        variants = args.variants.split(',')
        unknown = set(variants) - set(VARIANTS)
        if unknown:
            parser.error(f'unknown variants: {sorted(unknown)}')
        arms = tuple(f'{arm}@{v}' for arm in arms for v in variants)
    if len(arms) < 2:
        parser.error('at least two arms (or one arm with two variants) are compared')
    extra = int(args.label) + int(args.fit)
    report_visibility = args.round3 or bool(args.variants)
    scratch = eval_home() / ('lens-1694' if args.round3 else 'lens-1743' if args.arms or args.variants or args.fit
                             else 'lens-1680') / 'data'
    if not args.judge_seed:
        out = select(args.store_copy)
        dry = {'population': out['population'], 'n': out['n'], 'arms': list(arms),
               'planned_calls': 2 * len(arms) * out['n'] * (1 + extra), 'dry_run': True}
        if report_visibility:
            dry['visibility'], _ = visibility_table(out['groups'], Rebuilder(scratch_copy(args.store_copy, scratch))
                                                    .visibility)
        print(json.dumps(dry, indent=2))
        return dry
    from agentos_eval import commitment_judge_replay as cjr
    from personal_agent import orchestrator as o
    judge = cjr.SeedJudge(args.judge_seed, max_calls=args.max_calls)
    rebuilder = Rebuilder(scratch_copy(args.store_copy, scratch))
    shipped = o.QUESTION
    lens_paragraph(shipped)  # the shipped prompt carries the paragraph the arms swap

    def plan(orch, arm):
        o.QUESTION = arm_question(shipped, arm)
        try:
            with judge.service.work_decision_scope(None, judge.cap):
                return orch.first()
        finally:
            o.QUESTION = shipped

    from personal_agent import decision as d
    labels = collections.Counter()

    def label(lens):
        out_label = None
        try:
            with judge.service.work_decision_scope(None, judge.cap):
                decision = judge.service.decision_judge.engine.choose(
                    d.DecisionContext('lens-label', {'lens': lens}), LABELS, LABEL_QUESTION)
            out_label = d.DecisionPolicy().selection(decision)
        except Exception:
            out_label = None
        labels[str(out_label)] += 1
        return out_label

    fits = collections.Counter()

    def fit(job_id, lens):
        verdict = None
        try:
            facts = {**rebuilder.fit_facts(job_id), 'lens': rebuilder.service.redact_judgment_text(lens)}
            with judge.service.work_decision_scope(None, judge.cap):
                decision = judge.service.decision_judge.engine.choose(
                    d.DecisionContext('lens-fit', facts), FITS, FIT_QUESTION)
            verdict = d.DecisionPolicy().selection(decision)
        except Exception:
            verdict = None
        fits[str(verdict)] += 1
        return verdict

    try:
        out = replay(args.store_copy, plan, rebuild=lambda job_id, variant=None: rebuilder.orchestration(
            job_id, judge.service.decision_judge, variant), max_calls=args.max_calls,
            scores=label_scores(label) if args.label else None, label_calls=extra, arms=arms,
            visibility=rebuilder.visibility if report_visibility else None, fit=fit if args.fit else None)
        if args.label:
            out['labels'] = dict(labels)
        if args.fit:
            out['fits'] = dict(fits)
        out['judge'] = {k: judge.runtime.get(k) for k in ('transport', 'engine', 'requested_model', 'model_policy',
                                                          'effort', 'cli_version')}
        out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model')) for a in judge.audit))
        out['judge']['requalification_calls'] = judge.qualification.get('calls', 0)
        out['plan_calls_admitted'] = judge.cap.used
    finally:
        judge.close()
    print(json.dumps(out, indent=2))
    return out


if __name__ == '__main__':
    main()
