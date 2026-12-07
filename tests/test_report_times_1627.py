"""#1627: promised report times are a schedule field, sent without the notify judgment."""
from datetime import datetime
from zoneinfo import ZoneInfo

from personal_agent import preparations as prep
from test_kept_window_reports_797 import KeptWindowTests
from test_preparations import _WatchCase, watch_engine


class ReportTimes(_WatchCase):
    def setUp(self):
        super().setUp()
        self.judge = watch_engine([False] * 12)
        self.service.use_decision_engine(self.judge)

    notifications = KeptWindowTests.notifications

    def schedule_with_times(self, due, until, times):
        import json
        from test_preparations import call
        args = dict(offer='새 소식을 확인해 결과를 남겨요.', kind='prepare', goal='새 결과 확인', due=due.isoformat(),
                    timezone=due.tzinfo.key, until=until.isoformat(), every_minutes='10', delivery='when_needed',
                    report_times=times)
        self.script = [{'content': None, 'tool_calls': [call('watch', 'schedule_preparation', **args)]},
                       {'content': '정한 시각에 확인할게요.'}]
        self.receive('정한 시간대에 새 결과가 있는지 계속 살펴봐 줘.')
        [result] = [json.loads(m['content']) for m in self.model_calls[-1]['messages'] if m['role'] == 'tool']
        assert result['scheduled'], result
        self.watched = self.service.preparations.get(result['preparation_id'])
        return result

    def test_a_promised_time_is_sent_once_without_asking_the_judgment(self):
        zone = ZoneInfo('Asia/Seoul')
        due = datetime.fromtimestamp(self.now + 60, zone)
        until = datetime.fromtimestamp(due.timestamp() + 40 * 60, zone)
        promised = datetime.fromtimestamp(due.timestamp() + 15 * 60, zone).strftime('%H:%M')
        result = self.schedule_with_times(due, until, promised)
        self.assertEqual(result['report_times'], [promised])
        outcomes = [self.run_slot('변화가 없어요.')['last_decision_reason'] for _ in range(4)]
        # 0, 10 min: before the promised time; 20 min: the first run at or after it; 30 min: already reported.
        self.assertEqual(outcomes[:3], [prep.REASON_JUDGED_NOT_NEEDED, prep.REASON_JUDGED_NOT_NEEDED,
                                        prep.REASON_PROMISED_REPORT])
        self.assertNotEqual(outcomes[3], prep.REASON_PROMISED_REPORT)  # reported once, then quiet again
        self.assertEqual(len(self.notifications()), 1)
        self.assertIn(promised, prep.schedule_text(self.service.preparations.get(self.watched['id']), 'Asia/Seoul'))

    def test_invalid_times_and_non_watch_delivery_are_refused(self):
        for value in ('25:00', '9시', ','.join(f'0{h}:00' for h in range(9))):
            with self.subTest(value=value):
                with self.assertRaises(prep.PreparationRefusal):
                    prep.window_terms((600, self.now + 3600, 6), None, self.now, 'Asia/Seoul', None,
                                      prep.DELIVERY_WHEN_NEEDED, report_times=value)
        with self.assertRaises(prep.PreparationRefusal):
            prep.window_terms((600, self.now + 3600, 6), None, self.now, 'Asia/Seoul', None, None, report_times='09:00')
        self.assertEqual(prep.parse_report_times('9:05, 15:35,09:05'), ['09:05', '15:35'])
