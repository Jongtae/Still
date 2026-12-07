#!/bin/bash
# #1586 screening: can the sandbox reach the watch notify judgment, and does the pre-#1576 text fail?
# Pre-#1576 text spliced as the base (drive.py), 1 epoch, checks only (--judge none), codex, through the lock.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1586
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
SC=watch-promise-plan-greenhouse,watch-promise-first-report-library,watch-promise-baseline-market,watch-promise-guard-bakery,watch-promise-plan-shuttle,watch-promise-first-report-club,watch-promise-baseline-parcel,watch-promise-guard-parking
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
echo "=== screen start $(date)"
python3 "$LOCK" -- "$PY" "$WT/evals/records/1586-watch-notify-pilot/drive.py" screen "$OUT/screen-pre.json" "$SC" 1 -- \
  --seed synthetic-terra --no-local --instances 3 --judge none \
  --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport acp
echo "=== screen exit $? $(date)"
touch "$OUT/SCREEN_DONE"
