import os
import logging
from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse

from server.app.api.errors import (
    ApiProblem,
    api_problem_handler,
    http_exception_handler,
    resolve_request_id,
    unhandled_exception_handler,
    validation_exception_handler,
)
from server.app.api.routes import router as health_router
from server.app.chickenbro.application import ChatApplication
from server.app.chickenbro.simulation_tools import SimulationToolGateway
from server.app.chickenbro.codex_adapter import NativeCodexChatAdapter
from server.app.chickenbro.repository import PostgresChatRepository
from server.app.chickenbro.source_gateway import (
    ChickenbroSourceGateway,
    DEFAULT_SOURCE_GATEWAY_URL,
    ServerConfiguredSourceQuery,
)
from server.app.identity.audit import AuthAuditSink, NullAuthAuditSink
from server.app.identity.repository import PostgresIdentityRepository
from server.app.integrations.qq_connect import QqConnectClient
from server.app.identity.qq_application import QqAuthApplication
from server.app.admin.application import AdminApplication
from server.app.admin.repository import PostgresAnalyticsRepository
from server.app.platform.config import AppSettings
from server.app.platform.health import ReadinessRegistry, default_readiness_registry
from server.app.platform.postgres import PostgresConnectionFactory
from server.app.simulation.application import SimulationApplication
from server.app.simulation.compiler import SimcProfileCompiler
from server.app.simulation.readiness import SimcReadinessValidator, SimcRuntimeCapabilities
from server.app.simulation.repository import PostgresSimulationRepository
from server.app.simulation.sources import CharacterSourceRouter
from server.app.integrations.source_http import HttpxSourceGateway
from server.app.poe2.imports.application import ImportApplication
from server.app.poe2.imports.repository import PostgresImportRepository
from server.app.poe2.application import Poe2Application
from server.app.poe2.engine import PobEngine
from server.app.poe2.repository import PostgresPoe2Repository
from server.app.poe2.tools import Poe2ToolGateway


_QQ_CALLBACK_PREFIXES = (
    '/api/v2/auth/qq/callback',
    '/test/api/v2/auth/qq/callback',
    '/api/v2-candidate/auth/qq/callback',
)


class QqCallbackAccessFilter(logging.Filter):
    """Uvicorn access logs must never retain OAuth code/state query parameters."""
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            args = list(record.args)
            if isinstance(args[2], str) and args[2].split('?', 1)[0].startswith(_QQ_CALLBACK_PREFIXES):
                args[2] = args[2].split('?', 1)[0]
                record.args = tuple(args)
        return True


