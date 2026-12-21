"""Package a clean, already tested checkout. Run on wow-lighthouse only."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

BASE = Path.cwd()
COMMON = {"server/__init__.py", "server/codex_worker.py", "server/app/__init__.py",
          "server/requirements.txt", "scripts/chickenbro-native-agent/chickenbro-native.config.toml.template"}
QQ_SHARED = {
    "chickenbro": "__init__ answer_grounding codex_adapter codex_stdio model_profile research_context simulation_grounding stream",
    "platform": "__init__ config postgres worker_heartbeat",
    "integrations": "__init__ source_http warcraftlogs wcl_graphql",
    "worker": "__init__ main handlers leases monitor",
    "identity": "__init__ test_accounts",
}
QQ_FILES = {"server/app/channels/__init__.py", "server/qq-official/requirements.txt",
            "server/qq-official/chickenbro-qq-official.service", "server/qq-official/chickenbro-qq-official-worker.service"}
QQ_FILES.update(f"server/app/{owner}/{name}.py" for owner, names in QQ_SHARED.items() for name in names.split())
WEB_FILES = {"server/migrations/__init__.py", "server/chickenbro_native_mcp.py", "server/chickenbro_public_web_research.py",
             "server/poe2_candidate_runtime.py", "server/poe2_source_browser.cjs", "server/poe2_source_supervisor.py",
             "server/test_login_runtime.py", "server/purge_chat_images.py"}


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(folder):
    result = {}
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink(), "symlink in release")
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = sha(path)
    return result


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


def runtime_paths(suite, tracked):
    if suite == "qqbot":
        files = COMMON | QQ_FILES | {p for p in tracked if p.startswith("server/app/channels/qq_official/")
                or re.fullmatch(r"server/qq-official/00[0-4]_[a-z_]+\.sql", p)}
        require(len([p for p in files if p.endswith(".sql")]) == 5 and
                "server/app/channels/qq_official/query_status.py" in files, "incomplete QQBot package")
    else:
        files = COMMON | WEB_FILES | {p for p in tracked if
                (p.startswith("server/app/") and not p.startswith("server/app/channels/"))
                or p.startswith("server/migrations/product/")
                or (p.startswith("packages/domain/src/poe2-terms") and p.endswith(".json"))}
        require("server/migrations/product/0022_poe2_worker_reliability.sql" in files, "missing migration")
    require(not files.difference(tracked), "untracked dependency: " + str(files.difference(tracked)))
    return sorted(files)


def smoke(folder, suite):
    # Exclude the checkout, inherited PYTHONPATH and user packages from both import graphs.
    code = ("import sys;sys.path.insert(0,sys.argv[1]);import server.app.worker.main;"
            "import server.app.chickenbro.codex_adapter;")
    if suite == "qqbot":
        code += ("import server.app.channels.qq_official.runtime;import server.app.channels.qq_official.queue_health;"
                 "from server.app.channels.qq_official.guidance import DefaultGuidance;DefaultGuidance.configured();"
                 "assert not any(x.startswith(('server.app.simulation','server.app.poe2')) for x in sys.modules)")
    else:
        code += ("import server.app.main;import server.app.chickenbro.worker;import server.app.poe2.imports.worker;"
                 "import server.chickenbro_native_mcp;assert not any(x.startswith('server.app.channels') for x in sys.modules)")
    runtime = "chickenbro-qq-official-runtime" if suite == "qqbot" else "chickenbro-runtime"
    subprocess.run([f"/opt/{runtime}/bin/python", "-I", "-B", "-c", code, str(folder.resolve())],
                   cwd="/", check=True)


def compatibility(target, web):
    # Keep the last verified Web implementation and old H5, but never hand a
    # migrated DB back to code unaware of asynchronous requests and replay keys.
    original = Path('/opt/chickenbro-releases/review-20261218-baa9feeb576e7cf2')
    manifest = BASE / 'artifacts/verification/2026-12-18-game-review/web-runtime-v6.sha256'
    require(sha(manifest) == 'a9db2934370143eb3021270c5d68a391fc71b5ecb5760c8632ea532ad1e2ff1d',
            'previous runtime manifest changed')
    old = {line[66:]: line[:64] for line in manifest.read_text().splitlines()}
    current = ('server/app/poe2/', 'server/migrations/product/', 'server/app/api/routes/poe2.py',
               'server/app/api/dependencies.py', 'server/app/main.py', 'server/app/platform/config.py',
               'server/app/integrations/source_http.py', 'server/chickenbro_native_mcp.py')
    folder = target / 'compat'
    wanted = {}
    for relative, sha256 in web.items():
        if relative in ('server/app/worker/monitor.py', 'server/app/integrations/wcl_graphql.py'):
            continue
        src = target / 'web' / relative
        if not relative.startswith(current) and relative in old:
            src = original / relative
            sha256 = old[relative]
        dst = folder / relative
        require(src.resolve() == src and sha(src) == sha256, 'unexpected rollback input: '+relative)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        wanted[relative] = sha256
    require(wanted['server/app/worker/main.py'] == old['server/app/worker/main.py']
            and wanted['server/app/poe2/repository.py'] == web['server/app/poe2/repository.py'],
            'rollback boundaries changed')
    smoke(folder, 'web')
    require(inventory(folder) == wanted, 'rollback copy mismatch')
    return wanted


def main(name, build):
    require(re.fullmatch(r"[a-z0-9-]+", name) and re.fullmatch(r"[a-z0-9-]+", build), "invalid label")
    require(not git("status", "--porcelain", "--untracked-files=all"), "dirty source")
    tracked = set(git("ls-files", "-z").split("\0"))
    commit = git("rev-parse", "HEAD")
    target = BASE.parent / name
    target.mkdir(mode=0o700)
    meta = {"sourceCommit": commit, "configVersion": {"web": "0022", "qqbot": "004", "allowlist": "two-bound-groups",
            "candidate": "/poe2-candidate/", "production": "/", "worker": "heartbeat-v2", "pob": ["7d6f530c", "3d6df1a6"]}}
    for suite in ("web", "qqbot"):
        folder = target / suite
        wanted = {}
        for relative in runtime_paths(suite, tracked):
            src, dst = BASE / relative, folder / relative
            require(src.resolve() == src and src.is_file(), "source changed")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            wanted[relative] = sha(src)
        smoke(folder, suite)
        require(inventory(folder) == wanted, "runtime differs from clean checkout")
        meta[suite] = wanted
    meta['compat'] = compatibility(target, meta['web'])
    for suite in ("candidate", "production"):
        source = BASE / "apps/mini-taro/dist" / f"{suite}-{build}"
        manifest = BASE.parent / "evidence" / f"web-{suite}-{build}.sha256"
        wanted = {row[68:]: row[:64] for row in manifest.read_text().splitlines()}
        require(wanted == inventory(source) and "index.html" in wanted and len(wanted) >= 18, "H5 build drift")
        shutil.copytree(source, target / suite)
        require(inventory(target / suite) == wanted, "H5 delivery drift")
        meta[suite] = wanted
    require(not git("status", "--porcelain", "--untracked-files=all") and git("rev-parse", "HEAD") == commit,
            "checkout moved during packaging")
    path = target / "delivery.json"
    path.write_text(json.dumps(meta, sort_keys=True, indent=2) + "\n")
    print(sha(path), {k: len(meta[k]) for k in ("web", "qqbot", "candidate", "production")})


if __name__ == "__main__":
    main(*sys.argv[1:])
