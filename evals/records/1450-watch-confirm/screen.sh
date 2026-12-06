#!/bin/bash
# #1450 confirm: screening of the NEW scenarios with the current text (1 epoch, checks only), both workers, through the lock.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1450c
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
SC=watch-hard-no-name-salon,watch-hard-no-name-bookclub,watch-hard-no-referent-video,watch-hard-fictional-library,watch-hard-apartment-office,watch-hard-fictional-publisher,watch-hard-kids-academy-app,watch-hard-neighbor-market,watch-hard-fictional-theater,watch-hard-no-name-charity,watch-hard-fictional-district,watch-hard-guard-shop,watch-hard-guard-gym
cd "$WT/evals" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
mkdir -p "$OUT"
python3 "$LOCK" -- "$PY" -m agentos_eval sweep --worker codex --worker-model gpt-6.2-sol --worker-effort medium --engine-transport acp --instances 3 --epochs 1 --seed synthetic-terra --no-local --judge none --scenarios "$SC" > "$OUT/screen-codex.log" 2>&1
python3 "$LOCK" -- "$PY" -m agentos_eval sweep --worker claude-code --worker-model opus --worker-effort medium --claude-auth subscription --engine-transport acp --instances 3 --epochs 1 --seed synthetic-terra --no-local --judge none --scenarios "$SC" > "$OUT/screen-claude.log" 2>&1
touch "$OUT/SCREEN_DONE"
