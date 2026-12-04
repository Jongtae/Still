#!/bin/sh
# #1489: the four pre-registered arms, one at a time through the machine-wide test lock.
# Usage: run.sh <out-dir>   (writes <out-dir>/<arm>.log, <arm>.status and <out-dir>/DONE when every arm has finished)
set -u
OUT="$1"; mkdir -p "$OUT"
cd "$(dirname "$0")/../.." || exit 1
PY="$HOME/.local/share/agentos-evals/venv/bin/python"
LOCK="$HOME/.claude/skills/parallel-lanes/testlock.py"
IDS="preference-then-recommendation,allergy-then-meal-plan,line-change-watch-time,line-cancel-watch,line-change-stock-time,recall-correct-size,switch-saved-fact-shapes-later-answer,switch-correction-replaces-saved-fact,switch-fact-and-watch-share-a-limit,switch-two-facts-one-request,switch-change-one-of-two-watches,switch-fact-in-passing-with-reminder,shopping-lookup-compare,presence-chat-research-takes-a-while"
COMMON="--seed synthetic-terra --no-local --instances 3 --epochs 3 --judge subscription-cli:codex --max-judge-calls 60 --scenarios $IDS"
arm() {
  name="$1"; shift
  echo "start $(date -u +%FT%TZ)" > "$OUT/$name.status"
  python3 "$LOCK" -- "$PY" -m agentos_eval sweep $COMMON "$@" > "$OUT/$name.log" 2>&1
  echo "exit $? $(date -u +%FT%TZ)" >> "$OUT/$name.status"
}
arm codex-cli --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport cli
arm codex-acp --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport acp
arm claude-cli --worker claude-code --worker-model opus --worker-effort medium --claude-auth subscription --engine-transport cli
arm claude-acp --worker claude-code --worker-model opus --worker-effort medium --claude-auth subscription --engine-transport acp
date -u +%FT%TZ > "$OUT/DONE"
