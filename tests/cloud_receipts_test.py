"""No database, credentials, local engine or network required by the CI verifier."""
from pathlib import Path
import tempfile
import unittest
import subprocess

from scripts import cloud_receipts as receipts


class CloudReceiptsTest(unittest.TestCase):
    def test_affected_suites_include_shared_inputs_deletions_and_receipt_changes(self):
        self.assertEqual(receipts.touched(["docs/roadmap.md"]), set())
        self.assertEqual(receipts.touched(["server/app/poe2/imports/domain.py"]), {"poe2"})
        self.assertEqual(receipts.touched(["server/app/channels/qq_official/policy.py"]), {"qqbot"})
        self.assertEqual(receipts.touched(["apps/mini-taro/src/web/WebPoe2.tsx"]), {"poe2"})
        self.assertEqual(receipts.touched(["server/app/integrations/wcl_graphql.py"]), {"poe2", "qqbot"})
        self.assertEqual(receipts.touched([receipts.RECEIPTS + "/qqbot.json"]), {"qqbot"})

    def test_research_and_candidate_runtime_use_isolated_poe2_suite(self):
        from unittest.mock import patch
        inputs = ['tests/app_poe2_jobs_postgres_test.py', 'tests/app_research_lifecycle_postgres_test.py',
                  'tests/app_research_budget_test.py', 'tests/poe2_candidate_runtime_test.py',
                  'tests/test_login_runtime_test.py']
        tree = b''.join(b'100644 blob abc\t' + name.encode() + b'\0' for name in inputs)
        with patch.object(receipts, 'git', return_value=tree):
            source = receipts.source('poe2', 'HEAD')
        for name in inputs:
            self.assertEqual(receipts.touched([name]), {'poe2'})
            self.assertIn(name, source['modules'])
            self.assertIn(name, source['command'])

    def test_old_commit_receipt_is_rejected_even_with_latest_status_and_passing_count(self):
        from contextlib import chdir
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=ci@example.invalid",
                                                "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args])
            git("init", "-q")
            test = Path("tests/app_poe2_example_test.py")
            test.parent.mkdir()
            test.write_text("before")
            git("add", ".")
            git("commit", "-qm", "first")
            original = receipts.rev("HEAD")
            receipt = dict(receipts.source("poe2", original), testedCommit=original, version=1, suite="poe2",
                           passed=200, skipped=[], failures=0, errors=0, status="passed", environment="cloud-isolated-poe2",
                           completedAt="2026-12-21T00:00:00+00:00", logSha256="f"*64)
            receipts.validate("poe2", original, receipt)
            with self.assertRaisesRegex(ValueError, "skips"):
                receipts.validate("poe2", original, {**receipt, "skipped": ["missing test DB"]})
            import json
            path = Path(receipts.RECEIPTS, "poe2.json")
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(receipt))
            git("add", ".")
            git("commit", "-qm", "receipt only")
            receipts.verify(original, receipts.rev("HEAD"))
            test.write_text("after")
            git("commit", "-qam", "new code")
            with self.assertRaisesRegex(ValueError, "stale cloud receipt"):
                receipts.verify(original, receipts.rev("HEAD"))
            with self.assertRaisesRegex(ValueError, "not in this history"):
                receipts.validate("poe2", original, {**receipt, "testedCommit": receipts.rev("HEAD")})
            git("rm", "-q", str(path))
            git("commit", "-qm", "missing receipt")
            with self.assertRaisesRegex(ValueError, "receipt missing"):
                receipts.verify(original, receipts.rev("HEAD"))
