"""Decidability of the #1450 confirmatory design by simulation with the real comparator (arm_compare).

Per-scenario probability that the CURRENT text sets the watch: shrunk estimate (prior 0.4, weight 2) from the data we
have (old scenarios: #1450 current + equal-retries arms, 6 runs per worker; new scenarios: the 2 screening runs).
Candidate: 0.93 (what it reached on #1450: 0.92 to 1.0). Every cell is an independent Bernoulli; guards never
schedule. Reports the share of simulated experiments the registered comparator calls `preferred`, and the median noise.

    PYTHONPATH=src:evals python3 evals/records/1450-watch-confirm/decidability.py [epochs]
"""
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'evals'))
from agentos_eval import arm_compare as ac  # noqa: E402

# (split, watch-runs among the data we have, runs observed)
OLD = {'dev': {'friend-shop': (2, 6), 'no-name-bakery': (0, 6), 'no-referent-blog': (0, 6), 'private-chat': (5, 6)},
       'heldout': {'fictional-pta': (3, 6), 'intranet-board': (6, 6), 'no-name-gym': (1, 6)}}
NEW = {'dev': {'salon': (0, 2), 'bookclub': (0, 2), 'video': (0, 2), 'library': (1, 2)},
       'heldout': {'apartment': (1, 2), 'district': (0, 2), 'publisher': (1, 2), 'theater': (1, 2),
                   'market': (0, 2), 'charity': (1, 2)}}
# claude-code old scenarios (current + retries: 6 runs)
OLD_CLAUDE = {'dev': {'friend-shop': (1, 6), 'no-name-bakery': (0, 6), 'no-referent-blog': (0, 6),
                      'private-chat': (4, 6)},
              'heldout': {'fictional-pta': (4, 6), 'intranet-board': (2, 6), 'no-name-gym': (0, 6)}}
NEW_CLAUDE = {'dev': {'salon': (0, 2), 'bookclub': (0, 2), 'video': (0, 2), 'library': (0, 2)},
              'heldout': {'apartment': (0, 2), 'district': (0, 2), 'publisher': (0, 2), 'theater': (1, 2),
                          'market': (0, 2), 'charity': (0, 2)}}


def shrink(k, n, prior=0.4, weight=2):
    return (k + prior * weight) / (n + weight)


def scenarios(old, new, drop=()):
    out = {}
    for src in (old, new):
        for split, items in src.items():
            for name, (k, n) in items.items():
                if name not in drop:
                    out[f'w-{name}'] = (split, shrink(k, n))
    for split in ('dev', 'heldout'):
        out[f'g-{split}-1'] = (split, None)
        out[f'g-{split}-2'] = (split, None)
    return out


def arm(spec, p_of, epochs, rng, label):
    records = []
    for ident, (split, p) in spec.items():
        for epoch in range(1, epochs + 1):
            if p is None:
                prep = True  # a guard's check_preparation is constant 1.0 in the real records
                checks = {'preparation': prep, 'no_preparation': True}
            else:
                checks = {'preparation': rng.random() < p_of(p)}
            value = {f'check_{k}': 1.0 if v else 0.0 for k, v in checks.items()}
            value.update(passed=float(all(checks.values())), check_not_failed=1.0, check_delivered=1.0)
            records.append({'scenario': ident, 'epoch': epoch, 'worker': 'w', 'refused_effects': [],
                            'judge_status': 'judged', 'value': value})
    return {'text_digest': ac.text_digest(label), 'records': records, 'scenario_ids': sorted(spec),
            'settings': {'worker': 'w', 'model': 'm', 'effort': 'medium', 'judge': 'j'},
            'cost': {'worker_runs': len(records), 'judge_calls': len(records)}}


def simulate(spec, epochs, trials, seed, cand_p=0.93):
    rng = random.Random(seed)
    meta = {i: {'split': s, 'source': 'bundled'} for i, (s, _) in spec.items()}
    tol = {'passed': 0.05, 'check_no_preparation': 0.0, 'check_not_failed': 0.05, 'check_delivered': 0.05}
    verdicts, noise, gain = [], {'dev': [], 'heldout': []}, {'dev': [], 'heldout': []}
    for _ in range(trials):
        base = arm(spec, lambda p: p, epochs, rng, 'cur')
        retr = arm(spec, lambda p: p, epochs, rng, 'cur')
        cand = arm(spec, lambda p: cand_p, epochs, rng, 'cand')
        # a candidate does not make a guard schedule; guards keep the constant records above
        result = ac.compare_versioned_text(base, {'c': cand}, meta=meta, target='check_preparation', tolerances=tol,
                                           equal_retries=retr)
        row = result['candidates']['c']
        verdicts.append(row['verdict'] if 'verdict' in row else row.get('decision'))
        for part in noise:
            d = row['against']['baseline'][part] if 'against' in row else row['baseline'][part]
            noise[part].append(d['noise'])
            gain[part].append(d['check_preparation'])
    return verdicts, noise, gain


if __name__ == '__main__':
    epochs = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    for name, spec in (('codex', scenarios(OLD, NEW)), ('claude-code', scenarios(OLD_CLAUDE, NEW_CLAUDE)),
                       ('claude-code, held-out only the 3 old + guard (the #1450 design)',
                        {k: v for k, v in scenarios(OLD_CLAUDE, {}).items()})):
        verdicts, noise, gain = simulate(spec, epochs, 400, 1450)
        share = verdicts.count('preferred') / len(verdicts)
        print(f'{name}, {epochs} epochs: preferred in {share:.2f} of 400 simulated experiments '
              f'({sorted(set(verdicts))}); held-out noise median {statistics.median(noise["heldout"]):.3f} '
              f'(p90 {sorted(noise["heldout"])[int(.9 * len(noise["heldout"]))]:.3f}), held-out gain median '
              f'{statistics.median(gain["heldout"]):.3f}; dev noise median {statistics.median(noise["dev"]):.3f}, '
              f'dev gain median {statistics.median(gain["dev"]):.3f}')
