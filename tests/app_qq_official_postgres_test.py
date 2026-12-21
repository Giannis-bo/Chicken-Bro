"""Official transport contracts using fixed queries, never general Chat."""
import importlib
import os
from pathlib import Path
import unittest
from uuid import uuid4
from server.app.channels.qq_official.policy import Trigger

@unittest.skipUnless(os.environ.get('QQ_OFFICIAL_TEST_DSN'), 'isolated official QQ test database required')
class OfficialPostgresTest(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.connect = lambda: psycopg.connect(os.environ['QQ_OFFICIAL_TEST_DSN'])
        self.bot = 'official:test_' + uuid4().hex
        with self.connect() as c:
            self.assertIn(c.execute('SELECT current_database()').fetchone()[0],
                          ('chickenbro_qq_official_tests','chickenbro_qq_official_integration_tests_20261016'))
            importlib.import_module('server.migrations.product.apply').apply_product_migrations(c, Path('server/migrations/product'))
            for p in sorted(Path('server/qq-official').glob('*.sql')):
                c.execute(p.read_text())
        from server.app.channels.qq_official.query_repository import QueryRepository
        self.repo = QueryRepository(self.connect, self.bot, ('group_A','group_B'))

    def event(self, mid=None, group='group_A', sender='member_A', text='/角色查询 Alice 服'):
        return Trigger(self.bot, group, sender, mid or 'msg_' + uuid4().hex, text)

    def tearDown(self):
        with self.connect() as c:
            c.execute("UPDATE qq_channel.inbox SET state='failed' WHERE bot_id=%s AND state IN ('pending','running')", (self.bot,))
            c.execute("UPDATE qq_channel.outbox SET state='failed' WHERE inbox_id IN (SELECT id FROM qq_channel.inbox WHERE bot_id=%s) AND state IN ('pending','sending')", (self.bot,))

    def admit(self, event, *, age=0):
        from datetime import datetime, timezone, timedelta
        return self.repo.accept_official(event, datetime.now(timezone.utc)-timedelta(seconds=age))

    def test_official_monitor_counts_work_without_claiming_any_messages(self):
        from server.app.channels.qq_official.queue_health import pending_counts
        event = self.event()
        self.assertTrue(self.admit(event))
        with self.connect() as conn:
            conn.execute('SET ROLE wow_app')
            before = pending_counts(conn)
            self.assertGreaterEqual(before[0], 1)
            self.assertEqual(pending_counts(conn), before)
            row = conn.execute("SELECT state FROM qq_channel.inbox WHERE bot_id=%s", (self.bot,)).fetchone()
            self.assertEqual(row, ('pending',))

    def test_private_monitor_publishes_real_counts_and_overdue_age_without_claims(self):
        import json
        import tempfile
        from types import SimpleNamespace
        from psycopg.conninfo import make_conninfo
        from server.app.channels.qq_official.queue_health import monitor, pending_counts
        self.assertTrue(self.admit(self.event(), age=360))
        with self.connect() as c:
            c.execute("""UPDATE qq_channel.inbox SET received_at=now()-interval '6 minutes'
                         WHERE bot_id=%s""",(self.bot,))
            before = pending_counts(c)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'heartbeat.json'
            settings = SimpleNamespace(worker_scope='qq_official', environment='candidate',
                worker_heartbeat_path=path, worker_heartbeat_ttl_seconds=60,
                database_url=make_conninfo(os.environ['QQ_OFFICIAL_TEST_DSN'], options='-c role=wow_app'))
            with self.assertLogs('server.app.channels.qq_official.queue_health',level='WARNING'):
                self.assertEqual(monitor(settings,'fixture',once=True),0)
            data = json.loads(path.read_bytes())
            self.assertEqual(data['schemaVersion'], 'chickenbro-worker-heartbeat-v2')
            lanes = data['lanes']
            self.assertEqual(set(lanes), {'qq_inbox','qq_outbox','qq_queries'})
            self.assertEqual(tuple(lanes[k]['pending'] for k in ('qq_inbox','qq_outbox','qq_queries')), before)
            for name in ('qq_inbox','qq_queries'):
                self.assertGreaterEqual(lanes[name]['oldestSeconds'],360)
                self.assertGreaterEqual(lanes[name]['overdue'],1)
            self.assertNotIn(self.bot,path.read_text())
            self.assertEqual(path.stat().st_mode & 0o077,0)
        with self.connect() as c:
            self.assertEqual(pending_counts(c),before)

    def test_provider_window_is_independent_of_local_queue_age(self):
        from server.app.channels.qq_official.queue_health import backlog
        self.assertTrue(self.admit(self.event()))
        self.assertTrue(self.admit(self.event(sender='other',text='/帮助')))
        with self.connect() as c:
            before = backlog(c)
            c.execute("""UPDATE qq_channel.official_messages m SET occurred_at=now()-interval '290 seconds'
                         FROM qq_channel.inbox i WHERE i.id=m.inbox_id AND i.bot_id=%s""",(self.bot,))
            after = backlog(c)
            for lane in ('qq_inbox','qq_queries','qq_outbox'):
                self.assertEqual(after[lane]['oldestSeconds'],before[lane]['oldestSeconds'])
                self.assertGreater(after[lane]['overdue'],before[lane]['overdue'])
        self.assertIsNone(self.repo.claim_send())

    def test_status_preserves_missing_character_despite_failed_profile_in_new_and_old_records(self):
        from datetime import datetime, timezone
        from server.app.channels.qq_official.query_commands import format_result
        from server.app.channels.qq_official.query_status import character_status, format_status
        packet = {'identity':'Alice', 'profile':{'source':'角色资料查询失败'},
                  'sections':[{'title':'团本','status':'not_found'},{'title':'大米','status':'not_found'}]}
        text = format_result(packet)
        status = character_status(packet)
        self.assertEqual(status['status'],'blocked')
        for summary in (status, {}):
            row = ('done','/角色查询 Alice 服',datetime.now(timezone.utc),text,
                   summary.get('status'),'character',summary.get('conclusion'))
            reply = format_status([row])
            self.assertIn('未找到角色',reply)
            self.assertNotIn('稍后重试',reply)
        unavailable = {**packet,'sections':[{'title':'团本','status':'unavailable'}]}
        self.assertEqual(character_status(unavailable)['status'],'unavailable')

    def test_disabled_principal_closes_pending_and_claimed_queries_without_reply(self):
        from server.app.channels.qq_official.queue_health import pending_counts
        with self.connect() as c:
            before = pending_counts(c)
        self.assertTrue(self.admit(self.event()))
        job = self.repo.claim_query()
        self.assertTrue(self.admit(self.event(sender='another')))
        self.assertTrue(self.admit(self.event(sender='help', text='/帮助')))
        with self.connect() as c:
            c.execute('UPDATE qq_channel.principals SET enabled=false WHERE bot_id=%s',(self.bot,))
        self.assertIsNone(self.repo.claim_query())
        self.assertFalse(self.repo.finish_query(job, 'late'))
        self.assertIsNone(self.repo.claim_send())
        with self.connect() as c:
            self.assertEqual(pending_counts(c), before)
            count = c.execute("""SELECT count(*) FROM qq_channel.inbox i JOIN qq_channel.official_queries q
                 ON q.inbox_id=i.id WHERE i.bot_id=%s AND i.state='failed' AND q.completed_at IS NOT NULL
                 AND q.lease_token IS NULL AND q.lease_expires_at IS NULL""",(self.bot,)).fetchone()
            self.assertEqual(count, (2,))

    def test_revoke_settles_work_in_its_own_group_before_another_poll(self):
        from server.app.channels.qq_official.queue_health import pending_counts
        with self.connect() as c:
            before = pending_counts(c)
        self.assertTrue(self.admit(self.event()))
        active = self.repo.claim_query()
        self.assertTrue(self.admit(self.event(group='group_B')))
        self.repo.revoke_group('group_A')
        with self.connect() as c:
            self.assertEqual(pending_counts(c), (before[0]+1,before[1],before[2]+1))
        self.assertFalse(self.repo.finish_query(active,'late'))
        self.assertTrue(self.repo.finish_query(self.repo.claim_query(),'active'))
        self.assertEqual(self.repo.claim_send()['group_id'],'group_B')

    def test_metadata_failure_does_not_strand_an_unclaimable_query(self):
        from psycopg.errors import NotNullViolation
        event = self.event()
        with self.assertRaises(NotNullViolation):
            self.repo.accept_official(event, None)
        with self.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM qq_channel.inbox WHERE bot_id=%s',
                                       (self.bot,)).fetchone(), (0,))
        self.assertTrue(self.admit(event))
        self.assertFalse(self.admit(event))
        self.assertIsNotNone(self.repo.claim_query())

    def test_fixed_queries_are_idempotent_and_sender_group_scoped_without_chat_runs(self):
        event=self.event();self.assertTrue(self.admit(event));self.assertFalse(self.admit(event))
        self.admit(self.event(sender='member_B'));self.admit(self.event(group='group_B'))
        with self.connect() as c:
            owners=c.execute('SELECT user_id FROM qq_channel.principals WHERE bot_id=%s',(self.bot,)).fetchall()
            self.assertEqual(len(owners),3)
            self.assertEqual(c.execute('SELECT count(*) FROM chat.agent_runs WHERE user_id=ANY(%s)',([x[0] for x in owners],)).fetchone()[0],0)
        results=[]
        while job:=self.repo.claim_query():
            self.assertTrue(self.repo.finish_query(job,'本人结果'));results.append(job['user_id'])
        self.assertEqual(len(set(results)),3)

    def test_shared_five_reply_budget_and_expired_answer_is_retrievable(self):
        event=self.event(text='/帮助');self.admit(event)
        with self.connect() as c:
            inbox=c.execute('SELECT id FROM qq_channel.inbox WHERE bot_id=%s',(self.bot,)).fetchone()[0]
            self.repo._reply(c.cursor(),inbox,'extra','x'*7500)
        sequences=[]
        while item:=self.repo.claim_send():
            sequences.append(item['sequence']);self.repo.finish_send(item['id'],'receipt_'+str(item['sequence']))
        self.assertEqual(sequences,[1,2,3,4,5]);self.assertIsNone(self.repo.claim_send())
        old=self.event();self.admit(old,age=400)
        self.assertTrue(self.repo.finish_query(self.repo.claim_query(),'本人旧结果'))
        self.assertIsNone(self.repo.claim_send())
        self.admit(self.event(text='/状态'));self.assertIn('结论：本人旧结果',self.repo.claim_send()['text'])

    def test_recent_status_does_not_expose_other_group_or_bot_queries(self):
        for group, sender, result in (
            ('group_A','member_A','当前群本人结果'),
            ('group_B','member_A','其他群本人结果'),
            ('group_A','member_B','其他群友结果'),
        ):
            self.admit(self.event(group=group,sender=sender))
            self.repo.finish_query(self.repo.claim_query(),result)
        from server.app.channels.qq_official.query_repository import QueryRepository
        other = QueryRepository(self.connect,self.bot+'_other',('group_A',))
        from datetime import datetime, timezone
        event = Trigger(other.bot,'group_A','member_A','other_message','/角色查询 Other 服')
        self.assertTrue(other.accept_official(event,datetime.now(timezone.utc)))
        other.finish_query(other.claim_query(),'其他机器人结果')
        event = self.event(text='/状态')
        self.admit(event)
        with self.connect() as c:
            reply = c.execute('''SELECT o.content FROM qq_channel.outbox o
                JOIN qq_channel.inbox i ON i.id=o.inbox_id
                WHERE i.bot_id=%s AND i.message_id=%s''',(self.bot,event.message_id)).fetchone()[0]
        self.assertIn('结论：当前群本人结果',reply)
        self.assertNotIn('其他',reply)

    def test_uncertain_sends_are_not_replayed_after_restart(self):
        self.admit(self.event(text='/帮助'));item=self.repo.claim_send();self.assertIsNotNone(item)
        self.repo.recover_sends();self.assertIsNone(self.repo.claim_send())
        with self.connect() as c:self.assertEqual(c.execute('SELECT state FROM qq_channel.outbox WHERE id=%s',(item['id'],)).fetchone()[0],'uncertain')

    def test_guidance_has_no_canned_queue_reply_and_no_general_chat(self):
        self.admit(self.event(text='你好'));self.assertEqual(self.repo.pending_outbox(),[])
        job=self.repo.claim_query();self.assertEqual(job['request']['kind'],'guidance')
        self.assertTrue(self.repo.finish_query(job,'鸡哥在这儿。'))
        item=self.repo.claim_send();self.assertEqual((item['text'],item['sequence']),('鸡哥在这儿。',1))

    def test_revoked_group_cannot_start_queries_or_send_results(self):
        self.admit(self.event());self.repo.revoke_group('group_A')
        self.assertIsNone(self.repo.claim_query());self.assertIsNone(self.repo.claim_send())

    def test_revocation_also_rejects_new_members_and_survives_repository_restart(self):
        self.admit(self.event());self.repo.revoke_group('group_A')
        from server.app.channels.qq_official.query_repository import QueryRepository
        restarted=QueryRepository(self.connect,self.bot,('group_A',))
        self.assertFalse(restarted.accept_official(self.event(sender='new_member'),__import__('datetime').datetime.now(__import__('datetime').timezone.utc)))
        self.assertIsNone(restarted.claim_query());self.assertIsNone(restarted.claim_send())

    def test_runtime_role_can_complete_queries_and_persist_revocation_without_ddl(self):
        import psycopg
        self.repo.connect = lambda: psycopg.connect(os.environ['QQ_OFFICIAL_TEST_DSN'], options='-c role=wow_app')
        event=self.event();self.assertTrue(self.admit(event))
        job=self.repo.claim_query();self.assertIsNotNone(job)
        self.assertTrue(self.repo.finish_query(job,'最小权限结果'))
        item=self.repo.claim_send();self.assertEqual(item['text'],'最小权限结果')
        self.repo.finish_send(item['id'],'test_receipt')
        self.repo.revoke_group('group_A');self.assertFalse(self.admit(self.event(sender='new_member')))
        with self.repo.connect() as c:
            self.assertEqual(c.execute('SELECT current_user').fetchone()[0],'wow_app')
            self.assertFalse(c.execute("SELECT has_schema_privilege(current_user,'qq_channel','CREATE')").fetchone()[0])
