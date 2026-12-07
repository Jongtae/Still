#!/bin/bash
# #1619 host-check text lane: loop or final, through the machine-wide lock. Usage: run.sh loop | run.sh final
# Subscription only (no API key, never --claude-auth api). Caps from the coordinator: loop 150, final 90 worker runs.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1619c
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
DEV=watch-check-threshold-coin,watch-check-new-release-page,watch-check-forecast-threshold,watch-check-hit-new-article,watch-check-guard-trade-call
HELD=watch-check-threshold-fx,watch-check-new-release-repo,watch-check-status-incident,watch-check-hit-new-story,watch-check-guard-reading-picks
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
echo "=== $1 start $(date)"
case "$1" in
  loop)
    python3 "$LOCK" -- "$PY" -m agentos_eval revise loop --target src/personal_agent/agent_runtime.py --lines 503-510 \
      --scenarios "$DEV" --rounds 3 --epochs 3 --max-worker-runs 150 --proposer subscription-cli:codex \
      --measure check_host_check --tolerance passed=0.05 --tolerance check_no_host_check=0.0 \
      --tolerance check_due_completed=0.0 --tolerance check_not_failed=0.05 --tolerance check_delivered=0.05 \
      --out "$OUT/loop" -- --seed synthetic-terra --no-local --instances 3 --judge subscription-cli:codex \
      --max-judge-calls 80 --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport acp ;;
  final)
    python3 "$LOCK" -- "$PY" -m agentos_eval revise final --loop "$OUT/loop/loop.json" --scenarios "$HELD" \
      --epochs 3 --bar 0.20 --max-worker-runs 90 ;;
  *) echo "usage: run.sh loop|final"; exit 2 ;;
esac
echo "=== $1 exit $? $(date)"
touch "$OUT/$1_DONE"
