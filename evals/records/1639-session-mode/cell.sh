#!/bin/bash
# One #1639 cell through the machine lock: $1 arm (current|session), $2 engine (codex|claude-code).
# Writes $OUT/<arm>-<engine>.json (counts only), .log, and a .done marker.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1639
PY=$HOME/.local/share/agentos-evals/venv/bin/python
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
python3 "$HOME/.claude/skills/parallel-lanes/testlock.py" -- "$PY" "$WT/evals/records/1639-session-mode/drive.py" \
  --arm "$1" --engine "$2" --epochs 3 --instances 3 --out "$OUT/$1-$2.json" > "$OUT/$1-$2.log" 2>&1
echo "exit $? $(date)" >> "$OUT/$1-$2.log"
touch "$OUT/$1-$2.done"
