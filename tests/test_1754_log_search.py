"""#1754: the owner's AI searches its whole owner-scoped log (model-free, real store and tool handler)."""
import json
import uuid
from unittest import mock

from personal_agent.agent_runtime import Capabilities, MEMORY_OWNER, ToolError
from personal_agent.bounded_execution import AgentOSMcpTools, ExecutionError
from personal_agent.owner_forget import OwnerForget
from personal_agent.quickstart_store import CONVERSATION_TURN_CHARS
import test_conversation_recall as recall_helpers
import test_information_use as audit_helpers


class LogSearch(audit_helpers._ServiceBase):
    exchange = recall_helpers.ConversationRecall.exchange
    age = recall_helpers.ConversationRecall.age

    def work(self, owner, assistant, *, request_key=None, created=10, channel='telegram', relation=None):
        """A Work Still started (``request_key`` preparation:...) or any other non-owner Work."""
        job = self.store.enqueue(owner, request_key or str(uuid.uuid4()), channel=channel)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',created=?,delivery='sent' WHERE id=?", (created, job))
            if relation:
                db.execute('UPDATE jobs SET relation_kind=?,related_job_id=? WHERE id=?', (*relation, job))
            db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)', ('user', owner, channel, created, job))
            db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)', ('assistant', assistant, channel, created + 1, job))
        return job

    def caps(self):
        work = self.store.enqueue('current request', 'current-' + str(uuid.uuid4()), owner_typed=True, owner_words=True)
        return Capabilities(self.store, None, {}, '', work, lambda *args: None)

    def search(self, query='', **options):
        return self.store.search_conversation(query, sources='all', **options)

    def test_bridge_ignores_an_extra_search_option_but_checks_supported_fields(self):
        work = self.exchange('Fixture phrase', 'Fixture reply')
        self.age()
        bridge = AgentOSMcpTools(self.caps())
        result = bridge.call('search_conversation', {'query': 'Fixture phrase', 'extra_hint': 'synthetic'})
        self.assertEqual([row['work_id'] for row in result['exchanges']], [work])
        with self.assertRaises(ExecutionError):
            bridge.call('search_conversation', {'query': 'Fixture phrase', 'limit': 'many'})
        with self.assertRaises(ExecutionError):
            bridge.call('list_notes', {'extra_hint': 'synthetic'})

    def test_still_started_work_is_found_labelled_and_linked_to_the_request_that_set_it_up(self):
        origin = self.exchange('매일 아침 장전 점검해 줘', '평일 08:40에 점검할게요')
        with self.store.db() as db:
            db.execute("INSERT INTO preparations(id,owner,kind,goal_text,due_at,timezone,channel,state,created_from,created_at,updated_at) "
                       "VALUES ('prep1','owner','check','장전 점검',0,'Asia/Seoul','telegram','active',?,0,0)", (origin,))
        started = self.work('장전 후보를 비교해 보고한다', '에이디테크놀로지 5주 체결, 손절가 9,710원', request_key='preparation:prep1:slot')
        self.age()
        [row] = [row for row in self.search('체결') if row['work_id'] == started]
        self.assertEqual((row['source'], row['started_from']), ('still_started', origin))
        brief, reply = row['turns']
        self.assertEqual((brief['kind'], reply['kind']), ('still-written', 'model-stated'))
        self.assertEqual(reply['delivered'], True)
        # The owner's own request stays owner-stated, and an assistant line is never owner-stated.
        [mine] = [row for row in self.search('장전 점검') if row['work_id'] == origin]
        self.assertEqual([turn['kind'] for turn in mine['turns']], ['owner-stated', 'model-stated'])
        self.assertEqual(mine['source'], 'owner_request')

    def test_injected_recall_is_unchanged_owner_words_only(self):
        self.work('장전 후보를 비교해 보고한다', '체결 결과', request_key='preparation:p:s')
        owner = self.exchange('체결 내역 알려줘', '확인할게요')
        self.age()
        self.assertEqual([row['work_id'] for row in self.store.owner_words('체결')], [owner])
        self.assertTrue(all('source' not in row for row in self.store.owner_words('체결')))

    def test_substring_match_inside_longer_korean_words_and_two_character_terms(self):
        work = self.exchange('주말에 스크린골프장 예약해 줘', '예약했어요')
        self.age()
        # unicode61 prefix search cannot find a word inside a longer word; the log search can.
        self.assertEqual(self.store.search_conversation('골프'), [])
        self.assertEqual([row['work_id'] for row in self.search('골프')], [work])
        self.assertEqual([row['work_id'] for row in self.search('골프장을')], [work])   # Hangul suffix variant
        self.assertEqual(self.search('야구'), [])

    def test_rank_by_matched_terms_then_recency_and_order_and_offset(self):
        both = self.work('회식 장소 변경 몽중헌', '바꿨어요', request_key='preparation:px:s', created=5)
        works = [self.work(f'회식 장소 {i}', '확인', request_key=f'preparation:p{i}:s', created=10 + i * 10) for i in range(4)]
        self.age()
        self.assertEqual(self.search('회식 몽중헌')[0]['work_id'], both)
        newest = [row['work_id'] for row in self.search('회식', order='newest', limit=10)]
        self.assertEqual(newest[:4], works[::-1])
        oldest = [row['work_id'] for row in self.search('회식', order='oldest', limit=10)]
        self.assertEqual(oldest, [both, *works])
        self.assertEqual([row['work_id'] for row in self.search('회식', order='oldest', limit=2, offset=2)], works[1:3])

    def test_window_listing_uses_message_time_ignores_recent_window_and_skips_the_reader(self):
        early = self.work('아침 점검', '보고 1', request_key='preparation:a:s', created=100)
        late = self.work('저녁 점검', '보고 2', request_key='preparation:b:s', created=200)
        caps = self.caps()
        listed = [row['work_id'] for row in self.search(after=150, before=300, reader=caps.job_id)]
        self.assertEqual(listed, [late])
        self.assertEqual([row['work_id'] for row in self.search(after=0, before=300, order='oldest')], [early, late])
        with self.assertRaises(ValueError):
            self.search()

    def test_long_turns_are_clipped_not_dropped_and_full_work_reads_more(self):
        work = self.work('긴 보고 요청', '가' * 20000, request_key='preparation:long:s')
        self.age()
        [row] = self.search('보고')
        reply = row['turns'][1]
        self.assertEqual((len(reply['content']), reply['truncated'], reply['chars']), (CONVERSATION_TURN_CHARS, True, 20000))
        full = self.search(work_id=work)
        self.assertEqual(full['outcome'], 'found')
        self.assertEqual(len(full['exchanges'][0]['turns'][1]['content']), 4000)

    def test_exclusions_forgotten_secret_document_replay_and_bare_api_work(self):
        forgotten = self.work('잊을 이야기 비밀', '답', request_key='preparation:f:s')
        self.store.secret('api_key:openai', 'old-credential-value')
        retired = self.work('토큰 이야기', 'old-credential-value', request_key='preparation:r:s')
        self.store.secret('api_key:openai', 'current-credential-value')
        document = self.work('문서 이야기', '문서 내용', request_key='preparation:d:s')
        self.store.put('file_workspace_document_jobs', [document])
        bare = self.work('개발 확인 이야기', '응답', channel='web')
        replayed = self.work('재현 이야기', '응답', channel='replay', request_key='preparation:x:s')
        self.age()
        with self.store.db() as db:
            [owner_turn] = [row['id'] for row in db.execute("SELECT id FROM messages WHERE job_id=? AND role='user'", (forgotten,))]
        OwnerForget(self.store).forget(MEMORY_OWNER, f'message:{owner_turn}')
        found = {row['work_id'] for row in self.search('이야기', limit=10)}
        self.assertNotIn(retired, found)
        self.assertNotIn(document, found)
        self.assertNotIn(bare, found)
        self.assertNotIn(replayed, found)
        self.assertEqual(self.search('비밀'), [])
        self.assertNotIn('credential-value', json.dumps(self.search('토큰', limit=10)))

    def test_retry_of_an_owner_request_counts_as_that_request(self):
        owner = self.exchange('환율 알려줘', '실패했어요')
        retry = self.work('환율 알려줘', '1,400원이에요', relation=('retry', owner))
        unrelated = self.work('환율 메모', '다른 일', relation=('retry', 'missing'))
        self.age()
        found = {row['work_id']: row for row in self.search('환율', limit=10)}
        self.assertEqual(found[retry]['source'], 'owner_request')
        self.assertNotIn(unrelated, found)

    def test_preview_projection_is_not_reported_as_delivered(self):
        work = self.work('미리 보기 요청', '계획 미리 보기', request_key='preparation:pv:s')
        with self.store.db() as db:
            db.execute("UPDATE messages SET delivery_projection='preview' WHERE job_id=? AND role='assistant'", (work,))
        self.age()
        reply = self.search('미리')[0]['turns'][1]
        self.assertEqual((reply['delivered'], reply['delivery']), (None, 'preview'))

    def test_tool_pages_returns_short_evidence_copies_and_bounds_the_work_total(self):
        for i in range(12):
            self.work(f'장전 보고 {i}', '나' * 3000, request_key=f'preparation:t{i}:s', created=10 + i)
        self.age()
        caps = self.caps()
        first = caps.execute('search_conversation', {'query': '장전', 'limit': 5, 'order': 'newest'})
        self.assertEqual((len(first['exchanges']), first['next_offset']), (5, 5))
        second = caps.execute('search_conversation', {'query': '장전', 'limit': 5, 'order': 'newest', 'offset': first['next_offset']})
        self.assertFalse({row['work_id'] for row in first['exchanges']} & {row['work_id'] for row in second['exchanges']})
        self.assertEqual(len(first['exchanges'][0]['turns'][1]['content']), CONVERSATION_TURN_CHARS)
        # The in-memory copy a specialist may receive keeps the same refs with short turns.
        copies = [item['result'] for item in caps.evidence if item['tool'] == 'search_conversation']
        self.assertTrue(all(len(turn['content']) <= 180 for copy in copies for row in copy['exchanges'] for turn in row['turns']))
        with mock.patch('personal_agent.quickstart_store.CONVERSATION_WORK_CHARS', 1):
            refused = caps.execute('search_conversation', {'query': '장전'})
        self.assertTrue(refused['budget_exhausted'])
        self.assertEqual(refused['exchanges'], [])
        with self.assertRaises(ToolError):
            caps.execute('search_conversation', {'query': '장전', 'order': 'random'})
        with self.assertRaises(ToolError):
            caps.execute('search_conversation', {'query': '장전', 'limit': 11})

    def test_window_listing_through_the_tool_and_peers_never_get_it(self):
        self.work('점검', '보고', request_key='preparation:w:s', created=100)
        caps = self.caps()
        listed = caps.execute('search_conversation', {'after': 50, 'before': 150})
        self.assertEqual(len(listed['exchanges']), 1)
        with self.assertRaises(ToolError):
            caps.execute('search_conversation', {})
        from personal_agent.a2a_peers import READ_TOOLS
        from personal_agent.bounded_execution import STRICT_PROFILE, profile_actions
        self.assertNotIn('search_conversation', READ_TOOLS)
        self.assertNotIn('search_conversation', profile_actions(STRICT_PROFILE))

    def test_full_work_read_keeps_the_request_and_the_newest_turns(self):
        work = self.work('장전 점검 요청', '1차 보고 ' + '가' * 4000, request_key='preparation:long2:s')
        with self.store.db() as db:
            db.executemany('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                           [('assistant', f'{i + 2}차 보고 ' + '나' * 4000, 'telegram', 20 + i, work) for i in range(6)])
            newest = db.execute("SELECT MAX(id) AS id FROM messages WHERE job_id=?", (work,)).fetchone()['id']
        [exchange] = self.search(work_id=work)['exchanges']
        self.assertEqual(exchange['turns'][0]['kind'], 'still-written')
        self.assertEqual(exchange['turns'][-1]['id'], newest)
        self.assertGreater(exchange['earlier_turns_omitted'], 0)
        self.assertEqual(len(exchange['turns']) + exchange['earlier_turns_omitted'], 8)
        self.assertLessEqual(len(json.dumps(exchange['turns'], ensure_ascii=False).encode()), 24000)

    def test_next_offset_is_offered_when_the_payload_bound_stops_a_page_early(self):
        for i in range(10):
            self.work(f'장전 {i} ' + '😀' * 1500, '😀' * 1500, request_key=f'preparation:b{i}:s', created=10 + i)
        self.age()
        caps = self.caps()
        page = caps.execute('search_conversation', {'query': '장전', 'limit': 10})
        self.assertLess(len(page['exchanges']), 10)
        self.assertEqual(page['next_offset'], len(page['exchanges']))

    def test_judgment_renders_at_most_three_exchanges(self):
        from personal_agent.memory_service import conversation_block, conversation_block_refs
        for i in range(5):
            self.work(f'회고 {i}', '답', request_key=f'preparation:j{i}:s', created=10 + i)
        self.age()
        rows = self.search('회고', limit=5)
        self.assertEqual(len(rows), 5)
        self.assertEqual(len(conversation_block_refs(conversation_block(rows, budget=9000))), 3)

    def test_character_budget_continues_after_a_restart(self):
        from personal_agent import agent_runtime
        self.work('장전 기록', '보고', request_key='preparation:c:s')
        self.age()
        caps = self.caps()
        result = caps.execute('search_conversation', {'query': '장전'})
        self.assertGreater(result['read_chars'], 0)
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (caps.job_id, 'search_conversation', 'succeeded', json.dumps({
                           'host_action': 'search_conversation',
                           'evidence': agent_runtime.evidence_summary('search_conversation', result)}), 1))
        restarted = Capabilities(self.store, None, {}, '', caps.job_id, lambda *args: None)
        with mock.patch('personal_agent.quickstart_store.CONVERSATION_WORK_CHARS', result['read_chars']):
            self.assertTrue(restarted.execute('search_conversation', {'query': '장전'})['budget_exhausted'])

    def test_injected_recall_keeps_the_work_delivery_for_a_preview_row(self):
        owner = self.exchange('미리 보기 질문', '계획 미리 보기', delivery='sent')
        with self.store.db() as db:
            db.execute("UPDATE messages SET delivery_projection='preview' WHERE job_id=? AND role='assistant'", (owner,))
        self.age()
        [row] = self.store.owner_words('미리')
        self.assertEqual((row['turns'][1]['delivered'], row['turns'][1]['delivery']), (True, 'sent'))

    def test_a_search_result_shows_the_text_around_the_match(self):
        work = self.work('일일 보고', '가' * 3000 + ' 몽중헌 판교점으로 변경 ' + '나' * 3000, request_key='preparation:sn:s')
        self.age()
        [row] = self.search('몽중헌')
        reply = row['turns'][1]
        self.assertIn('몽중헌', reply['content'])
        self.assertGreater(reply['snippet_from'], 0)
        self.assertEqual(len(reply['content']), CONVERSATION_TURN_CHARS + 1)
        # Reading the Work gives the text from its start.
        [full] = self.search(work_id=work)['exchanges']
        self.assertTrue(full['turns'][1]['content'].startswith('가'))
