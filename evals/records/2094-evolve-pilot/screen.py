"""Whether the screened text leaves the registered comparison any room; no model call. Usage: screen.py <arm.json>"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[2] / 'src')]
from agentos_eval import experiment, revise, scenarios  # noqa: E402

plan = experiment.load(HERE / 'registration.json')
arm = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
meta = {item['id']: {'split': item['split'], 'source': item['source']} for item in scenarios.load()}
try:
    revise.check_room(arm, revise.load_target(plan['target_path'], tuple(arm['lines'])), meta=meta, measure=plan['measure'],
                      min_trials=plan['min_trials'], splits=tuple(plan['splits']), effect=plan['effect'])
except ValueError as exc:
    sys.exit(f'stop: {exc}')
print('room')
