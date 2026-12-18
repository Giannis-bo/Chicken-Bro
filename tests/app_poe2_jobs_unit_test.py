import unittest
from datetime import datetime,timezone
from types import SimpleNamespace
from uuid import uuid4
from server.app.identity.domain import Principal
from server.app.poe2.domain import Poe2Build
from server.app.poe2.tools import Poe2ToolGateway, Poe2ToolUnauthorized


class Poe2ToolTests(unittest.TestCase):
    def test_worker_returns_only_actionable_public_engine_errors_through_mcp(self):
        import os
        from unittest.mock import Mock, patch
        from server import chickenbro_native_mcp as mcp
        from server.app.chickenbro.worker_gateway import WorkerToolServer
        from server.app.poe2.application import Poe2Application
        from server.app.poe2.engine import PobEngine, RELEASE_VERSION, LEGACY_VERSION
        class Recorder:
            def execute(self, operation, body, invoke):
                return invoke()
        owner = Principal(uuid4(), 'web_cookie')
        repo, budget = Mock(), Mock()
        budget.poe2_status.return_value = {}
        build_id = uuid4()
        repo.get_build.return_value = SimpleNamespace(id=build_id,engine_version=LEGACY_VERSION,
            source_xml='<PathOfBuilding2><Build/><Tree><Spec treeVersion="0_5"/></Tree></PathOfBuilding2>')
        engine = PobEngine(env={'POE2_ENGINE_VERSION': RELEASE_VERSION, 'POE2_LEGACY_RUNTIME_ROOT': '/missing/private-install'})
        host = WorkerToolServer(0)
        registered = host.register(Poe2ToolGateway(Poe2Application(repo, engine), research_budget=budget), Recorder(), 'poe2')
        token = registered.issue_capability(SimpleNamespace(game='poe2', principal=owner))
        host.start()
        try:
            url = f'http://127.0.0.1:{host.server.server_port}/api/v2/internal/chickenbro/poe2-tool'
            # Ephemeral loopback port instead of occupying a service port in a test.
            with patch.dict(os.environ, {mcp.POE2_GATEWAY_URL_ENV:url, mcp.POE2_GATEWAY_TOKEN_ENV:token}), \
                 patch.object(mcp,'_source_gateway_target_is_local',return_value=True):
                for operation, args, code in [
                        ('import', {'source':'<PathOfBuilding2><Build/></PathOfBuilding2>'}, 'POE2_TREE_VERSION_UNSUPPORTED'),
                        ('calculate', {'buildId':str(build_id),'changes':{},'idempotencyKey':'x'}, 'POE2_LEGACY_ENGINE_UNAVAILABLE')]:
                    with self.subTest(operation=operation):
                        result = mcp.query_poe2_gateway(operation, args)
                        self.assertEqual(result.get('errorCode'), code)
                        self.assertEqual(result.get('status'), 'blocked')
                        self.assertTrue(result.get('nextActions'))
                        self.assertNotIn('private-install', str(result))
                repo.get_build.side_effect=RuntimeError('INTERNAL_PRIVATE_FAILURE')
                self.assertNotIn('INTERNAL_PRIVATE_FAILURE',str(mcp.query_poe2_gateway('get', {'buildId':str(build_id)})))
            budget.reserve_poe2.assert_not_called()
            repo.create_job.assert_not_called()
            repo.create_build.assert_not_called()
        finally:
            registered.revoke(token)
            host.close()

    def test_worker_process_identity_is_unique(self):
        from server.app.poe2.worker import Poe2Worker
        first=Poe2Worker(object(),object()); second=Poe2Worker(object(),object())
        self.assertNotEqual(first.worker_id,second.worker_id)

    def test_import_get_are_summaries_and_large_export_is_explicitly_blocked(self):
        owner=uuid4(); build=Poe2Build(uuid4(),owner,'x','<PathOfBuilding2><Build/></PathOfBuilding2>',
            '0.3','Standard','a'*64,'engine','code',{},datetime.now(timezone.utc))
        class Application:
            def import_build(self,*args,**kwargs):return build
            def read_build(self,*args,**kwargs):return build
            def export(self,*args,**kwargs):return {'buildId':str(build.id),'exportCode':'x'*180000,
                'inputSha256':'a'*64,'engineVersion':'engine'}
        gateway=Poe2ToolGateway(Application()); principal=Principal(owner,'web_cookie')
        token=gateway.issue_capability(SimpleNamespace(game='poe2',principal=principal))
        imported=gateway.execute(token,'import',{'source':'xml'})
        fetched=gateway.execute(token,'get',{'buildId':str(build.id)})
        exported=gateway.execute(token,'export',{'buildId':str(build.id)})
        self.assertNotIn('source',imported); self.assertNotIn('source',fetched)
        self.assertEqual(exported['buildId'],str(build.id))
        self.assertEqual(exported['errorCode'],'POE2_EXPORT_TOO_LARGE')
        self.assertNotIn('exportCode',exported)

    def test_worker_gateway_has_bounded_large_poe2_import_and_explicit_export(self):
        from server.app.chickenbro.worker_gateway import tool_request_limit,tool_response_limit
        self.assertGreaterEqual(tool_request_limit('poe2'),4_000_000)
        self.assertEqual(tool_request_limit('simc'),32768)
        self.assertEqual(tool_response_limit('poe2.export'),180000)
        self.assertEqual(tool_response_limit('poe2.get'),180000)

    def test_capability_requires_poe2_and_revoke(self):
        gateway=Poe2ToolGateway(object())
        principal=Principal(uuid4(),'web_cookie')
        with self.assertRaises(ValueError):gateway.issue_capability(SimpleNamespace(game='wow',principal=principal))
        token=gateway.issue_capability(SimpleNamespace(game='poe2',principal=principal))
        gateway.revoke_capability(token)
        with self.assertRaises(Poe2ToolUnauthorized):gateway.answer_evidence(token)

    def test_operation_allowlist(self):
        gateway=Poe2ToolGateway(object()); principal=Principal(uuid4(),'web_cookie')
        token=gateway.issue_capability(SimpleNamespace(game='poe2',principal=principal))
        with self.assertRaises(ValueError):gateway.execute(token,'arbitrary',{})

if __name__=='__main__':unittest.main()
