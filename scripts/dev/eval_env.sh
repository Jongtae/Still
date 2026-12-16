#!/bin/sh
# #1297: create or update the evaluation virtualenv. Still's runtime dependencies come from
# the project's own lock (uv.lock), resolved together with evals/requirements.txt, so a
# conflict fails the install instead of drifting a locked version.
#
# usage: sh scripts/dev/eval_env.sh [venv]    (PYTHON selects the interpreter, 3.12 or newer)
set -eu
venv=${1:-$HOME/.local/share/agentos-evals/venv}
root=$(cd "$(dirname "$0")/../.." && pwd)
[ -x "$venv/bin/python" ] || "${PYTHON:-python3}" -m venv "$venv"
uv export --project "$root" --locked --no-dev --no-emit-project --no-hashes --quiet \
    --output-file "$venv/still-lock.txt"
"$venv/bin/python" -m pip install --quiet -r "$venv/still-lock.txt" -r "$root/evals/requirements.txt"
# #1864: the probe's simulated clock runs inside the sandbox server Python (AGENTOS_EVAL_SERVER_PYTHON or
# python3), not this venv, so its pinned time-machine goes to a folder that only clock runs add to PYTHONPATH.
home=${AGENTOS_EVAL_HOME:-$HOME/.local/share/agentos-evals}
"${AGENTOS_EVAL_SERVER_PYTHON:-python3}" -m pip install --quiet --upgrade --target "$home/clock-site" \
    "$(grep -E '^time-machine==' "$root/evals/requirements.txt")"
"$venv/bin/python" "$root/scripts/dev/verify_eval_env.py"
