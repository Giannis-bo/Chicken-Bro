import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from server.app.identity.domain import Principal
from server.app.poe2.application import Poe2Application, Poe2Error
from server.app.poe2.domain import Poe2Build
from server.app.poe2.engine import LEGACY_VERSION, RELEASE_VERSION
from server.app.poe2.repository import LeaseLost, PostgresPoe2Repository
from server.app.poe2.worker import Poe2Worker


XML = "<PathOfBuilding2><Build/></PathOfBuilding2>"


class FakeEngine:
    def preflight(self, source, version):
        if version != LEGACY_VERSION:
            raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')

    def calculate(self, source, changes=None):
        import base64, hashlib, zlib
        exported = (source + '\n').encode()
        return {'stats':{'Life':100+(changes or {}).get('level',0)},'summary':{'className':'Test','treeVersion':'0_5'},
            'inputSha256':hashlib.sha256(source.encode()).hexdigest(),'outputSha256':hashlib.sha256(exported).hexdigest(),
            'exportCode':base64.urlsafe_b64encode(zlib.compress(exported)).decode(),
            'engineVersion':LEGACY_VERSION,'changes':changes or {}, 'scope':'test', 'effectiveConfig':{},
            'unsupported':[], 'skills':[], 'allocatedNodes':[]}


class BusyEngine(FakeEngine):
    def calculate(self, source, changes=None):
        raise RuntimeError('POE2_ENGINE_BUSY')


@unittest.skipUnless(os.environ.get('POE2_TEST_DATABASE_URL') or os.environ.get('WOW_PG_TEST_DSN_V2'),
                     'requires isolated POE2 PostgreSQL')
