"""#1737, #2367: what the page's periodic refresh returns, in which parts, and how often it asks."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from http.cookiejar import CookieJar

from test_pa1_memory_candidate_owner_path import _OwnerSurface

APP = Path(__file__).resolve().parents[1] / 'src' / 'personal_agent' / 'web' / 'app.js'


class BulkRefresh(_OwnerSurface):
    def test_one_request_returns_what_the_six_polled_endpoints_return(self):
        bulk = self.web('/api/refresh')
        self.assertEqual(set(bulk), {'tasks', 'home', 'state', 'personal_space', 'owner_model', 'folder_requests'})
        # #2367: without the parts the page never reads.
        self.assertEqual(bulk['home'], {key: value for key, value in self.service.home().items() if key != 'conversation'})
        self.assertEqual(bulk['personal_space'], {key: value for key, value in self.web('/api/personal-space').items()
                                                  if key != 'evidence'})
        self.assertEqual(bulk['owner_model'], self.web('/api/owner-model'))
        self.assertEqual(bulk['folder_requests'], self.web('/api/folder-requests'))
        self.assertEqual(bulk['tasks'], self.service.task_progress())
        state = self.web('/api/state')
        self.assertEqual(set(bulk['state']), {'jobs', 'settings', 'tool_events'})
        self.assertEqual(bulk['state']['tool_events'], state['tool_events'])
        self.assertEqual(bulk['state']['jobs'], state['jobs'])
        self.assertEqual(bulk['state']['settings']['model'], state['settings']['model'])

    def test_activity_is_answered_without_building_the_settings(self):
        self.ask('안녕')
        with patch.object(type(self.service), 'settings', side_effect=AssertionError('settings were built')):
            activity = self.web('/api/refresh?part=activity')
        self.assertEqual(set(activity), {'tasks', 'home', 'state'})
        self.assertEqual(set(activity['state']), {'jobs'})
        self.assertTrue(activity['tasks']['tasks'])
        with patch.object(type(self.service), 'task_progress', side_effect=AssertionError('activity was built')):
            settings = self.web('/api/refresh?part=settings')
        self.assertEqual(set(settings), {'state', 'personal_space', 'owner_model', 'folder_requests'})
        self.assertEqual(set(settings['state']), {'settings', 'tool_events'})

    def test_an_unknown_part_is_refused(self):
        with self.assertRaises(HTTPError) as refused:
            self.web('/api/refresh?part=nope')
        self.assertEqual(refused.exception.code, 404)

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

    def test_settings_are_asked_for_when_shown_old_or_after_an_owner_action(self):
        script = ("const m=require(process.argv[1]),now=1e6,old=m.SETTINGS_STALE_MS;"
                  "console.log(JSON.stringify([m.settingsDue(true,'tasks',now-old+1,now),m.settingsDue(true,'tasks',now-old,now),"
                  "m.settingsDue(true,'settings',now,now),m.settingsDue(false,'tasks',now,now),m.settingsDue(true,'tasks',0,now)]));")
        out = subprocess.run(['node', '-e', script, str(APP)], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [False, True, True, True, True])


# The page's own ``refresh`` with its two parts replaced by recorders; ``settings`` answers only when released.
REFRESH = '''
const fs=require('fs'),app=fs.readFileSync(process.argv[1],'utf8'),{settingsDue}=require(process.argv[1]);
const body=app.slice(app.indexOf('async function refresh('),app.indexOf('function loadingFailed('));
const make=new Function('settingsDue','view',`let authenticated=true,refreshing=false,refreshQueued=false,lastSettingsRefresh=0,
 taskProgress=null,lastSuccessfulRefresh=0,activeView=view;const log=[];let release;const gate=new Promise(r=>release=r);
 const $=()=>({}),t=x=>x,setFeedback=()=>{},setError=()=>log.push('error'),loadingFailed=()=>{};
 async function refreshActivity(){log.push('activity');}
 async function refreshSettings(){log.push('settings asked');await gate;lastSettingsRefresh=Date.now();log.push('settings');}
 ${body};return {refresh,log,release:()=>release(),show:v=>{activeView=v;}};`);
const tick=()=>new Promise(r=>setTimeout(r,5));
(async()=>{const out={};
 let page=make(settingsDue,'tasks'),run=page.refresh();await tick();out.first=[...page.log];
 void page.refresh({poll:true});page.release();await run;await tick();out.poll_during_a_refresh=[...page.log];
 page.log.length=0;await page.refresh({poll:true});out.next_poll=[...page.log];
 page.log.length=0;page.show('settings');await page.refresh({poll:true});out.settings_open=[...page.log];
 page=make(settingsDue,'tasks');run=page.refresh();await tick();void page.refresh();page.release();await run;await tick();
 out.action_during_a_refresh=page.log.filter(x=>x==='activity').length;
 console.log(JSON.stringify(out));})();
'''


@unittest.skipUnless(shutil.which('node'), 'node is required for the page script')
class RefreshOrder(unittest.TestCase):
    def test_activity_is_painted_before_the_settings_answer(self):
        out = subprocess.run(['node', '-e', REFRESH, str(APP)], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        seen = json.loads(out.stdout)
        self.assertEqual(seen['first'], ['activity', 'settings asked'])
        self.assertEqual(seen['poll_during_a_refresh'], ['activity', 'settings asked', 'settings'])
        self.assertEqual(seen['next_poll'], ['activity'])
        self.assertEqual(seen['settings_open'], ['settings asked', 'settings', 'activity'])
        self.assertEqual(seen['action_during_a_refresh'], 2)


if __name__ == '__main__':
    unittest.main()
