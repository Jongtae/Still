# #1796 decision contract: declared premises vs carried keys

Evidence class: a model-free fixture observation of this checkout. It uses a scripted model, a temporary store and a fake clock. No model was called.

Harness: `evals/premise_change_1785.py` (#1785, SPAB-01), 3 scenarios.

- `carried.json`: no premises are declared, which is #1785's behaviour.
- `declared.json` (`--declared`): the scripted AI declares premises with `schedule_preparation premises`. The dependent row names its fact. The unrelated row was set up in a Work that carried the fact, and it declares `none`.

| | dependent_told | repeat_told | unrelated_told | carried_unrelated_told (over-flag) |
|---|---|---|---|---|
| carried keys | 3/3 | 0 | 0 | **3/3** |
| declared premises | 3/3 | 0 | 0 | **0/3** |

Rerun from the checkout:

    PYTHONPATH=src:tests python evals/premise_change_1785.py --out evals/records/1796-decision-contract/carried.json
    PYTHONPATH=src:tests python evals/premise_change_1785.py --declared --out evals/records/1796-decision-contract/declared.json

The cut depends on the AI declaring premises. How often a real model does that is not observed here.
