"""Start Still's tool bridge on the twin's clock.

An engine may launch the bridge with its own choice of interpreter (the Codex turn's config names
``sys.executable`` whatever ``agentos-mcp.json`` says), so this is an argument of that interpreter, never a command.
"""
import os
from pathlib import Path
import runpy
import sys

control, runtime, *command = sys.argv[1:]
# The engine drops this process's stderr.  Without it a bridge that never started looks like an idle AI.
log = os.open(Path(control) / 'bridge.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.dup2(log, 2)
if command[:2] != ['-m', 'personal_agent.mcp_bridge'] or not (Path(runtime) / 'offset').is_file():
    raise SystemExit('not a twin bridge launch')
os.environ.update(TWIN_DIR=control, TWIN_RT=runtime, TWIN_MODE='follower')
sys.dont_write_bytecode = True
# This folder is first on the path of a script; the checkout replaces it.
sys.path[0] = str(Path(__file__).resolve().parents[3])
from evals.live_twin.boot import twin_boot  # noqa: E402

if twin_boot.INSTALLED_MODE != 'follower':
    raise SystemExit('Twin bridge clock did not install')
sys.argv = command[1:]
runpy.run_module('personal_agent.mcp_bridge', run_name='__main__', alter_sys=True)
