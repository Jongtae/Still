#!/bin/bash
# Round 4b completion runs (the first cells were stopped by a 2-hour tool limit; their completed runs are kept).
# $1 arm, $2 part name, then pairs of "<scenarios> <epochs>" run one after the other.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1639
PY=$HOME/.local/share/agentos-evals/venv/bin/python
ARM=$1; PART=$2; shift 2
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
n=0
while [ $# -ge 2 ]; do
  n=$((n+1))
  python3 "$HOME/.claude/skills/parallel-lanes/testlock.py" -- "$PY" "$WT/evals/records/1639-session-mode/drive.py" \
    --arm "$ARM" --engine codex --epochs "$2" --instances 3 --cap 350 --scenarios "$1" \
    --sandbox-root "$OUT/sandboxes-4b-$ARM-$PART" --out "$OUT/$ARM-codex-4b-$PART-$n.json" >> "$OUT/$ARM-codex-4b-$PART.log" 2>&1
  shift 2
done
touch "$OUT/$ARM-codex-4b-$PART.done"
