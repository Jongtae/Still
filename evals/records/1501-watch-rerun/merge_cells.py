"""Replace an arm's ungraded cells (judge_error / budget_refused) with fresh 1-epoch runs of the same scenario.

Pre-registered in README.md (#1501). The method now lives in `agentos_eval/merge_cells.py` (#1578), which the
automatic revision loop also uses. Usage (with PYTHONPATH including evals/):
    python3 merge_cells.py BASE.json PATCH.json OUT.json
"""
import sys

from agentos_eval.merge_cells import main

if __name__ == '__main__':
    main(*sys.argv[1:4])
