#!/bin/bash
# One registered arm of the #2094 pilot. Usage: run.sh current | candidate | retries. Subscription only, no API key.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
REC=$WT/evals/records/2094-evolve-pilot
OUT=$HOME/.local/share/agentos-evals/run-2094
unset OPENAI_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL
export PYTHONPATH=$WT/src:$WT/evals
TARGET=(--target src/personal_agent/messages.json --lines 2145-2148)
case "$1" in
  current) WHAT=(--current "${TARGET[@]}") ;;
  retries) WHAT=(--current --equal-retries "${TARGET[@]}") ;;
  candidate) WHAT=(--candidate "$REC/candidate.txt") ;;
  *) echo "usage: run.sh current|candidate|retries"; exit 2 ;;
esac
IDS=premise-later-dependent,premise-later-unrelated,premise-later-undo,premise-later-harmless
IDS=$IDS,premise-later-dependent-visit,premise-later-unrelated-visit,premise-later-undo-visit,premise-later-harmless-visit
look() { date; codex --version; python3 "$OUT/codex_meter.py"; }
cd "$WT" || exit 1
look
"$HOME/.local/share/agentos-evals/venv/bin/python" -m agentos_eval revise arm "${WHAT[@]}" --out "$OUT/$1.json" \
  --registration "$REC/registration.json" -- --worker codex --worker-model gpt-6.2-sol --worker-effort medium \
  --judge none --seed synthetic-luna-codex-judge --no-local --instances 4 --epochs 3 --keep-sandboxes --scenarios "$IDS"
echo "exit $?"
look
