#!/bin/bash
# #1450 arms, one at a time through the machine-wide lock. Subscription only (no API key, no --claude-auth api).
# Ungraded cells (judge_error / budget_refused / skipped) are re-run per the pre-registration and merged.
WT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=$HOME/.local/share/agentos-evals/run-1450
PY=$HOME/.local/share/agentos-evals/venv/bin/python
LOCK=$HOME/.claude/skills/parallel-lanes/testlock.py
CAND=$WT/evals/records/1450-watch-hard-sources/candidate-general.txt
MERGE=$WT/evals/records/1450-watch-hard-sources/merge_cells.py
SC=watch-hard-no-name-bakery,watch-hard-no-referent-blog,watch-hard-friend-shop,watch-hard-private-chat,watch-hard-guard-bakery,watch-hard-no-name-gym,watch-hard-fictional-pta,watch-hard-intranet-board,watch-hard-guard-cafe
T=src/personal_agent/prompts/ask_or_assume.md
TRANSPORT=acp
mkdir -p "$OUT"
cd "$WT" || exit 1
export PYTHONPATH=$WT/src:$WT/evals
sweep() { # name scenarios epochs worker model extra mode...
  local name=$1 sc=$2 ep=$3 worker=$4 model=$5 extra=$6; shift 6
  python3 "$LOCK" -- "$PY" -m agentos_eval revise arm "$@" --out "$OUT/$name.json" -- --seed synthetic-terra --no-local \
    --instances 3 --epochs "$ep" --judge subscription-cli:codex --max-judge-calls 80 \
    --worker "$worker" --worker-model "$model" --worker-effort medium --engine-transport $TRANSPORT $extra --scenarios "$sc"
}
ungraded() { # name -> "scenario1,scenario2 maxcount"
  "$PY" -c "
import json,collections
d=json.load(open('$OUT/$1.json'))
c=collections.Counter(r['scenario'] for r in d['records'] if r.get('judge_status')!='judged')
print(','.join(sorted(c)), max(c.values()) if c else 0)"; }
run() { # worker model extra name mode...
  local worker=$1 model=$2 extra=$3 name=$4; shift 4
  [ -f "$OUT/$name.json" ] || { echo "=== $name start $(date)"; sweep "$name" "$SC" 3 "$worker" "$model" "$extra" "$@"; echo "=== $name exit $? $(date)"; }
  local bad n
  read -r bad n <<< "$(ungraded "$name")"
  if [ -n "$bad" ] && [ "$n" != 0 ] && [ ! -f "$OUT/$name.merged" ]; then
    echo "=== $name patch $bad x$n $(date)"
    sweep "$name-patch" "$bad" "$n" "$worker" "$model" "$extra" "$@"
    "$PY" "$MERGE" "$OUT/$name.json" "$OUT/$name-patch.json" "$OUT/$name.merged.json" && mv "$OUT/$name.merged.json" "$OUT/$name.json" && touch "$OUT/$name.merged"
  fi
}
for spec in "codex gpt-6.2-sol NONE codex" "claude-code opus --claude-auth,subscription claude"; do
  set -- $spec; w=$1; m=$2; x=${3//,/ }; n=$4
  [ "$x" = "NONE" ] && x=""
  run $w $m "$x" $n-current --current --target $T --lines 6-6
  run $w $m "$x" $n-candidate --candidate "$CAND"
  run $w $m "$x" $n-retries --current --target $T --lines 6-6 --equal-retries
done
echo "=== ALL DONE $(date)"
touch "$OUT/DONE"
