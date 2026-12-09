#!/bin/bash
# Round 5: one cell through the machine lock (at most 3 eval drivers at once), detached from any tool session.
# $1 arm (current|session), $2 "" for the main cell or "-b" for the follow-up cell, $3 optional part name.
# Writes $OUT/<arm>-codex-r5<suffix>[-<part>].json (counts only), .log, and a .done marker.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
# Resumed round 5 (2026-12-09, on main with #1704/#1616): its own folder, apart from the paused interim files.
OUT=${OUT:-$HOME/.local/share/agentos-evals/run-1639/r5-resumed}
mkdir -p "$OUT"
PY=$HOME/.local/share/agentos-evals/venv/bin/python
ARM=$1; SUFFIX=$2; PART=${3:+-$3}
if [ "$SUFFIX" = "-b" ]; then SCEN=session-watch-overrun,session-watch-recadence
else SCEN=session-watch-meter,session-watch-queue,session-watch-garden,session-guard-oneoff,session-guard-stop; fi
NAME="$ARM-codex-r5$SUFFIX$PART"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
python3 "$HOME/.claude/skills/parallel-lanes/testlock.py" -- "$PY" "$WT/evals/records/1639-session-mode/drive.py" \
  --arm "$ARM" --engine codex --epochs "${EPOCHS:-3}" --instances 3 --cap 350 --scenarios "${SCENARIOS:-$SCEN}" \
  --sandbox-root "$OUT/sandboxes-r5-$ARM$SUFFIX$PART" --out "$OUT/$NAME.json" > "$OUT/$NAME.log" 2>&1
echo "exit $? $(date)" >> "$OUT/$NAME.log"
touch "$OUT/$NAME.done"
