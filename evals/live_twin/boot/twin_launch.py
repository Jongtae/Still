# Twin-only launcher: put this run on the twin clock, then run what Still asked for exactly as Python would.
import os
from pathlib import Path
import runpy
import sys
import time
runtime = Path(os.environ['TWIN_RT'])
sys.path.insert(0, str(runtime / 'tm'))
import time_machine

offset = float((runtime / 'offset').read_text())
time_machine.travel(time.time() + offset, tick=True).start()
sys.path.pop(0)
args = sys.argv[1:]
if args and args[0] == '-c':
    sys.argv = ['-c', *args[2:]]
    exec(compile(args[1], '<string>', 'exec'), {'__name__': '__main__', '__builtins__': __builtins__})
elif args and args[0] == '-m':
    sys.argv = [args[1], *args[2:]]
    runpy.run_module(args[1], run_name='__main__', alter_sys=True)
elif args:
    sys.argv = args
    sys.path.insert(0, os.path.dirname(os.path.abspath(args[0])))
    runpy.run_path(args[0], run_name='__main__')