def create_app(
    settings: AppSettings,
    readiness_registry: ReadinessRegistry | None = None,
    web_auth_application: QqAuthApplication | None = None,
    chat_application: ChatApplication | None = None,
    simulation_application: SimulationApplication | None = None,
    poe2_application: Poe2Application | None = None,
    auth_audit_sink: AuthAuditSink | None = None,
    readiness_environment: Mapping[str, str] | None = None,
    admin_application: AdminApplication | None = None,
    poe2_import_application: ImportApplication | None = None,
) -> FastAPI:
    access_logger = logging.getLogger('uvicorn.access')
    if not any(isinstance(item, QqCallbackAccessFilter) for item in access_logger.filters):
        access_logger.addFilter(QqCallbackAccessFilter())
    formal_auth_application_injected = web_auth_application is not None
    production = settings.environment == "production"
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None if production else "/api/v2/openapi.json",
    )
    app.state.settings = settings
    source_gateway = ChickenbroSourceGateway(query_service=ServerConfiguredSourceQuery())
    repository = None
    postgres_factory = None
    if web_auth_application is None or chat_application is None or simulation_application is None or poe2_application is None:
        postgres_factory = PostgresConnectionFactory(settings)
        repository = PostgresIdentityRepository(postgres_factory.connection)
    if web_auth_application is None:
        if repository is None:
            raise RuntimeError("identity repository was not constructed")
        web_auth_application = QqAuthApplication(
            repository=repository,
            qq_gateway=QqConnectClient(settings),
            settings=settings,
        )
    if simulation_application is None:
        if postgres_factory is None:
            postgres_factory = PostgresConnectionFactory(settings)
        runtime_capabilities = SimcRuntimeCapabilities.from_env()
        simulation_application = SimulationApplication(
            repository=PostgresSimulationRepository(postgres_factory.connection),
            source_router=CharacterSourceRouter(HttpxSourceGateway()),
            readiness_validator=SimcReadinessValidator(),
            compiler=SimcProfileCompiler(capabilities=runtime_capabilities),
            runtime_capabilities=runtime_capabilities,
        )
    simulation_gateway = SimulationToolGateway(simulation_application)
    app.state.chickenbro_simulation_gateway = simulation_gateway
    if poe2_application is None:
        if postgres_factory is None:
            postgres_factory = PostgresConnectionFactory(settings)
        poe2_application = Poe2Application(PostgresPoe2Repository(postgres_factory.connection), PobEngine())
    if poe2_import_application is None:
        if postgres_factory is None:
            postgres_factory = PostgresConnectionFactory(settings)
        poe2_import_application = ImportApplication(PostgresImportRepository(postgres_factory.connection))
    app.state.poe2_import_application = poe2_import_application
    poe2_gateway = Poe2ToolGateway(poe2_application, import_application=poe2_import_application)
    app.state.poe2_application = poe2_application
    app.state.chickenbro_poe2_gateway = poe2_gateway
    if chat_application is None:
        if postgres_factory is None:
            raise RuntimeError("Chat application was not constructed")
        from server.app.chickenbro.research_lifecycle import PostgresResearchBudget
        def research_budget_factory(context):
            if context is None:
                raise ValueError('trusted Chat research context required')
            return PostgresResearchBudget(postgres_factory.connection, context.principal.user_id, context.run_id)
        source_gateway = ChickenbroSourceGateway(query_service=ServerConfiguredSourceQuery(),
            research_budget_factory=research_budget_factory)
        simulation_gateway = SimulationToolGateway(simulation_application, research_budget_factory=research_budget_factory)
        poe2_gateway = Poe2ToolGateway(poe2_application, import_application=poe2_import_application,
                                     research_budget_factory=research_budget_factory)
        app.state.chickenbro_poe2_gateway = poe2_gateway
        app.state.chickenbro_simulation_gateway = simulation_gateway
        chat_application = ChatApplication(
            repository=PostgresChatRepository(postgres_factory.connection,
                durable=settings.chat_durable_enabled),
            codex=NativeCodexChatAdapter(
                source_gateway=source_gateway,
                simulation_gateway=simulation_gateway,
                simulation_gateway_url=f"http://127.0.0.1:{settings.port}/api/v2/internal/chickenbro/simc-tool",
                poe2_gateway=poe2_gateway,
                poe2_gateway_url=f"http://127.0.0.1:{settings.port}/api/v2/internal/chickenbro/poe2-tool",
                source_gateway_url=f"http://127.0.0.1:{settings.port}/api/v2/internal/chickenbro/source-query",
            ),
        )
    app.state.admin_application = admin_application or AdminApplication(
        repository=PostgresAnalyticsRepository((postgres_factory or PostgresConnectionFactory(settings)).connection), settings=settings)
    app.state.web_auth_application = web_auth_application
    app.state.auth_audit_sink = (
        repository
        if auth_audit_sink is None and repository is not None and not formal_auth_application_injected
        else auth_audit_sink or NullAuthAuditSink()
    )
    app.state.chat_application = chat_application
    app.state.simulation_application = simulation_application
    app.state.chickenbro_source_gateway = source_gateway
    app.state.chickenbro_source_gateway_url = DEFAULT_SOURCE_GATEWAY_URL.replace(
        ":8790", f":{settings.port}", 1
    )
    app.state.readiness_registry = (
        default_readiness_registry(settings, readiness_environment)
        if readiness_registry is None
        else readiness_registry
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request_id = resolve_request_id(request.headers.get("X-Request-Id"))
        request.state.request_id = request_id
        path = request.scope.get("path", "")
        if path.startswith(_QQ_CALLBACK_PREFIXES) and path != '/api/v2/auth/qq/callback':
            # Do not let Starlette's slash normalization carry OAuth secrets
            # into a Location header. Proxy prefixes must be removed upstream.
            destination = settings.web_origin.rstrip('/') + settings.qq_landing_path
            response = RedirectResponse(destination + '?loginError=QQ_LOGIN_INVALID', status_code=303)
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
        else:
            response = await call_next(request)
        if path.startswith('/api/v2/admin/'):
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Vary'] = 'Cookie'
        response.headers["X-Request-Id"] = request_id
        return response

    app.add_exception_handler(404, http_exception_handler)
    app.add_exception_handler(422, validation_exception_handler)
    app.add_exception_handler(ApiProblem, api_problem_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.include_router(health_router)
    if settings.test_login_enabled:
        from server.app.api.routes.test_auth import router as test_auth_router
        app.include_router(test_auth_router)
    return app


def build_app_from_env(env: Mapping[str, str] | None = None) -> FastAPI:
    source_env = os.environ if env is None else env
    return create_app(
        settings=AppSettings.from_env(source_env),
        readiness_environment=source_env,
    )


app: FastAPI | None = None
if os.environ.get("WOW_APP_ENV") and os.environ.get("WOW_DATABASE_URL"):
    app = build_app_from_env()
