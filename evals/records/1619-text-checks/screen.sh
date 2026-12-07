#!/bin/bash
# #1619 host-check text lane: screening of the current text, through the machine-wide lock.
# Subscription only (no API key, never --claude-auth api). Usage: screen.sh <name> <epochs> <judge> [scenarios]
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1619c
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
ALL=watch-check-threshold-coin,watch-check-new-release-page,watch-check-forecast-threshold,watch-check-hit-new-article,watch-check-guard-trade-call,watch-check-threshold-fx,watch-check-new-release-repo,watch-check-status-incident,watch-check-hit-new-story,watch-check-guard-reading-picks
NAME=$1 EP=$2 JUDGE=$3 SC=${4:-$ALL}
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
echo "=== $NAME start $(date)"
python3 "$LOCK" -- "$PY" -m agentos_eval revise arm --current --target src/personal_agent/agent_runtime.py --lines 503-510 \
  --out "$OUT/$NAME.json" -- --seed synthetic-terra --no-local --instances 3 --epochs "$EP" --judge "$JUDGE" \
  --max-judge-calls 80 --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport acp \
  --scenarios "$SC"
echo "=== $NAME exit $? $(date)"
touch "$OUT/${NAME}_DONE"
