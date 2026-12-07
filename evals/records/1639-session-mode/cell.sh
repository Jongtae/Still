#!/bin/bash
# One #1639 cell through the machine lock: $1 arm (current|session), $2 engine (codex|claude-code).
# Optional (Amendment 4): $3 comma-separated scenarios, $4 a name suffix such as "-b" for a separate output file.
# Writes $OUT/<arm>-<engine><suffix>.json (counts only), .log, and a .done marker.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1639
PY=$HOME/.local/share/agentos-evals/venv/bin/python
NAME="$1-$2$4"
SCEN=()
[ -n "$3" ] && SCEN=(--scenarios "$3")
SCEN+=(--sandbox-root "$OUT/sandboxes$4")
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
python3 "$HOME/.claude/skills/parallel-lanes/testlock.py" -- "$PY" "$WT/evals/records/1639-session-mode/drive.py" \
  --arm "$1" --engine "$2" --epochs 3 --instances 3 "${SCEN[@]}" --out "$OUT/$NAME.json" > "$OUT/$NAME.log" 2>&1
echo "exit $? $(date)" >> "$OUT/$NAME.log"
touch "$OUT/$NAME.done"
