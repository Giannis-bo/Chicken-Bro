import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from server.app.poe2.application import Poe2Application, Poe2Error
from server.app.poe2.domain import Poe2JobStatus
from server.app.poe2.engine import LEGACY_VERSION, RELEASE_VERSION


class TreeViewTests(unittest.TestCase):
    def setUp(self):
        self.owner = SimpleNamespace(user_id=uuid4())
        self.build = SimpleNamespace(id=uuid4(), source_xml='<PathOfBuilding2><Build/></PathOfBuilding2>',
                                     engine_version=LEGACY_VERSION, input_sha256='a'*64)
        self.repo = Mock()
        self.repo.get_build.return_value = self.build
        self.engine = Mock()
        self.engine.tree.return_value = {'engineVersion': LEGACY_VERSION, 'treeVersion': '0_5',
                                         'inputSha256': 'a'*64, 'nodes': []}
        self.app = Poe2Application(self.repo, self.engine)

    def test_owner_checked_before_engine_and_no_source_returned(self):
        result = self.app.read_tree(self.owner, self.build.id)
        self.repo.get_build.assert_called_once_with(self.owner.user_id, self.build.id)
        self.engine.tree.assert_called_once_with(self.build.source_xml)
        self.assertEqual(result['buildId'], str(self.build.id))
        self.assertNotIn('source', result)

    def test_concurrent_identical_reads_share_only_in_flight_work_after_owner_check(self):
        from concurrent.futures import Future, ThreadPoolExecutor
        from threading import Event
        from unittest.mock import patch
        entered, joined, release = Event(), Event(), Event()

        class Pending(Future):
            def result(self, timeout=None):
                joined.set()
                return super().result(timeout=timeout)

        def fetch(source):
            entered.set()
            self.assertTrue(release.wait(4))
            return self.engine.tree.return_value

        self.engine.tree.side_effect = fetch
        with patch('server.app.poe2.application.Future',Pending), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.app.read_tree, self.owner, self.build.id)
            self.assertTrue(entered.wait(2))
            second = pool.submit(self.app.read_tree, self.owner, self.build.id)
            self.assertTrue(joined.wait(2))
            release.set()
            self.assertEqual(first.result(timeout=2), second.result(timeout=2))
        self.assertEqual(self.repo.get_build.call_count, 2)
        self.assertEqual(self.engine.tree.call_count, 1)
        self.app.read_tree(self.owner, self.build.id)
        self.assertEqual(self.engine.tree.call_count, 2)

    def test_failed_leader_wakes_followers_and_a_timed_out_waiter_does_not_cancel_it(self):
        from concurrent.futures import Future, ThreadPoolExecutor
        from threading import Event
        from unittest.mock import patch
        started, joined, release = Event(), Event(), Event()

        class Pending(Future):
            def result(self, timeout=None):
                if not joined.is_set():
                    joined.set()
                    raise TimeoutError()
                release.set()
                return super().result(timeout=timeout)

        def fail(source):
            started.set()
            self.assertTrue(release.wait(4))
            raise RuntimeError('POE2_ENGINE_BUSY')

        self.engine.tree.side_effect = fail
        with patch('server.app.poe2.application.Future',Pending), ThreadPoolExecutor(max_workers=1) as pool:
            leader = pool.submit(self.app.read_tree, self.owner, self.build.id)
            self.assertTrue(started.wait(2))
            with self.assertRaisesRegex(Poe2Error,'POE2_ENGINE_TIMEOUT'):
                self.app.read_tree(self.owner,self.build.id)
            self.assertFalse(leader.done())
            with self.assertRaisesRegex(Poe2Error,'POE2_ENGINE_BUSY'):
                self.app.read_tree(self.owner,self.build.id)
            with self.assertRaisesRegex(Poe2Error,'POE2_ENGINE_BUSY'):
                leader.result(timeout=2)
        self.assertEqual(self.engine.tree.call_count,1)
        self.engine.tree.side_effect = None
        self.assertEqual(self.app.read_tree(self.owner,self.build.id)['treeVersion'],'0_5')

    def test_different_owners_or_jobs_never_share_active_tree_reads(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        sync = Barrier(3,timeout=3)

        def fetch(source):
            sync.wait()
            return self.engine.tree.return_value

        other = SimpleNamespace(user_id=uuid4())
        self.engine.tree.side_effect = fetch
        self.repo.get_job.return_value = SimpleNamespace(build_id=self.build.id, status=Poe2JobStatus.SUCCEEDED,
            result={'exportCode':self.build.source_xml,'engineVersion':LEGACY_VERSION,'inputSha256':'a'*64,'outputSha256':'a'*64})
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending = [pool.submit(self.app.read_tree, user, self.build.id, job)
                       for user,job in [(self.owner,None),(other,None),(self.owner,uuid4())]]
            self.assertTrue(all(f.result(timeout=5)['buildId']==str(self.build.id) for f in pending))
        self.assertEqual(self.engine.tree.call_count,3)

    def test_tree_failures_are_not_kept_for_the_next_request(self):
        self.engine.tree.side_effect = [RuntimeError('POE2_ENGINE_BUSY'), self.engine.tree.return_value]
        with self.assertRaisesRegex(Poe2Error,'POE2_ENGINE_BUSY'):
            self.app.read_tree(self.owner,self.build.id)
        self.assertEqual(self.app.read_tree(self.owner,self.build.id)['treeVersion'],'0_5')

    def test_other_owner_never_runs_engine(self):
        self.repo.get_build.return_value = None
        with self.assertRaises(Poe2Error): self.app.read_tree(self.owner, self.build.id)
        self.engine.tree.assert_not_called()

    def test_changed_engine_does_not_silently_render_new_tree(self):
        self.engine.tree.return_value['engineVersion'] = 'different'
        with self.assertRaisesRegex(Poe2Error, 'POE2_TREE_VERSION_MISMATCH'):
            self.app.read_tree(self.owner, self.build.id)

    def test_job_tree_uses_exact_export_and_verifies_build(self):
        job = SimpleNamespace(build_id=self.build.id, status=Poe2JobStatus.SUCCEEDED, result={
            'exportCode': 'exact-result', 'engineVersion': LEGACY_VERSION, 'inputSha256': 'a'*64, 'outputSha256': 'b'*64})
        self.engine.tree.return_value['inputSha256'] = 'b'*64
        self.repo.get_job.return_value = job
        job_id = uuid4()
        self.app.read_tree(self.owner, self.build.id, job_id)
        self.engine.tree.assert_called_once_with('exact-result')
        self.repo.get_job.assert_called_once_with(self.owner.user_id, job_id)
        self.engine.reset_mock()
        job.build_id = uuid4()
        with self.assertRaises(Poe2Error): self.app.read_tree(self.owner, self.build.id, job_id)
        self.engine.tree.assert_not_called()

    def test_job_tree_requires_the_build_input_engine_and_export_hash(self):
        result = {'exportCode': 'code', 'engineVersion': LEGACY_VERSION, 'inputSha256': 'a'*64, 'outputSha256': 'b'*64}
        for change in ({'inputSha256': 'x'*64}, {'engineVersion': RELEASE_VERSION}, {}):
            with self.subTest(change=change):
                self.repo.get_job.return_value = SimpleNamespace(build_id=self.build.id,
                    status=Poe2JobStatus.SUCCEEDED, result={**result, **change})
                with self.assertRaisesRegex(Poe2Error, 'POE2_TREE_VERSION_MISMATCH'):
                    self.app.read_tree(self.owner, self.build.id, uuid4())
                if change:
                    self.engine.tree.assert_not_called()
