"""#1586 driver: the existing revise tooling with the pre-#1576 text as the base (no new eval logic).

The `revise loop` / `revise arm` CLI reads the committed text as the base; the APIs take ``base_text``
(`arm_run.run_arm`, `revise_loop.run_loop`) so the arms splice the pre-#1576 text into the `git archive`
copy without editing the working tree's product text.

    drive.py screen <out.json> <scenario ids> <epochs> -- <sweep args>
    drive.py loop <out folder> <dev ids> <max worker runs> <proposer> -- <sweep args>
    drive.py hand <out.json> <loop folder> <held-out ids> <epochs>
"""
import json
import sys
from pathlib import Path

from agentos_eval import arm_run, merge_cells, revise, revise_loop
from agentos_eval import scenarios as scenario_module
from agentos_eval.arm_compare import text_digest
from agentos_eval.cli import DEFAULT_TOLERANCES  # the `revise loop` CLI default

HERE = Path(__file__).resolve().parent
TARGET = 'src/personal_agent/prompts/watch_notify.md'
PRE = (HERE / 'pre-1576.txt').read_text(encoding='utf-8')
HAND = (HERE / 'hand-1576.txt').read_text(encoding='utf-8')


def _rest(argv):
    i = argv.index('--')
    return argv[:i], argv[i + 1:]


def main(argv):
    action, args = argv[0], argv[1:]
    if action == 'screen':
        (out, ids, epochs), sweep = _rest(args)
        sweep = [*sweep, '--scenarios', ids, '--epochs', epochs]
        print(arm_run.run_arm(sweep, target=TARGET, base_text=PRE, out=Path(out)))
    elif action == 'loop':
        (out, ids, cap, proposer), sweep = _rest(args)
        target = {'path': TARGET, 'lines': None, 'text': PRE, 'digest': text_digest(PRE)}
        print(revise_loop.run_loop(
            target=target, sweep_args=sweep, dev_ids=ids.split(','), scenarios=scenario_module.load(),
            rounds=3, epochs=3, max_worker_runs=int(cap),
            generate_factory=lambda: revise.make_generate(proposer),
            forbidden=revise.forbidden_ids(), out=Path(out), measure='passed', tolerances=dict(DEFAULT_TOLERANCES),
            compose=False))
    elif action == 'hand':
        # The hand fix (#1576, current main) as one more candidate arm on the pre-#1576 base, with the
        # loop's sweep settings, scenarios and epochs; ungraded cells replaced once as the loop does.
        out, loop_dir, ids, epochs = args
        loop = json.loads((Path(loop_dir) / 'loop.json').read_text(encoding='utf-8'))
        folder = Path(out).parent / 'hand-candidate'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'hand.txt').write_text(HAND, encoding='utf-8', newline='')
        (folder / 'hand.json').write_text(json.dumps({
            'schema': 'revision-candidate/1', 'label': 'hand', 'scope': 'general', 'target_path': TARGET,
            'lines': None, 'base_digest': text_digest(PRE), 'candidate_digest': text_digest(HAND),
            'summary': 'hand fix #1576 (current main)', 'parents': []}, indent=2) + '\n', encoding='utf-8')
        sweep = revise_loop._scenario_args(loop['sweep_args'], ids.split(','), int(epochs))
        path = arm_run.run_arm(sweep, candidate=folder / 'hand.txt', base_text=PRE, out=Path(out))
        arm = json.loads(Path(path).read_text(encoding='utf-8'))
        pending = merge_cells.ungraded_scenarios(arm)
        if pending:
            patch = arm_run.run_arm(revise_loop._scenario_args(loop['sweep_args'], pending, 1),
                                    candidate=folder / 'hand.txt', base_text=PRE,
                                    out=Path(out).with_name('hand-regrade.json'))
            merged, replaced, _ = merge_cells.merge_cells(arm, json.loads(Path(patch).read_text(encoding='utf-8')))
            if replaced:
                Path(out).with_name('hand-merged.json').write_text(json.dumps(merged, indent=2) + '\n',
                                                                    encoding='utf-8')
        print(path)
    else:
        raise SystemExit('unknown action')


if __name__ == '__main__':
    main(sys.argv[1:])
