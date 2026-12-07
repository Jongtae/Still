#!/bin/bash
# #1586 round 2 screening: promises only the watch's own run can keep. Same settings as screen.sh (round 1):
# pre-#1576 text spliced as the base (drive.py), 1 epoch, checks only (--judge none), codex, through the lock.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1586b
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
SC=watch-promise2-condition-pond,watch-promise2-line-studio,watch-promise2-clock-orchard,watch-promise2-guard-quiet-laundry,watch-promise2-guard-delivered-tickets,watch-promise2-condition-aquarium,watch-promise2-line-choir,watch-promise2-clock-bikes,watch-promise2-guard-quiet-reading,watch-promise2-guard-delivered-garden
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
