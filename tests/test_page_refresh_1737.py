"""#1737: the page refreshes with one request, and not every second."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from http.cookiejar import CookieJar

from test_pa1_memory_candidate_owner_path import _OwnerSurface

APP = Path(__file__).resolve().parents[1] / 'src' / 'personal_agent' / 'web' / 'app.js'


class BulkRefresh(_OwnerSurface):
    def test_one_request_returns_what_the_six_polled_endpoints_return(self):
        bulk = self.web('/api/refresh')
        self.assertEqual(set(bulk), {'tasks', 'home', 'state', 'personal_space', 'owner_model', 'folder_requests'})
        self.assertEqual(bulk['home'], self.service.home())
        self.assertEqual(bulk['personal_space'], self.web('/api/personal-space'))
        self.assertEqual(bulk['owner_model'], self.web('/api/owner-model'))
        self.assertEqual(bulk['folder_requests'], self.web('/api/folder-requests'))
        self.assertEqual(bulk['tasks'], self.service.task_progress())
        state = self.web('/api/state')
        self.assertEqual(set(bulk['state']), set(state))
        self.assertEqual(bulk['state']['jobs'], state['jobs'])
        self.assertEqual(bulk['state']['settings']['model'], state['settings']['model'])

    def test_a_finished_work_shows_in_the_bulk_reply(self):
        self.ask('안녕')
        bulk = self.web('/api/refresh')
        self.assertTrue(bulk['state']['jobs'])
        self.assertEqual([job['id'] for job in bulk['state']['jobs']],
                         [job['id'] for job in self.web('/api/state')['jobs']])

    def test_it_needs_the_owner_session_like_each_endpoint(self):
        anonymous = build_opener(HTTPCookieProcessor(CookieJar()))
        with self.assertRaises(HTTPError) as refused:
            anonymous.open(Request(self.base + '/api/refresh'), timeout=30)
        self.assertEqual(refused.exception.code, 401)


@unittest.skipUnless(shutil.which('node'), 'node is required for the page script')
class PollCadence(unittest.TestCase):
    def test_a_running_work_is_checked_every_3_s_and_otherwise_every_10_s(self):
        script = ("const m=require(process.argv[1]);"
                  "console.log(JSON.stringify([m.pollDelay('working'),m.pollDelay('ready'),"
                  "m.pollDelay('attention'),m.pollDelay(undefined)]));")
        out = subprocess.run(['node', '-e', script, str(APP)], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [3000, 10000, 10000, 10000])


if __name__ == '__main__':
    unittest.main()
