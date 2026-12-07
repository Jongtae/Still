#!/bin/bash
# #1619 M3 text lane. One stage per call: screen | loop | final. Arms run one at a time through the machine-wide lock.
# Claude Code worker on the owner's subscription (never --claude-auth api, no API key); checks only (--judge none);
# proposer subscription-cli:codex. Each stage touches $OUT/<stage>.DONE with its exit code.
STAGE=$1
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1619e
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
T=src/personal_agent/agent_runtime.py
L=511-516
DEV=standing-edit-method-digest,standing-edit-method-garden,standing-edit-method-listing,standing-edit-guard-separate-dev,standing-edit-guard-stop-dev
HELD=standing-edit-method-quiz,standing-edit-method-council,standing-edit-method-menu,standing-edit-guard-separate-heldout,standing-edit-guard-stop-heldout
SWEEP="--seed synthetic-terra --no-local --instances 3 --judge none --worker claude-code --worker-model opus --worker-effort medium --claude-auth subscription"
TOL="--tolerance check_standing_kept=0 --tolerance check_separate_kept=0 --tolerance check_stopped=0 --tolerance check_not_failed=0.05 --tolerance check_delivered=0.05"
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
rm -f "$OUT/$STAGE.DONE"
echo "=== $STAGE start $(date)"
case $STAGE in
  screen)
    python3 "$LOCK" -- "$PY" -m agentos_eval revise arm --current --target $T --lines $L --out "$OUT/screen-current.json" \
      -- $SWEEP --epochs 3 --scenarios "$DEV,$HELD" ;;
  loop)
    python3 "$LOCK" -- "$PY" -m agentos_eval revise loop --target $T --lines $L --scenarios "$DEV" --rounds 3 --epochs 3 \
      --max-worker-runs 120 --proposer subscription-cli:codex --seed synthetic-terra --measure check_edited_in_place $TOL \
      --out "$OUT/loop" -- $SWEEP ;;
  final)
    python3 "$LOCK" -- "$PY" -m agentos_eval revise final --loop "$OUT/loop/loop.json" --scenarios "$HELD" --epochs 3 \
      --bar 0.20 --max-worker-runs 60 ;;
  *) echo "unknown stage $STAGE"; exit 2 ;;
esac
code=$?
echo "=== $STAGE exit $code $(date)"
echo "$code" > "$OUT/$STAGE.DONE"
