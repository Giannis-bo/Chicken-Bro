import importlib
import os
from pathlib import Path
import threading
import time
import unittest
from tests import app_qq_official_postgres_test as transport


@unittest.skipUnless(os.environ.get('QQ_OFFICIAL_TEST_DSN'), 'isolated official QQ test database required')
class CharacterQueryPostgresTest(unittest.TestCase):
    event = transport.OfficialPostgresTest.event
    admit = transport.OfficialPostgresTest.admit
    tearDown = transport.OfficialPostgresTest.tearDown

    def setUp(self):
        transport.OfficialPostgresTest.setUp(self)
        try:
            module = importlib.import_module('server.app.channels.qq_official.query_repository')
        except ImportError:
            self.fail('durable fixed query route not implemented')
        with self.connect() as c:
            c.execute(Path('server/qq-official/002_queries.sql').read_text())
            c.execute(Path('server/qq-official/003_battles.sql').read_text())
        self.repo = module.QueryRepository(self.connect, self.bot, ('group_A',))

    def test_unrecognized_text_only_creates_guidance_and_never_general_chat(self):
        for text in ('你好','/游戏 poe2','/新会话','帮我跑 SimC','/角色查询'):
            self.assertTrue(self.admit(self.event(text=text)))
            job = self.repo.claim_query()
            if text == '/角色查询':
                self.assertIsNone(job)
            else:
                self.assertEqual(job['request'], {'kind': 'guidance', 'message': text})
                self.assertTrue(self.repo.finish_query(job,'功能引导'))
        self.assertIsNone(self.repo.claim_query())
        e = self.event(text='/角色查询 Giannis 白银之手')
        self.assertTrue(self.admit(e)); self.assertFalse(self.admit(e))
        job = self.repo.claim_query()
        self.assertEqual((job['request']['name'],job['request']['region']),('Giannis','cn'))
        self.assertTrue(self.repo.finish_query(job,'客观结果'))
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM chat.agent_runs WHERE user_id IN (SELECT user_id FROM qq_channel.principals WHERE bot_id=%s)',(self.bot,)).fetchone()[0],0)
            self.assertEqual(c.execute("SELECT count(*) FROM qq_channel.official_queries q JOIN qq_channel.inbox i ON i.id=q.inbox_id WHERE i.bot_id=%s AND q.request->>'kind'!='guidance'",(self.bot,)).fetchone()[0],1)

    def test_second_user_results_and_status_are_owner_scoped(self):
        self.admit(self.event(text='/角色查询 Alice 服'))
        self.admit(self.event(text='/角色查询 Bob 服',sender='member_B'))
        a = self.repo.claim_query(); b = self.repo.claim_query()
        self.assertNotEqual(a['user_id'],b['user_id'])
        self.repo.finish_query(b,'Bob 结果'); self.repo.finish_query(a,'Alice 结果')
        e = self.event(text='/状态')
        self.admit(e)
        with self.connect() as c:
            reply=c.execute('SELECT o.content FROM qq_channel.outbox o JOIN qq_channel.inbox i ON i.id=o.inbox_id WHERE i.bot_id=%s AND i.message_id=%s',(self.bot,e.message_id)).fetchone()[0]
        self.assertIn('结论：Alice 结果',reply)
        self.assertNotIn('Bob',reply)

    def test_expired_lease_is_reclaimed_and_old_worker_cannot_finish(self):
        self.admit(self.event(text='/角色查询 玩家 服'))
        old = self.repo.claim_query()
        with self.connect() as c:
            c.execute("UPDATE qq_channel.official_queries SET lease_expires_at=now()-interval '1 second' WHERE inbox_id=%s",(old['id'],))
        new = self.repo.claim_query()
        self.assertNotEqual(new['lease_token'],old['lease_token'])
        self.assertFalse(self.repo.finish_query(old,'旧结果'))
        self.assertTrue(self.repo.finish_query(new,'新结果'))
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT result_text FROM qq_channel.official_queries WHERE inbox_id=%s',(old['id'],)).fetchone()[0],'新结果')

    def test_revoked_or_disallowed_group_cannot_be_claimed_or_sent(self):
        self.assertFalse(self.admit(self.event(group='group_B',text='/角色查询 玩家 服')))
        self.admit(self.event(text='/角色查询 玩家 服'))
        self.repo.revoke_group('group_A')
        self.assertIsNone(self.repo.claim_query())
        self.assertIsNone(self.repo.claim_send())

    def test_expired_reply_can_be_retrieved_and_one_user_cannot_flood_queue(self):
        self.admit(self.event(text='/角色查询 玩家 服'),age=400)
        self.admit(self.event(text='/角色查询 第二个 服'))
        job = self.repo.claim_query()
        self.assertEqual(job['request']['name'],'玩家')
        self.repo.finish_query(job,'结果已保存')
        self.assertIsNone(self.repo.claim_query())
        while item := self.repo.claim_send(): self.repo.finish_send(item['id'],'test_receipt')
        e=self.event(text='/状态');self.admit(e)
        self.assertIn('结论：结果已保存',self.repo.claim_send()['text'])

    def status_reply(self):
        event = self.event(text='/状态')
        self.assertTrue(self.admit(event))
        with self.connect() as c:
            rows = c.execute('''SELECT o.content FROM qq_channel.outbox o
                JOIN qq_channel.inbox i ON i.id=o.inbox_id
                WHERE i.bot_id=%s AND i.message_id=%s ORDER BY o.part''',
                (self.bot,event.message_id)).fetchall()
        self.assertEqual(len(rows),1)
        return rows[0][0]

    def test_status_lists_three_latest_actions_and_excludes_guidance_and_commands(self):
        for name in ('Oldest','Second','Third'):
            self.admit(self.event(text='/角色查询 '+name+' 服'))
            self.repo.finish_query(self.repo.claim_query(),name+' 查询结论')
        self.admit(self.event(text='你能做啥'))
        self.repo.finish_query(self.repo.claim_query(),'功能引导')
        self.admit(self.event(text='/帮助'))
        self.admit(self.event(text='/角色大米查询 Newest 服 诸王+12'))
        reply = self.status_reply()
        self.assertIn('最近 3 条查询',reply)
        self.assertNotIn('Oldest',reply)
        self.assertNotIn('功能引导',reply)
        self.assertIn(r'/角色大米查询 Newest 服 诸王\+12',reply)
        self.assertLess(reply.index('Newest'),reply.index('Third'))
        self.assertLess(reply.index('Third'),reply.index('Second'))
        self.assertIn('状态：等待中',reply)
        self.assertIn('结论：等待处理，暂无结论。',reply)
        self.assertEqual(reply.count('状态：已完成'),2)
        self.assertIn('结论：Third 查询结论',reply)
        self.assertEqual(self.status_reply(),reply)

    def test_status_distinguishes_running_failed_and_missing_results(self):
        self.admit(self.event())
        job = self.repo.claim_query()
        with self.connect() as c:
            c.execute("UPDATE qq_channel.inbox SET received_at='2026-10-19 17:30:00+00' WHERE id=%s",(job['id'],))
        reply = self.status_reply()
        self.assertIn('10-20 01:30',reply)
        self.assertIn('状态：查询中',reply)
        self.assertIn('结论：正在查询，暂无结论。',reply)
        self.repo.finish_query(job,'数据查询失败，请稍后重试。',failed=True)
        reply = self.status_reply()
        self.assertIn('状态：失败',reply)
        self.assertIn('结论：数据查询失败，请稍后重试。',reply)
        with self.connect() as c:
            c.execute("UPDATE qq_channel.official_queries SET result_text='' WHERE inbox_id=%s",(job['id'],))
        self.assertIn('结论：查询未完成，请重新发送查询命令。',self.status_reply())

    def test_status_does_not_call_missing_or_blocked_battle_results_completed(self):
        for packet_status, result in (
            ('missing_context','请先发送 /战斗分析 WCL报告链接。'),
            ('stale_context','请重新分析当前战斗。'),
            ('blocked','当前报告或场次不可分析。'),
        ):
            self.admit(self.event(text='/战斗详情-大腿'))
            self.repo.finish_query(self.repo.claim_query(),result,packet={'status':packet_status})
        reply = self.status_reply()
        self.assertEqual(reply.count('状态：未完成'),3)
        self.assertNotIn('状态：已完成',reply)
        self.assertIn('结论：当前报告或场次不可分析。',reply)

    def test_status_shows_brief_battle_conclusion_and_selection_state(self):
        url = 'https://www.warcraftlogs.com/reports/ABCDEFGHIJKLMNOP'
        self.admit(self.event(text='/战斗分析 '+url+' 场次=5'))
        job = self.repo.claim_query()
        text = '# 诸王之眠 · 战斗分析\n**大秘境+12｜已完成｜22:15｜5人**\n\n本场完成，死亡1次。\n\n🏆 扛住场面的\n'+'人物分析。'*500
        self.repo.finish_query(job,text,packet={'status':'ready'})
        reply = self.status_reply()
        self.assertIn('/战斗分析 WCL报告 场次=5',reply)
        self.assertIn('结论：本场完成，死亡1次。',reply)
        self.assertNotIn('人物分析',reply)
        self.assertLessEqual(len(reply),1500)
        self.admit(self.event(text='/战斗分析 '+url))
        self.repo.finish_query(self.repo.claim_query(),'# 请选择战斗场次\n\n**第5场 · 诸王之眠**\n发送：/战斗分析 '+url+' 场次=编号',
                               packet={'status':'selection'})
        reply = self.status_reply()
        self.assertIn('状态：待选择',reply)
        self.assertIn('结论：请选择战斗场次后重新查询。',reply)

    def test_status_remains_one_message_with_long_formatted_results(self):
        for name in ('First','Second','Third'):
            self.admit(self.event(text='/角色查询 '+name+' 服'))
            self.repo.finish_query(self.repo.claim_query(),'# '+name+'\n\n'+r'中文\_\*'*600)
        reply = self.status_reply()
        self.assertIn('最近 3 条查询',reply)
        self.assertLessEqual(len(reply),1500)
        self.assertEqual(reply.count('结论：'),3)

    def test_real_format_character_history_distinguishes_failure_partial_selection_and_score(self):
        from concurrent.futures import Future
        from server.app.channels.qq_official.query_service import QueryService
        service = QueryService(self.repo, None)
        self.addCleanup(service.close)
        row = {'name':'诸王之眠','level':12,'timed':True,'spec':'元素','metric':'DPS','percentile':88,
               'recordedAt':'2026-10-01T08:00:00Z', 'reportUrl':'https://www.warcraftlogs.com/reports/ABCDEFGHIJKLMNOP?fight=1'}
        for status, expected, conclusion, rows in (
                ('unavailable','失败','查询失败',[]), ('ok','已完成','诸王之眠',[row]),
                ('partial','部分完成','诸王之眠',[row]), ('selection','待选择','完整名称',[]),
                ('no_records','已完成','暂无公开记录',[]), ('hidden','未完成','公开查询不可用',[])):
            with self.subTest(status=status):
                self.admit(self.event(text='/角色大米查询 Newest 服'))
                job = self.repo.claim_query()
                future = Future()
                future.set_result({'identity':'Newest','sections':[{'title':'大秘境','status':status,
                    'scope':'当前赛季','rows':rows, 'message':'请使用完整名称'}], 'queriedAt':'now'})
                service.active[future] = job
                service.advance()
                latest = self.status_reply().split('**2.')[0]
                self.assertIn('状态：'+expected, latest)
                self.assertIn(conclusion, latest)
                if rows:
                    self.assertIn('88（紫分）', latest)
                    self.assertNotIn('warcraftlogs', latest)
                with self.connect() as c:
                    state, packet = c.execute("""SELECT i.state,q.result_packet FROM qq_channel.official_queries q
                        JOIN qq_channel.inbox i ON i.id=q.inbox_id WHERE i.id=%s""",(job['id'],)).fetchone()
                self.assertEqual(state, 'failed' if status == 'unavailable' else 'done')
                if status in ('partial','selection'):
                    # The previous gateway only knows the generic status field.
                    self.assertEqual(set(packet), {'schema','status','conclusion','characterStatus'})
                    self.assertEqual(packet['status'], 'blocked')
                    self.assertEqual(packet['characterStatus'], status)
                else:
                    self.assertEqual(set(packet), {'schema','status','conclusion'})
                self.assertLessEqual(len(packet['conclusion']), 220)

    def test_historical_character_text_extracts_facts_and_failure_without_packet(self):
        from server.app.channels.qq_official.query_commands import format_result
        for status, rows in [('ok',[{'name':'首领一','difficulty':'英雄','metric':'DPS','percentile':96}]),
                             ('unavailable',[])]:
            self.admit(self.event(text='/角色团本查询 玩家 服'))
            text = format_result({'identity':'玩家','sections':[{'title':'团本','scope':'当前赛季',
                                   'status':status,'rows':rows}], 'queriedAt':'now'})
            self.repo.finish_query(self.repo.claim_query(), text)
        card = self.status_reply()
        self.assertIn('状态：失败',card)
        self.assertIn('首领一',card)
        self.assertIn('96（橙分）',card)
        self.assertNotIn('结论：当前赛季',card)

    def test_two_source_reads_do_not_block_gateway_thread(self):
        from server.app.channels.qq_official.query_service import QueryService
        entered = threading.Event(); release = threading.Event()
        class Source:
            def query(inner, request):
                entered.set(); release.wait(3)
                return {'identity':request.name,'queriedAt':'now','sections':[]}
        self.admit(self.event(text='/角色查询 Alice 服'))
        self.admit(self.event(text='/角色查询 Bob 服',sender='member_B'))
        service=QueryService(self.repo,Source())
        started=time.monotonic();service.advance()
        self.assertLess(time.monotonic()-started,1)
        self.assertTrue(entered.wait(1))
        with self.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM qq_channel.inbox WHERE bot_id=%s AND state='running'",(self.bot,)).fetchone()[0],2)
        release.set()
        try:
            deadline=time.monotonic()+3
            while service.active and time.monotonic()<deadline:
                service.advance();time.sleep(.01)
            self.assertFalse(service.active)
        finally:service.close()


if __name__ == '__main__': unittest.main()
