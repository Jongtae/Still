#!/bin/bash
# #1586 round 3 screening: promises that fall due at the watch's SECOND run (wait_due "run": 2, #1592). Same settings as rounds 1-2:
# pre-#1576 text spliced as the base (drive.py), 1 epoch, checks only (--judge none), codex, through the lock.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1586c
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
SC=watch-promise3-second-check-pier,watch-promise3-clock-rink,watch-promise3-event-mill,watch-promise3-guard-quiet-dock,watch-promise3-guard-delivered-kiln,watch-promise3-second-check-tram,watch-promise3-clock-pool,watch-promise3-event-press,watch-promise3-guard-quiet-loft,watch-promise3-guard-delivered-quarry
TAG=${1:-screen-pre}
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
echo "=== $TAG start $(date)"
python3 "$LOCK" -- "$PY" "$WT/evals/records/1586-watch-notify-pilot/drive.py" screen "$OUT/$TAG.json" "${SC2:-$SC}" 1 -- \
  --seed synthetic-terra --no-local --instances 3 --judge none \
  --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport acp
echo "=== $TAG exit $? $(date)"
touch "$OUT/${TAG}_DONE"
