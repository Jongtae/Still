#!/bin/sh
# #1489: rerun only the claude-acp arm after #1521/#1522 (the first run lost the bridge tools to ToolSearch).
# Usage: rerun-claude-acp.sh <out-dir>   (writes claude-acp-rerun.{log,status} and CLAUDE-RERUN-DONE)
set -u
OUT="$1"; mkdir -p "$OUT"
cd "$(dirname "$0")/../.." || exit 1
PY="$HOME/.local/share/agentos-evals/venv/bin/python"
LOCK="$HOME/.claude/skills/parallel-lanes/testlock.py"
IDS="preference-then-recommendation,allergy-then-meal-plan,line-change-watch-time,line-cancel-watch,line-change-stock-time,recall-correct-size,switch-saved-fact-shapes-later-answer,switch-correction-replaces-saved-fact,switch-fact-and-watch-share-a-limit,switch-two-facts-one-request,switch-change-one-of-two-watches,switch-fact-in-passing-with-reminder,shopping-lookup-compare,presence-chat-research-takes-a-while"
echo "start $(date -u +%FT%TZ) head $(git rev-parse --short HEAD)" > "$OUT/claude-acp-rerun.status"
python3 "$LOCK" -- "$PY" -m agentos_eval sweep --seed synthetic-terra --no-local --instances 3 --epochs 3 \
  --judge subscription-cli:codex --max-judge-calls 60 --scenarios "$IDS" \
  --worker claude-code --worker-model opus --worker-effort medium --claude-auth subscription --engine-transport acp > "$OUT/claude-acp-rerun.log" 2>&1
echo "exit $? $(date -u +%FT%TZ)" >> "$OUT/claude-acp-rerun.status"
date -u +%FT%TZ > "$OUT/CLAUDE-RERUN-DONE"
