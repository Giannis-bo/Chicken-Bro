"""Verify source-bound cloud receipts in CI. Only the cloud host runs record."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

RECEIPTS = "artifacts/verification/cloud-suites"
MINIMUM = {"poe2": 130, "qqbot": 238}
COMMON = ("server/app/integrations/", "server/app/platform/", "server/app/chickenbro/",
          "server/app/worker/", "server/app/identity/", "server/migrations/product/",
          "server/codex_worker.py", "server/requirements.txt", "scripts/chickenbro-native-agent/",
          "scripts/cloud_receipts.py", ".github/workflows/project-harness.yml", "package.json", "package-lock.json")
QQ = ("server/app/channels/", "server/qq-official/", "tests/app_qq_")
POE_EXTRA_TESTS = ("tests/app_research_lifecycle_postgres_test.py", "tests/app_research_budget_test.py",
                   "tests/poe2_candidate_runtime_test.py", "tests/test_login_runtime_test.py")
POE = POE_EXTRA_TESTS + (
    "tests/app_chickenbro_codex_adapter_test.py", "server/app/poe2/", "server/app/api/", "server/app/main.py",
    "server/poe2", "server/chickenbro_native_mcp", "tests/app_poe2_", "tests/app_architecture_test.py",
    "tests/app_worker_lanes", "server/test_login_runtime.py", "server/deploy_test_login.py",
    "server/deploy_poe2_candidate.py", "server/chickenbro-poe2-candidate-", "server/chickenbro-web.nginx",
    "scripts/configure-test-login.py",
)
HEX = re.compile("[0-9a-f]{64}")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def rev(name):
    return git("rev-parse", "--verify", "--end-of-options", name + "^{commit}").decode().strip()


def owns(suite, path):
    if path.startswith(COMMON):
        return True
    if suite == "qqbot":
        return path.startswith(QQ) and path not in ("tests/app_qq_login_test.py", "tests/app_qq_postgres_test.py")
    return path.startswith(POE) or (path.startswith(("apps/", "packages/")) and "poe2" in path.lower())


def touched(paths):
    return {suite for suite in MINIMUM if any(owns(suite, p) or p == f"{RECEIPTS}/{suite}.json" for p in paths)}


def source(suite, head):
    # Commit-independent projection. Excludes receipts to allow a receipt-only commit.
    rows = {}
    for row in git("ls-tree", "-rz", head).split(b"\0"):
        if not row:
            continue
        meta, path = row.split(b"\t", 1)
        name = path.decode("utf-8")
        if owns(suite, name):
            rows[name] = meta.decode()
    check(rows, "empty input tree")
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    modules = sorted(p for p in rows if p.startswith(f"tests/app_{'qq' if suite == 'qqbot' else 'poe2'}_")
                     and p.endswith("_test.py"))
    if suite == "poe2":
        modules.extend(p for p in POE_EXTRA_TESTS if p in rows)
    check(modules, "missing test modules")
    return {"sourceSha256": digest, "files": len(rows), "modules": modules,
            "command": ["npm", "run", "test:qqbot"] if suite == "qqbot" else
                       ["python3", "-m", "unittest", "-v", *modules]}


def validate(suite, head, receipt):
    check(isinstance(receipt, dict) and receipt.get("version") == 1 and receipt.get("suite") == suite,
          "missing or wrong cloud receipt")
    commit = receipt.get("testedCommit", "")
    check(isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit), "invalid tested commit")
    check(subprocess.run(["git", "merge-base", "--is-ancestor", commit, head],
                         stderr=subprocess.DEVNULL).returncode == 0, "tested commit is not in this history")
    expected = source(suite, head)
    check(expected == source(suite, commit) and all(receipt.get(k) == v for k, v in expected.items()),
          "stale cloud receipt: tested source, modules or command do not match current source")
    check(receipt.get("environment") == "cloud-isolated-" + suite and receipt.get("status") == "passed",
          "wrong environment or failed run")
    check(type(receipt.get("passed")) is int and receipt["passed"] >= MINIMUM[suite]
          and receipt.get("skipped") == [] and receipt.get("failures") == 0 and receipt.get("errors") == 0,
          "missing tests, skips or failures in cloud receipt")
    check(HEX.fullmatch(str(receipt.get("logSha256"))) and
          datetime.fromisoformat(receipt.get("completedAt", "")).tzinfo, "incomplete receipt")


def ensure_clean():
    check(not git("status", "--porcelain=v1", "--untracked-files=all", "--", "server", "scripts", "tests",
                  "apps", "packages", "package.json", "package-lock.json", ".github"),
          "run from a clean checkout")


def check_database(suite):
    import psycopg
    key = "QQ_OFFICIAL_TEST_DSN" if suite == "qqbot" else "POE2_TEST_DATABASE_URL"
    dsn = os.environ.get(key)
    check(dsn, "missing dedicated cloud test database")
    with psycopg.connect(dsn) as db:
        name, local = db.execute("SELECT current_database(),inet_server_addr() IS NULL").fetchone()
        check(local and (name in ("chickenbro_qq_official_tests", "chickenbro_qq_official_integration_tests_20261016")
                         if suite == "qqbot" else re.fullmatch(r"chickenbro_poe2_candidate_[a-z0-9_]+", name)),
              "refuse non-isolated database")
        check(not db.execute("SELECT to_regnamespace('qq_channel') IS NOT NULL").fetchone()[0]
              or suite == "qqbot", "wrong schema")
    if suite == "qqbot":
        check(not os.environ.get("POE2_TEST_DATABASE_URL") and not os.environ.get("WOW_PG_TEST_DSN_V2"),
              "QQBot must run separately")
    else:
        check(not os.environ.get("QQ_OFFICIAL_TEST_DSN") and os.environ.get("POE2_IMPORT_LIVE_XML")
              and os.environ.get("POE2_CHARACTER_LIVE"), "missing live engine fixtures or mixed test environment")


def record(suite, log_path):
    check_database(suite)
    ensure_clean()
    head = rev("HEAD")
    data = source(suite, head)
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if suite == "poe2":
        env["WOW_RESEARCH_TEST_DSN"] = env["POE2_TEST_DATABASE_URL"]
    with Path(log_path).open("xb") as out:
        # Keep stdout diagnostics in order with unittest's stderr summary.
        result = subprocess.run(data["command"], stdout=out, stderr=subprocess.STDOUT,
                                env=env)
    log = Path(log_path).read_bytes()
    report = log.decode("utf-8", "replace")
    summary = re.search(r"\nRan (\d+) tests? in [\d.]+s\s+OK\s*\Z", report)
    check(result.returncode == 0 and summary, "suite failed or skipped cases, inspect restricted log")
    observed = set(re.findall(r"\(tests\.(\w+_test)\.", report))
    check(observed == {Path(m).stem for m in data["modules"]}, "not all tracked test modules ran")
    check(rev("HEAD") == head, "source moved during run")
    ensure_clean()
    receipt = {**data, "version": 1, "suite": suite, "testedCommit": head, "status": "passed",
               "environment": "cloud-isolated-" + suite, "completedAt": datetime.now(timezone.utc).isoformat(),
               "passed": int(summary[1]), "skipped": [], "errors": 0, "failures": 0,
               "logSha256": hashlib.sha256(log).hexdigest()}
    validate(suite, head, receipt)
    print(json.dumps(receipt, indent=2, sort_keys=True))


def verify(base, head):
    paths = git("diff", "--name-only", "--no-renames", "-z", base, head).decode().split("\0")
    for suite in sorted(touched(paths)):
        try:
            receipt = json.loads(git("show", f"{head}:{RECEIPTS}/{suite}.json"))
            validate(suite, head, receipt)
        except (ValueError, TypeError, subprocess.CalledProcessError) as exc:
            reason = "receipt missing" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
            raise ValueError(f"{suite}: {reason}. Re-run the suite in its isolated cloud database.") from None
        print(f"{suite} receipt verified, {receipt['passed']} passed, 0 skipped, {receipt['sourceSha256']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    reader = sub.add_parser("verify")
    reader.add_argument("--base", required=True)
    reader.add_argument("--head", default="HEAD")
    writer = sub.add_parser("record")
    writer.add_argument("suite", choices=MINIMUM)
    writer.add_argument("--log", required=True)
    args = parser.parse_args()
    try:
        if args.command == "verify":
            verify(rev(args.base), rev(args.head))
        else:
            os.umask(0o077)
            record(args.suite, args.log)
    except (ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
