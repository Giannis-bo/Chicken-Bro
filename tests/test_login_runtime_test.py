"""The former public test sites must stay retired even on old operator commands."""

import ast
import re
import runpy
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RetiredLoginTest(unittest.TestCase):
    def test_obsolete_commands_can_only_exit(self):
        for name in ("scripts/configure-test-login.py", "server/deploy_test_login.py",
                     "server/deploy_poe2_candidate.py", "server/test_login_runtime.py"):
            with self.subTest(name=name):
                path = ROOT / name
                # Check the shape before executing. Never run old provisioning code in a test.
                body = ast.parse(path.read_text()).body
                self.assertEqual(len(body), 1)
                self.assertIsInstance(body[0], ast.If)
                self.assertIsInstance(body[0].body[0], ast.Raise)
                self.assertFalse(any(isinstance(node, (ast.Import, ast.ImportFrom))
                                     for node in ast.walk(body[0])))
                with self.assertRaisesRegex(SystemExit, "retired.*production-runbook"):
                    runpy.run_path(str(path), run_name="__main__")

    def test_templates_keep_public_routes_retired_and_use_current_launcher(self):
        routing = (ROOT / "server/chickenbro-web.nginx").read_text()
        for prefix in ("/test", "/web-candidate", "/api/v2-candidate"):
            for match in ("= " + prefix, "^~ " + prefix + "/"):
                self.assertRegex(routing, r"location " + re.escape(match) + r" \{[^}]*return 410;")
        self.assertNotIn("8791", routing)
        self.assertNotIn("proxy_pass", routing)
        for role in ("api", "worker"):
            service = (ROOT / f"server/chickenbro-poe2-candidate-{role}.service").read_text()
            self.assertIn(f" -m server.poe2_candidate_runtime {role}\n", service)
            self.assertIn("EnvironmentFile=/etc/chickenbro-test-login.env\n", service)
            self.assertNotIn("8791", service)
            self.assertNotIn("WECHAT", service)
