import ast
from importlib.util import resolve_name
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "server" / "app"
DOMAIN_FORBIDDEN = ("fastapi", "pydantic", "psycopg", "server.news_backend", "server.simulator_payload")
LEGACY_FORBIDDEN = ("server.news_backend", "server.simulator_payload", "server.websim_payload")
APPLICATION_FORBIDDEN = ("server.app.integrations",)


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            package = ".".join(path.relative_to(ROOT).parent.parts)
            module = resolve_name("." * node.level + (node.module or ""), package)
            modules.add(module)
            modules.update(f"{module}.{alias.name}" for alias in node.names)
    return modules


def private_dependencies(source, package):
    """A package may use internal helpers, but must expose public ports to other owners."""
    tree = ast.parse(source)
    local = ".".join(package.split(".")[:3])
    def foreign(name):
        return name.startswith("server.app.") and name != local and not name.startswith(local + ".")
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names.update({x.asname or x.name: base + "." + x.name for x in node.names})
        if isinstance(node, ast.Import):
            names.update({x.asname or x.name.split(".")[0]: x.name if x.asname else x.name.split(".")[0]
                          for x in node.names})
    for name in names.values():
        if foreign(name) and any(part.startswith("_") for part in name.split(".")):
            yield name
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            chain = ast.unparse(node)
            root = chain.split(".")[0]
            if foreign(names.get(root, root) + chain[len(root):]) or node.attr in ("_connect", "_connection_factory") and root != "self":
                yield chain
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in ("_connect", "_connection_factory")):
            yield ast.unparse(node)


class AppArchitectureTest(unittest.TestCase):
    def test_private_imports_and_repository_shortcuts_are_not_public_ports(self):
        for path in APP.rglob("*.py"):
            package = ".".join(path.relative_to(ROOT).parent.parts)
            self.assertEqual(list(private_dependencies(path.read_text(), package)), [], path)

    def test_guard_covers_nested_packages_and_aliases(self):
        package = "server.app.channels.qq_official"
        for code in ("from ...chickenbro.wcl_source import _graphql as fetch",
                     "from server.app.chickenbro import wcl_source as w; w._graphql()",
                     "request.app.state.poe2_application.repository._connect",
                     "getattr(repo, '_connect', None)"):
            self.assertTrue(list(private_dependencies(code, package)), code)
        self.assertFalse(list(private_dependencies("from .policy import _local", package)))

    def test_bot_sources_use_public_integrations(self):
        for path in (APP / "channels" / "qq_official").rglob("*.py"):
            forbidden = ("server.app.simulation", "server.app.chickenbro.wcl_source")
            self.assertFalse(any(name.startswith(forbidden) for name in imported_modules(path)), path)

    def test_domain_is_framework_and_adapter_free(self):
        for path in APP.rglob("domain.py"):
            imports = imported_modules(path)
            for forbidden in DOMAIN_FORBIDDEN:
                self.assertFalse(any(name == forbidden or name.startswith(f"{forbidden}.") for name in imports), path)

    def test_new_app_never_imports_legacy_owners(self):
        for path in APP.rglob("*.py"):
            imports = imported_modules(path)
            for forbidden in LEGACY_FORBIDDEN:
                self.assertFalse(any(name == forbidden or name.startswith(f"{forbidden}.") for name in imports), path)

    def test_application_layer_depends_on_ports_instead_of_provider_adapters(self):
        """Catches making unit-level application behavior require HTTP/provider packages."""
        for path in APP.rglob("application.py"):
            imports = imported_modules(path)
            for forbidden in APPLICATION_FORBIDDEN:
                self.assertFalse(
                    any(name == forbidden or name.startswith(f"{forbidden}.") for name in imports),
                    path,
                )