class Poe2PostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.psycopg=psycopg
        cls.url=os.environ.get('POE2_TEST_DATABASE_URL') or os.environ['WOW_PG_TEST_DSN_V2']
        def connect():
            connection=psycopg.connect(cls.url)
            if os.environ.get('POE2_TEST_ROLE') == 'wow_app':
                with connection.cursor() as cursor:cursor.execute('SET ROLE wow_app')
            return connection
        cls.connect=staticmethod(connect); cls.admin_connect=staticmethod(lambda:psycopg.connect(cls.url))
        cls.repo=PostgresPoe2Repository(connect); cls.app=Poe2Application(cls.repo,FakeEngine())

    def setUp(self):
        self.owner,self.other=uuid4(),uuid4()
        with self.admin_connect() as c:
            with c.cursor() as cur:
                for user in (self.owner,self.other):
                    cur.execute("INSERT INTO identity.users(id,created_at,updated_at) VALUES (%s,now(),now())",(user,))

    def tearDown(self):
        with self.admin_connect() as c:
            with c.cursor() as cur:cur.execute('DELETE FROM identity.users WHERE id IN (%s,%s)',(self.owner,self.other))

    def build(self):
        now=datetime.now(timezone.utc); xml='<PathOfBuilding2><Build/></PathOfBuilding2>'
        b=Poe2Build(uuid4(),self.owner,'test',xml,'0.3','Standard','a'*64,LEGACY_VERSION,'export',{},now)
        return self.repo.create_build(b)

    def test_owner_scope_idempotency_and_filtering(self):
        b=self.build(); owner=Principal(self.owner,'web_cookie'); other=Principal(self.other,'web_cookie')
        first=self.app.submit_job(owner,b.id,{'level':10},'same')
        replay=self.app.submit_job(owner,b.id,{'level':10},'same')
        self.assertEqual(first.id,replay.id)
        with self.assertRaises(Poe2Error) as conflict:self.app.submit_job(owner,b.id,{'level':11},'same')
        self.assertEqual(conflict.exception.code,'POE2_IDEMPOTENCY_CONFLICT')
        with self.assertRaises(Poe2Error):self.app.read_build(other,b.id)
        with self.assertRaises(Poe2Error):self.app.read_job(other,first.id)
        self.assertEqual([x.id for x in self.app.list_jobs(owner,b.id)],[first.id])

    def test_legacy_overview_reuses_off_page_baseline_without_changing_manual_recalculation(self):
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        baseline = self.app.baseline_job(owner, build.id)
        for level in range(20, 71):
            self.app.submit_job(owner, build.id, {'level':level}, f'level:{level}')
        page = self.app.job_history(owner, build.id)
        self.assertEqual(len(page['items']), 50)
        self.assertEqual(page['baseline']['id'], str(baseline.id))
        key = f'overview:{build.id}'
        for _ in range(2):
            self.assertEqual(self.app.submit_job(owner, build.id, {}, key).id, baseline.id)
        self.assertEqual(len(self.repo.list_jobs(self.owner, build.id, limit=100)), 52)
        manual = self.app.submit_job(owner, build.id, {}, 'recalculate')
        self.assertNotEqual(manual.id, baseline.id)
        self.assertEqual(self.app.submit_job(owner, build.id, {}, key).id, baseline.id)
        with self.assertRaises(Poe2Error) as conflict:
            self.app.submit_job(owner, build.id, {'level':85}, key)
        self.assertEqual(conflict.exception.code, 'POE2_IDEMPOTENCY_CONFLICT')

    def test_valid_baseline_and_inflight_work_survive_newer_damaged_result(self):
        from unittest.mock import Mock
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        baseline = self.app.baseline_job(owner, build.id)
        worker = Poe2Worker(self.repo, FakeEngine())
        charge = Mock()
        for changes, prefix in (({}, 'base'), ({'level': 86}, 'changed')):
            broken = self.app.submit_job(owner, build.id, changes, prefix)
            self.assertTrue(worker.run_once())
            with self.admin_connect() as db:
                db.execute("""UPDATE poe2.jobs SET result_json=jsonb_set(result_json,'{stats,Life}','0')
                    WHERE id=%s""", (broken.id,))
            first = self.app.submit_job(owner, build.id, changes, prefix+'-1', reuse=True, admit=charge)
            replay = self.app.submit_job(owner, build.id, changes, prefix+'-2', reuse=True, admit=charge)
            self.assertEqual(first.id, replay.id)
            if not changes:
                self.assertEqual(first.id, baseline.id)
                self.assertEqual(self.app.baseline_job(owner, build.id).id, baseline.id)
                charge.assert_not_called()
            else:
                self.assertEqual(first.status.value, 'queued')
                charge.assert_called_once()

    def test_history_quarantines_bad_exports_and_shapes_but_preserves_old_exact_bytes(self):
        from psycopg.types.json import Jsonb
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        original = self.app.baseline_job(owner, build.id)
        other = self.app.submit_job(owner, build.id, {'level':85}, 'valid')
        self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
        for key, invalid in (('outputSha256', None), ('outputSha256', 'a'*64), ('exportCode', 'invalid'),
                             ('scope', ''), ('unsupported', [1]), ('effectiveConfig', []), ('allocatedNodes', {}),
                             ('skills', None), ('changes', []), ('skillSetup', ['bad']), ('userId', 'hidden')):
            with self.subTest(key=key), self.admin_connect() as db:
                bad = {**original.result, key:invalid}
                if invalid is None:
                    del bad[key]
                db.execute("UPDATE poe2.jobs SET result_json=%s WHERE id=%s", (Jsonb(bad), original.id))
                db.commit()
                page = self.app.job_history(owner, build.id)
                self.assertIsNone(page['baselineJobId'])
                rows = {row['id']:row for row in page['items']}
                self.assertEqual(rows[str(other.id)]['status'], 'succeeded')
                self.assertEqual(rows[str(original.id)]['status'], 'failed')
                self.assertIsNone(rows[str(original.id)]['result'])
        with self.admin_connect() as db:
            db.execute("UPDATE poe2.jobs SET result_json=%s WHERE id=%s", (Jsonb(original.result), original.id))
        self.assertEqual(self.app.baseline_job(owner, build.id).id, original.id)

    def test_history_replaces_same_page_pending_baseline_with_its_verified_terminal_record(self):
        from unittest.mock import patch
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        pending = self.app.submit_job(owner, build.id, {}, 'recalculate')
        read = self.repo.job_page
        def finish_between_queries(*args):
            page = read(*args)
            self.assertEqual(page[0].status.value, 'queued')
            self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
            return page
        with patch.object(self.repo, 'job_page', side_effect=finish_between_queries):
            result = self.app.job_history(owner, build.id)
        self.assertEqual(result['baselineJobId'], str(pending.id))
        self.assertNotIn('baseline', result)
        self.assertEqual(result['items'][0]['status'], 'succeeded')

    def test_conflicting_direct_and_alias_keys_fail_closed(self):
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        first = self.app.submit_job(owner, build.id, {'level': 80}, 'original')
        with self.admin_connect() as db:
            db.execute("""INSERT INTO poe2.jobs(id,user_id,build_id,idempotency_key,request_hash,changes_json,status)
                        SELECT %s,user_id,build_id,'alias',request_hash,changes_json,status FROM poe2.jobs WHERE id=%s""",
                       (uuid4(), first.id))
            db.execute("INSERT INTO poe2.job_replays(user_id,request_key,job_id,request_hash) VALUES(%s,'alias',%s,%s)",
                       (owner.user_id,first.id,first.request_hash))
        with self.assertRaisesRegex(Poe2Error, 'POE2_IDEMPOTENCY_CONFLICT'):
            self.app.submit_job(owner, build.id, {'level': 80}, 'alias')

    def test_history_paginates_51_candidates_without_recomputing_or_charging(self):
        from unittest.mock import patch
        owner, other = Principal(self.owner, 'web_cookie'), Principal(self.other, 'web_cookie')
        build = self.app.import_build(owner, XML)
        original = self.app.baseline_job(owner, build.id)
        for index in range(51):
            self.app.submit_job(owner, build.id, {'level': index + 10}, f'level-{index}')
        # Make the sort key tie across pages.
        with self.admin_connect() as db:
            db.execute("UPDATE poe2.jobs SET created_at=now() WHERE user_id=%s AND id<>%s", (self.owner, original.id))
        def usage():
            with self.admin_connect() as db:
                return db.execute("""SELECT (SELECT count(*) FROM poe2.jobs WHERE user_id=%s),
                    (SELECT jsonb_agg(budget ORDER BY id) FROM chat.research_sessions WHERE user_id=%s),
                    (SELECT count(*) FROM poe2.job_replays WHERE user_id=%s)""", (self.owner,)*3).fetchone()
        before = usage()
        with patch.object(self.app.engine, 'calculate', side_effect=AssertionError), \
                patch.object(self.repo, 'create_job', side_effect=AssertionError):
            for _ in range(2):
                detail = self.app.build_detail(owner, build.id)
                self.assertEqual(detail['baselineJobId'], str(original.id))
                page = self.app.job_history(owner, build.id, 50)
                self.assertEqual(len(page['items']), 50)
                self.assertEqual(page['baseline']['id'], str(original.id))
                self.assertEqual(page['baselineJobId'], str(original.id))
                tail = self.app.job_history(owner, build.id, 50, page['nextCursor'])
                self.assertEqual(len({job['id'] for job in page['items'] + tail['items']}), 52)
                self.assertIsNone(tail['nextCursor'])
            with self.assertRaisesRegex(Poe2Error, 'POE2_BUILD_NOT_FOUND'):
                self.app.build_detail(other, build.id)
            with self.assertRaisesRegex(Poe2Error, 'POE2_CURSOR_INVALID'):
                self.app.job_history(other, None, 10, page['nextCursor'])
            with self.assertRaisesRegex(Poe2Error, 'POE2_CURSOR_INVALID'):
                self.app.job_history(owner, self.build().id, 10, page['nextCursor'])
        self.assertEqual(usage(), before)

    def test_corrupt_baseline_is_quarantined_and_manual_recalculation_is_possible(self):
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        original = self.app.baseline_job(owner, build.id)
        with self.admin_connect() as db:
            db.execute("""UPDATE poe2.jobs SET result_json=jsonb_set(result_json, '{stats,Life}', '0')
                       WHERE id=%s""", (original.id,))
        self.assertIsNone(self.app.build_detail(owner, build.id)['baselineJobId'])
        page = self.app.job_history(owner, build.id, 50)
        self.assertIsNone(page['baselineJobId'])
        self.assertIsNone(page['items'][0]['result'])
        self.assertEqual(page['items'][0]['status'], 'failed')
        fresh = self.app.submit_job(owner, build.id, {}, 'manual-refresh')
        self.assertNotEqual(fresh.id, original.id)
        with self.assertRaisesRegex(Poe2Error, 'POE2_COMPARISON_NOT_READY'):
            self.app.compare(owner, [original.id, fresh.id])

    def test_soft_delete_is_owner_scoped_and_hides_build_and_jobs(self):
        b=self.build(); owner=Principal(self.owner,'web_cookie'); other=Principal(self.other,'web_cookie')
        job=self.app.submit_job(owner,b.id,{},'delete-test')
        with self.assertRaises(Poe2Error):self.app.delete_build(other,b.id)
        self.assertIsNotNone(self.repo.get_build(self.owner,b.id))
        self.assertEqual(self.app.delete_build(owner,b.id),{'deleted':True})
        self.assertEqual(self.app.delete_build(owner,b.id),{'deleted':True})
        self.assertEqual(self.app.list_builds(owner),[])
        self.assertEqual(self.app.list_jobs(owner),[])
        with self.assertRaises(Poe2Error):self.app.read_build(owner,b.id)
        with self.assertRaises(Poe2Error):self.app.read_job(owner,job.id)
        with self.assertRaises(Poe2Error):self.app.submit_job(owner,b.id,{},'delete-test')
        with self.admin_connect() as c:
            row=c.execute('SELECT deleted_at,source_xml FROM poe2.builds WHERE id=%s',(b.id,)).fetchone()
        self.assertIsNotNone(row[0]); self.assertEqual(row[1],b.source_xml)

    def test_chat_reuses_imported_baseline_and_concurrent_candidates(self):
        from concurrent.futures import ThreadPoolExecutor
        owner=Principal(self.owner,'web_cookie')
        build=self.app.import_build(owner,'<PathOfBuilding2><Build/></PathOfBuilding2>')
        charged=[]
        baseline=self.app.baseline_job(owner,build.id)
        replay=self.app.submit_job(owner,build.id,{},'fresh-baseline',reuse=True,admit=lambda key, cursor: charged.append(key))
        self.assertEqual(replay.id,baseline.id); self.assertEqual(charged,[])
        def submit(i):return self.app.submit_job(owner,build.id,{'level':90},str(i),reuse=True,admit=lambda key, cursor: charged.append(key))
        with ThreadPoolExecutor(max_workers=2) as pool:jobs=list(pool.map(submit,range(2)))
        self.assertEqual(jobs[0].id,jobs[1].id); self.assertEqual(len(charged),1)
        with self.assertRaises(Poe2Error):self.app.submit_job(owner,build.id,{'level':91},jobs[0].idempotency_key,reuse=True)
        # Changing the active installation must not reassign saved builds.
        from unittest.mock import patch
        with patch.dict(os.environ,{'POE2_ENGINE_VERSION':RELEASE_VERSION}):
            self.assertEqual(self.app.baseline_job(owner,build.id).id,baseline.id)
            fresh=self.app.submit_job(owner,build.id,{},'new-engine',reuse=True,admit=lambda key, cursor: charged.append(key))
            self.assertEqual(fresh.id,baseline.id)
            self.assertEqual(len(charged),1)

    def test_reuse_requires_current_build_input_and_recorded_engine(self):
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, '<PathOfBuilding2><Build/></PathOfBuilding2>')
        baseline = self.app.baseline_job(owner, build.id)
        for key, wrong in [('inputSha256', '0'*64), ('engineVersion', RELEASE_VERSION)]:
            with self.subTest(key=key), self.admin_connect() as c:
                c.execute('UPDATE poe2.jobs SET result_json=jsonb_set(result_json,%s,to_jsonb(%s::text)) WHERE id=%s',
                          ([key], wrong, baseline.id))
                c.commit()
                self.assertIsNone(self.app.baseline_job(owner, build.id))
                c.execute('UPDATE poe2.jobs SET result_json=jsonb_set(result_json,%s,to_jsonb(%s::text)) WHERE id=%s',
                          ([key], baseline.result[key], baseline.id))

    def test_admission_failure_does_not_create_job(self):
        build=self.build(); owner=Principal(self.owner,'web_cookie')
        def reject(key, cursor):raise RuntimeError('budget exhausted')
        with self.assertRaisesRegex(RuntimeError,'budget exhausted'):
            self.app.submit_job(owner,build.id,{'level':99},'blocked',reuse=True,admit=reject)
        self.assertEqual(self.app.list_jobs(owner,build.id),[])

    def test_two_matching_but_wrong_results_are_not_exported_or_compared(self):
        from server.app.poe2.worker import Poe2Worker
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, '<PathOfBuilding2><Build/></PathOfBuilding2>')
        baseline = self.app.baseline_job(owner, build.id)
        change = self.app.submit_job(owner,build.id,{'level':99},'change')
        self.assertTrue(Poe2Worker(self.repo,FakeEngine()).run_once())
        self.assertIn('metrics', self.app.compare(owner,[baseline.id,change.id]))
        with self.admin_connect() as c:
            c.execute("""UPDATE poe2.jobs SET result_json = jsonb_set(result_json, '{inputSha256}', to_jsonb(%s::text))
                         WHERE build_id=%s AND user_id=%s""", ('0'*64,build.id,self.owner))
        for job in [self.app.read_job(owner, change.id), *self.app.list_jobs(owner,build.id),
                    *self.app.list_jobs(owner), self.app.submit_job(owner,build.id,{'level':99},'change')]:
            self.assertEqual(job.public_error_code, 'POE2_RESULT_BASELINE_MISMATCH')
            self.assertIsNone(job.result)
        with self.assertRaises(Poe2Error):
            self.app.compare(owner,[baseline.id,change.id])
        self.assertEqual(self.repo.get_job_internal(change.id).result['inputSha256'], '0'*64)

    def test_import_persists_completed_baseline_with_owner_and_provenance(self):
        owner=Principal(self.owner,'web_cookie')
        build=self.app.import_build(owner,'<PathOfBuilding2><Build/></PathOfBuilding2>')
        jobs=self.app.list_jobs(owner,build.id)
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0].status.value,'succeeded')
        self.assertEqual(jobs[0].changes,{})
        self.assertEqual(jobs[0].result['stats']['Life'],100)
        self.assertEqual(jobs[0].result['inputSha256'],build.input_sha256)
        self.assertEqual(jobs[0].result['engineVersion'],build.engine_version)
        self.assertIsNone(self.repo.get_job(self.other,jobs[0].id))
        # A baseline insert failure must not leave a build without its overview.
        another=replace(build,id=uuid4())
        duplicate=replace(jobs[0],build_id=another.id)
        with self.assertRaises(self.psycopg.errors.UniqueViolation):
            self.repo.create_build(another,baseline=duplicate)
        self.assertIsNone(self.repo.get_build(self.owner,another.id))

    def test_claim_is_single_owner_and_stale_completion_is_fenced(self):
        b=self.build(); owner=Principal(self.owner,'web_cookie')
        job=self.app.submit_job(owner,b.id,{},'lease')
        t=datetime.now(timezone.utc)
        claim=self.repo.claim_next('worker-a',t,1)
        self.assertEqual(claim.id,job.id)
        self.assertIsNone(self.repo.claim_next('worker-b',t,1))
        reclaimed=self.repo.claim_next('worker-b',t+timedelta(seconds=2),10)
        self.assertEqual(reclaimed.id,job.id)
        with self.assertRaises(LeaseLost):
            self.repo.complete(job.id,'worker-a',{'bad':True},attempt=claim.attempt_count)

    def test_third_expired_lease_is_reconciled_to_failed(self):
        b=self.build(); owner=Principal(self.owner,'web_cookie')
        job=self.app.submit_job(owner,b.id,{},'exhaust')
        t=datetime.now(timezone.utc)
        for attempt in range(3):
            claimed=self.repo.claim_next('worker-'+str(attempt),t+timedelta(seconds=attempt*2),1)
            self.assertEqual(claimed.attempt_count,attempt+1)
        self.assertIsNone(self.repo.claim_next('worker-final',t+timedelta(seconds=6),1))
        failed=self.app.read_job(owner,job.id)
        self.assertEqual(failed.status.value,'failed')
        self.assertEqual(failed.public_error_code,'POE2_ATTEMPTS_EXHAUSTED')

    def test_web_and_chat_share_a_busy_job_and_replay_the_same_key_after_completion(self):
        import hashlib
        import json
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        charges = []
        def submit(level, key, chat):
            return self.app.submit_job(owner, build.id, {'level':level}, key, reuse=chat,
                                       admit=lambda key, cursor: charges.append(key))
        for level, chat_first in ((87, False), (88, True), (89, False)):
            with self.subTest(chat_first=chat_first):
                original = submit(level, 'first-'+str(level), chat_first)
                if level == 89:
                    # Pending Web calculation created before the versioned fingerprint.
                    legacy = json.dumps({'buildId':str(build.id),'changes':{'level':level}},
                                        sort_keys=True, separators=(',',':'))
                    with self.admin_connect() as db:
                        db.execute('UPDATE poe2.jobs SET request_hash=%s WHERE id=%s',
                                   (hashlib.sha256(legacy.encode()).hexdigest(), original.id))
                    self.assertEqual(submit(level, 'first-89', False).id, original.id)
                self.assertTrue(Poe2Worker(self.repo, BusyEngine()).run_once())
                key = 'second-'+str(level)
                self.assertEqual(submit(level, key, not chat_first).id, original.id)
                self.assertEqual(len(charges), int(level >= 88))
                with self.admin_connect() as db:
                    db.execute('UPDATE poe2.jobs SET retry_at=now() WHERE id=%s', (original.id,))
                self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
                self.assertEqual(submit(level, key, not chat_first).id, original.id)
                with self.assertRaisesRegex(Poe2Error,'POE2_IDEMPOTENCY_CONFLICT'):
                    submit(level+1, key, not chat_first)
                self.assertEqual(len(charges), int(level >= 88))

    def test_integral_config_floats_reuse_web_and_chat_jobs_including_historical_hashes(self):
        import hashlib
        import json
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        charges = []
        def submit(value, key):
            return self.app.submit_job(owner, build.id, {'config': {'enemyLevel': value}}, key, reuse=True,
                                       admit=lambda key, cursor: charges.append(key))
        cases = [(80.0, 80, None), (83, 83.0, None), (-0.0, 0, None),
                 (81.0, 81, 'web'), (82.0, 82, 'chat'), (-0.0, 0, 'chat')]
        for index, (first, again, historical) in enumerate(cases):
            with self.subTest(first=first, historical=historical):
                key = str(index)
                # The historical zero case must exercise an independently queued job.
                if index == len(cases)-1:
                    build = self.app.import_build(owner, XML)
                job = submit(first, key)
                self.assertIs(type(job.changes['config']['enemyLevel']), int)
                if historical:
                    raw = {'config': {'enemyLevel': first}}
                    identity = {'buildId': str(build.id), 'changes': raw}
                    if historical == 'chat':
                        identity['engineVersion'] = build.engine_version
                    old = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                    with self.admin_connect() as db:
                        db.execute("UPDATE poe2.jobs SET changes_json=%s::jsonb,request_hash=%s WHERE id=%s",
                                   (json.dumps(raw), old, job.id))
                self.assertTrue(Poe2Worker(self.repo, BusyEngine()).run_once())
                self.assertEqual(submit(again, key).id, job.id)
                self.assertEqual(submit(again, key + '-again').id, job.id)
                self.assertEqual(submit(first, key + '-again').id, job.id)
                with self.assertRaisesRegex(Poe2Error, 'POE2_IDEMPOTENCY_CONFLICT'):
                    submit(first + .5, key)
                with self.admin_connect() as db:
                    db.execute('UPDATE poe2.jobs SET retry_at=now() WHERE id=%s', (job.id,))
                self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
        self.assertEqual(len(charges), len(cases))
        self.assertEqual(charges[2], charges[-1])

    def test_busy_retries_the_same_job_with_delay_without_recharging_research(self):
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        charges = []
        def submit(key):
            return self.app.submit_job(owner, build.id, {'level': 85}, key, reuse=True,
                                       admit=lambda key, cursor: charges.append(key))
        job = submit('first')
        self.assertTrue(Poe2Worker(self.repo, BusyEngine()).run_once())
        pending = self.app.read_job(owner, job.id)
        self.assertEqual(pending.status.value, 'queued')
        self.assertEqual((pending.attempt_count, pending.lease_owner, pending.lease_expires_at), (1, '', None))
        self.assertIsNone(self.repo.claim_next('early'))
        self.assertEqual(submit('same-research').id, job.id)
        self.assertEqual(len(charges), 1)
        with self.admin_connect() as c:
            c.execute('UPDATE poe2.jobs SET retry_at=now() WHERE id=%s', (job.id,))
        self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
        result = self.app.read_job(owner, job.id)
        self.assertEqual((result.status.value, result.attempt_count, result.result['stats']['Life']),
                         ('succeeded', 2, 185))
        self.assertEqual(len(self.app.list_jobs(owner, build.id)), 2)

    def test_engine_busy_exhausts_after_three_attempts_and_makes_progress_for_other_jobs(self):
        owner = Principal(self.owner, 'web_cookie')
        build = self.app.import_build(owner, XML)
        job = self.app.submit_job(owner, build.id, {'level': 85}, 'busy')
        worker = Poe2Worker(self.repo, BusyEngine())
        for delay in (2, 5):
            self.assertTrue(worker.run_once())
            self.assertEqual(self.app.read_job(owner, job.id).status.value, 'queued')
            other = self.app.submit_job(owner, build.id, {'level': 70+delay}, 'other-'+str(delay))
            self.assertNotEqual(other.id, job.id)
            self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
            self.assertEqual(self.app.read_job(owner, other.id).status.value, 'succeeded')
            with self.admin_connect() as c:
                gap = c.execute('SELECT extract(epoch FROM retry_at-updated_at) FROM poe2.jobs WHERE id=%s',
                                (job.id,)).fetchone()[0]
                self.assertAlmostEqual(float(gap), delay, delta=0.05)
                c.execute('UPDATE poe2.jobs SET retry_at=now() WHERE id=%s', (job.id,))
        self.assertTrue(worker.run_once())
        self.assertFalse(worker.run_once())
        failed = self.app.read_job(owner, job.id)
        self.assertEqual((failed.status.value, failed.public_error_code, failed.attempt_count),
                         ('failed', 'POE2_ENGINE_BUSY', 3))

    def test_validation_errors_are_not_retried(self):
        class InvalidEngine(FakeEngine):
            def calculate(self, source, changes=None):
                raise ValueError('POE2_TREE_VERSION_MISMATCH')
        owner = Principal(self.owner, 'web_cookie')
        job = self.app.submit_job(owner, self.build().id, {'level': 85}, 'invalid')
        worker = Poe2Worker(self.repo, InvalidEngine())
        self.assertTrue(worker.run_once())
        self.assertFalse(worker.run_once())
        failed = self.app.read_job(owner, job.id)
        self.assertEqual((failed.status.value, failed.public_error_code, failed.attempt_count),
                         ('failed', 'POE2_TREE_VERSION_MISMATCH', 1))

    def test_same_name_cannot_retry_or_complete_an_older_attempt(self):
        owner = Principal(self.owner, 'web_cookie')
        job = self.app.submit_job(owner, self.build().id, {}, 'lease-fence')
        start = datetime.now(timezone.utc)
        first = self.repo.claim_next('same', start, 1)
        second = self.repo.claim_next('same', start + timedelta(seconds=2), 30)
        self.assertEqual(second.attempt_count, 2)
        with self.assertRaises(LeaseLost):
            self.repo.fail(job.id, 'same', 'POE2_ENGINE_BUSY', attempt=first.attempt_count)
        with self.assertRaises(LeaseLost):
            self.repo.complete(job.id, 'same', {}, attempt=first.attempt_count)
        self.assertEqual(self.app.read_job(owner, job.id).status.value, 'running')

    def test_import_retry_replays_baseline_without_another_calculation_and_respects_owner_and_delete(self):
        owner = Principal(self.owner, 'web_cookie')
        other = Principal(self.other, 'web_cookie')
        first = self.app.import_build(owner, XML, idempotency_key='same')
        offline = Poe2Application(self.repo, BusyEngine())
        replay = offline.import_build(owner, XML, idempotency_key='same')
        self.assertEqual(replay.id, first.id)
        self.assertEqual(len(self.app.list_jobs(owner, first.id)), 1)
        duplicate = self.app.import_build(owner, XML, idempotency_key='another-copy')
        self.assertNotEqual(duplicate.id, first.id)
        self.assertNotEqual(self.app.import_build(other, XML, idempotency_key='same').id, first.id)
        with self.assertRaisesRegex(Poe2Error, 'POE2_IDEMPOTENCY_CONFLICT'):
            offline.import_build(owner, XML, title='different', idempotency_key='same')
        self.app.delete_build(owner, first.id)
        with self.assertRaisesRegex(Poe2Error, 'POE2_BUILD_NOT_FOUND'):
            offline.import_build(owner, XML, idempotency_key='same')
        self.assertEqual([b.id for b in self.app.list_builds(owner)], [duplicate.id])

    def test_concurrent_import_rejects_duplicate_until_first_commits_and_retry_after_error_recovers(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        owner = Principal(self.owner, 'web_cookie')
        started, finish = Event(), Event()
        class SlowEngine(FakeEngine):
            def calculate(self, source, changes=None):
                started.set()
                if not finish.wait(5):
                    raise TimeoutError()
                return super().calculate(source, changes)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(Poe2Application(self.repo, SlowEngine()).import_build, owner, XML,
                                idempotency_key='pending')
            try:
                self.assertTrue(started.wait(3))
                with self.assertRaisesRegex(Poe2Error, 'POE2_IMPORT_PENDING'):
                    self.app.import_build(owner, XML, idempotency_key='pending')
            finally:
                finish.set()
            self.assertEqual(first.result().id, self.app.import_build(owner, XML, idempotency_key='pending').id)
        with self.assertRaisesRegex(Poe2Error, 'POE2_ENGINE_BUSY'):
            Poe2Application(self.repo, BusyEngine()).import_build(owner, XML, idempotency_key='resume')
        self.app.import_build(owner, XML, idempotency_key='resume')
        self.assertEqual(len(self.app.list_builds(owner)), 2)

    def test_tool_import_replay_is_bound_to_the_run_even_after_capability_renewal(self):
        from types import SimpleNamespace
        from server.app.poe2.tools import Poe2ToolGateway
        owner = Principal(self.owner, 'web_cookie')
        gateway = Poe2ToolGateway(self.app)
        context = SimpleNamespace(game='poe2', principal=owner, run_id=uuid4())
        token = gateway.issue_capability(context)
        first = gateway.execute(token, 'import', {'source': XML})
        gateway.revoke(token)
        token = gateway.issue_capability(context)
        self.assertEqual(gateway.execute(token, 'import', {'source': XML})['id'], first['id'])
        copy = gateway.execute(token, 'import', {'source': XML, 'idempotencyKey': 'explicit-copy'})
        self.assertNotEqual(copy['id'], first['id'])
        self.assertEqual(len(self.app.list_builds(owner)), 2)

    def test_async_import_returns_without_calculating_and_replays_one_owner_scoped_build(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from server.app.api.dependencies import poe2_application, require_mutating_principal, require_principal
        from server.app.api.errors import ApiProblem, api_problem_handler
        from server.app.api.routes.poe2 import router
        owner = Principal(self.owner, 'web_cookie')
        api = FastAPI()
        api.include_router(router)
        api.add_exception_handler(ApiProblem, api_problem_handler)
        api.dependency_overrides[poe2_application] = lambda: Poe2Application(self.repo, BusyEngine())
        api.dependency_overrides[require_mutating_principal] = lambda: owner
        api.dependency_overrides[require_principal] = lambda: owner
        path = '/api/v2/poe2/build-imports'
        body = {'source': XML, 'idempotencyKey': 'copy-a', 'title': 'A', 'league': 'Standard'}
        with TestClient(api) as client:
            self.assertEqual(client.post(path, json={'source': XML}).status_code, 422)
            response = client.post(path, json=body)
            self.assertEqual(response.status_code, 202)
            task = response.json()
            self.assertEqual(task, {'id': task['id'], 'status': 'queued', 'build': None, 'errorCode': None})
            history = '/api/v2/poe2/builds'
            self.assertEqual(client.get(history).json(), {'items': [], 'pendingImport': task})
            self.assertEqual(client.post(path, json=body).json(), task)
            self.assertEqual(client.post(path, json={**body, 'title': 'B'}).status_code, 409)
            status_path = path + '/' + task['id']
            api.dependency_overrides[require_principal] = lambda: Principal(self.other, 'web_cookie')
            self.assertEqual(client.get(status_path).status_code, 404)
            self.assertEqual(client.get(history).json(), {'items': []})
            api.dependency_overrides[require_principal] = lambda: owner
            self.assertFalse(self.app.list_builds(owner))
            self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
            saved = client.get(status_path).json()
            self.assertEqual(saved['status'], 'succeeded')
            self.assertNotIn('pendingImport', client.get(history).json())
            self.assertEqual((saved['build']['title'], saved['build']['league']), ('A', 'Standard'))
            self.assertNotIn('source', saved['build'])
            self.assertEqual(client.post(path, json=body).json(), saved)
            self.assertFalse(Poe2Worker(self.repo, FakeEngine()).run_once())
            build, = self.app.list_builds(owner)
            self.assertEqual(len(self.app.list_jobs(owner, build.id)), 1)
            self.app.delete_build(owner, build.id)
            self.assertEqual(client.get(status_path).status_code, 404)
            self.assertEqual(client.post(path, json=body).status_code, 404)
            with self.admin_connect() as db:
                self.assertIsNone(db.execute('SELECT payload FROM poe2.build_import_requests WHERE id=%s',
                                             (task['id'],)).fetchone()[0])

    def test_async_import_yields_to_calculations_and_is_fenced_on_reclaim(self):
        owner = Principal(self.owner, 'web_cookie')
        task = self.app.enqueue_build_import(owner, XML, idempotency_key='import')
        worker = Poe2Worker(self.repo, BusyEngine())
        self.assertTrue(worker.run_once())
        self.assertFalse(worker.run_once())
        self.assertEqual(self.app.read_build_import(owner, task.id).status.value, 'queued')
        job = self.app.submit_job(owner, self.app.import_build(owner, XML).id, {'level': 85}, 'other')
        with self.admin_connect() as db:
            db.execute('UPDATE poe2.build_import_requests SET retry_at=now() WHERE id=%s', (task.id,))
        first = self.repo.claim_build_import()
        self.assertEqual(self.app.read_build_import(owner, task.id).status.value, 'running')
        self.assertTrue(Poe2Worker(self.repo, FakeEngine()).run_once())
        self.assertEqual(self.app.read_job(owner, job.id).status.value, 'succeeded')
        with self.admin_connect() as db:
            db.execute('UPDATE poe2.build_import_requests SET lease_expires_at=now() WHERE id=%s', (task.id,))
        replacement = self.repo.claim_build_import()
        self.assertIsNotNone(replacement)
        with self.assertRaises(LeaseLost):
            self.repo.fail_build_import(first, 'POE2_ENGINE_BUSY')
        with self.assertRaises(LeaseLost):
            self.app.run_build_import(first)
        self.app.run_build_import(replacement)
        self.assertEqual(self.app.read_build_import(owner, task.id).status.value, 'succeeded')
        self.assertEqual(len(self.app.list_builds(owner)), 2)

    def test_import_exhaustion_is_terminal_and_clears_original_source(self):
        owner = Principal(self.owner, 'web_cookie')
        task = self.app.enqueue_build_import(owner, XML, idempotency_key='busy')
        worker = Poe2Worker(self.repo, BusyEngine())
        for i in range(3):
            self.assertTrue(worker.run_once())
            if i < 2:
                with self.admin_connect() as db:
                    db.execute('UPDATE poe2.build_import_requests SET retry_at=now() WHERE id=%s', (task.id,))
        self.assertFalse(worker.run_once())
        final = self.app.enqueue_build_import(owner, XML, idempotency_key='busy')
        self.assertEqual((final.id, final.status.value, final.error_code), (task.id, 'failed', 'POE2_ENGINE_BUSY'))
        self.assertFalse(self.app.list_builds(owner))
        with self.admin_connect() as db:
            self.assertEqual(db.execute('SELECT attempt_count, payload, claim_id FROM poe2.build_import_requests WHERE id=%s',
                                        (task.id,)).fetchone(), (3, None, None))


if __name__=='__main__':unittest.main()
