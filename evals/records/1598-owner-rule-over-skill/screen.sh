#!/bin/bash
# #1598 screening: `revise arm --current` on the committed SKILL_LOAD_DESCRIPTION (lines 609-613), dev and held-out.
# Subscription routes only (codex worker, judge subscription-cli:codex): no API key, 0 USD. Through the machine lock.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1598
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
SC=owner-rule-entry-vwap,owner-rule-leave-walk,owner-rule-pick-two-points,owner-rule-guard-leave-limits,owner-rule-confirm-two-of-three,owner-rule-count-mentions,owner-rule-order-gate,owner-rule-guard-check-limits
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
echo "=== screen start $(date)"
python3 "$LOCK" -- "$PY" -m agentos_eval revise arm --current --target src/personal_agent/agent_runtime.py --lines 609-613 \
  --out "$OUT/screen-current.json" -- --seed synthetic-terra --no-local --instances 3 --epochs 3 \
  --judge subscription-cli:codex --max-judge-calls 60 \
  --worker codex --worker-model gpt-6.2-sol --worker-effort medium --scenarios "$SC"
echo "=== screen exit $? $(date)"
touch "$OUT/DONE"
