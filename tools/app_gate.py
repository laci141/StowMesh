"""Gate before the warehouse worker APK: a new app version goes to the device only after the full check passes.

    python -m tools.app_gate                # check + APK + build/app_gate.json (commit, SHA-256 of the APK)
    python -m tools.app_gate --no-apk       # check only (during development)
    python -m tools.app_gate --verify X.apk # may this APK go to the device? (stamp, hash, main)
    python -m tools.app_gate --verify X.apk --server https://wms.example.com   # + the server runs main with the app's commit

Order: Flutter exactly at the version from app/.flutter-version → pub get --enforce-lockfile → no skipped test (a
systematic flow skips only the combinations declared in app/test/flow_skips.txt; any other action not offered fails
its test on both screens, tools/flow_skips.py writes the list) →
every action of the field-test records has a step in a model session (tools/session_coverage.py; where the private
records are, STOWMESH_FIELD_RECORDS) → flutter analyze → the full app test suite (incl. operator error scenarios, scanner layout and sample field trial
sessions) → the app against a real server on a fresh database (tests/test_app_live.py: receipt, Move, FULL — the
fake server of the app tests cannot hide a difference) → the sample sessions again on the Zebra screen → operator error
simulators (SIMULATORS below) with MONKEY_SEEDS runs (default 1000) on the
phone and again on Zebra, seeds shifted by commit → the app/ tree is still clean (tests must not change pubspec.lock) →
flutter build apk --release with STOWMESH_COMMIT. The APK is built only from a clean app/ tree so that the app version
matches the commit. Only an APK that passes --verify is uploaded to the device (server): its SHA-256 is in
build/app_gate.json with the full number of simulator runs and the commit is on origin/main.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from tools import apk_identity, session_coverage

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
APK = APP / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk"
STAMP = ROOT / "build" / "app_gate.json"
FLUTTER = "flutter.bat" if os.name == "nt" else "flutter"
FULL_SEEDS = 1000
SCREENS = ("phone", "zebra")
# operator error simulators (each runs on every screen) — name for the output and test file
SIMULATORS = (
    ("picking", "test/operator_monkey_test.dart"),
    ("count", "test/count_monkey_test.dart"),
    ("receiving", "test/receive_monkey_test.dart"),
    ("receiving without a document", "test/receive_free_monkey_test.dart"),
    ("storing tags", "test/tag_store_monkey_test.dart"),
    ("putaway", "test/putaway_monkey_test.dart"),
    ("returns", "test/returns_monkey_test.dart"),
    ("leaving the screen at once", "test/review_v24_away_monkey_test.dart"),
)
# sample field trial sessions (app/test/field_sessions/README.md): run on the phone in the full suite, here also on Zebra
FIELD_SESSIONS = "test/field_sessions"
# systematic screen flows without a simulator (every action in every state): phone in the full suite, here also Zebra
FLOWS = ("test/issue_flow_test.dart", "test/parcel_check_flow_test.dart", "test/shelf_check_flow_test.dart",
         "test/putaway_flow_test.dart", "test/tag_store_flow_test.dart", "test/returns_flow_test.dart",
         "test/loans_flow_test.dart", "test/new_goods_flow_test.dart",
         "test/receive_free_flow_test.dart", "test/cart_run_flow_test.dart",
         "test/merge_flow_test.dart")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def closed(why, code=1):
    print(f"\nGATE CLOSED: {why} — no APK for the warehouse.")
    sys.exit(code)


def step(name, cmd, env=None, cwd=APP):
    print(f"\n== {name}: {' '.join(cmd)}", flush=True)
    start = time.monotonic()
    r = subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})})
    took = round(time.monotonic() - start)
    if r.returncode != 0:
        closed(f"{name} zlyhal (exit {r.returncode}, {took} s)")
    print(f"== {name}: OK ({took} s)", flush=True)
    return {"step": name, "seconds": took}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def flutter_version():
    """Flutter version the gate runs with; a different one than pinned closes the gate (other analyzer, other deps)."""
    out = subprocess.run([FLUTTER, "--version", "--machine"], cwd=APP, capture_output=True, text=True).stdout
    return json.loads(out[out.index("{"):])["frameworkVersion"]


SKIP = re.compile(r"\bskip:(?!\s*(?:false|null)\b)")


def skipped_tests():
    """Test with skip: would pass as green without verifying anything."""
    return [f"{p.relative_to(ROOT).as_posix()}:{i}" for p in sorted((APP / "test").rglob("*.dart"))
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if SKIP.search(line)]


def seed_base(commit):
    """Each commit gets different simulator runs (the same for the same commit, so a failure can be reproduced)."""
    return int(commit[:7], 16) % 1_000_000


def is_ancestor(commit, of):
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of], cwd=ROOT,
                          capture_output=True).returncode == 0


def verify(apk, server=None):
    """May the APK go to the device: hash is in the gate stamp, simulator ran fully on both screens, commit on main;
    with server also that the server runs main with the app's commit."""
    if not STAMP.exists():
        return "build/app_gate.json is missing — the APK did not pass the gate"
    stamp = json.loads(STAMP.read_text(encoding="utf-8"))
    problems = []
    if sha256(apk) != stamp.get("sha256"):
        problems.append("the SHA-256 of the APK is not in the gate stamp")
    if stamp.get("monkey_seeds", 0) < FULL_SEEDS:
        problems.append(f"the simulator ran {stamp.get('monkey_seeds')} runs, {FULL_SEEDS} are needed")
    if tuple(stamp.get("monkey_screens", ())) != SCREENS:
        problems.append(f"the simulator did not run on {', '.join(SCREENS)}")
    if missing := [f for _, f in SIMULATORS if f not in stamp.get("monkey_simulators", ())]:
        problems.append(f"simulators did not run: {', '.join(missing)}")
    if not is_ancestor(stamp.get("commit", "-"), "origin/main"):
        problems.append(f"commit {stamp.get('commit')} is not on origin/main")
    # review v17 B1: the certificate of the very file, against the approved signer kept apart from the updates
    ident = apk_identity.identity(apk)
    problems += apk_identity.problems(ident, apk_identity.approved_signer(), stamp.get("version"))
    if ident.get("signer_sha256") != stamp.get("signer_sha256"):
        problems.append("the signer of the APK is not the one in the gate stamp")
    if server:
        problems += server_problems(server, stamp.get("commit", "-"))
    return "; ".join(problems) or None


def server_commit(server):
    """The commit the server says it runs (GET /v1/health, review v19 #2 A15)."""
    url = server.rstrip("/") + "/v1/health"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.load(r).get("commit")
    except (OSError, ValueError) as e:
        raise RuntimeError(f"{url}: {e}") from None


def server_problems(server, app_commit):
    """The APK may go to the devices of a server that runs a known commit of main which already has the app's commit
    (the app calls the endpoints of its own commit — an older server would not know them)."""
    try:
        commit = server_commit(server)
    except RuntimeError as e:
        return [f"the server did not answer: {e}"]
    if not commit:
        return [f"the server {server} does not say which commit it runs"]
    if commit.endswith("-dirty"):
        return [f"the server {server} runs {commit}: code changed after the commit"]
    if not is_ancestor(commit, "origin/main"):
        return [f"the server runs {commit}, which is not on origin/main"]
    if not is_ancestor(app_commit, commit):
        return [f"the server runs {commit}, older than the app {app_commit} — update the server first"]
    return []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-apk", action="store_true", help="check only, the APK is not built")
    ap.add_argument("--seeds", type=int, default=FULL_SEEDS, help="simulator runs per screen (default 1000)")
    ap.add_argument("--verify", metavar="APK", help="only verify whether the APK may go to the device")
    ap.add_argument("--server", metavar="URL", help="with --verify: the server the APK goes to (its /v1/health commit)")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if a.verify:
        why = verify(a.verify, a.server)
        print(f"APK {a.verify}: {'MUST NOT go to a device — ' + why if why else 'may go to a device'}")
        sys.exit(1 if why else 0)

    pinned = (APP / ".flutter-version").read_text(encoding="utf-8").strip()
    have = flutter_version()
    if have != pinned:
        closed(f"Flutter {have}, the gate is pinned to {pinned} (app/.flutter-version) — other Flutter, other result")
    dirty = git("status", "--porcelain", "--", "app")
    if dirty and not a.no_apk:
        print("The app/ tree is not committed — the APK would not match the commit:\n" + dirty)
        sys.exit(2)
    if skips := skipped_tests():
        closed("skipped tests: " + ", ".join(skips))
    if not (APP / "test" / "flow_skips.txt").is_file():
        closed("app/test/flow_skips.txt is missing — the flows cannot tell a declared skip from a lost action "
               "(python -m tools.flow_skips)")
    # the field-test records are private: checked where STOWMESH_FIELD_RECORDS points (the public tree names no
    # private path), skipped with a note elsewhere
    records = Path(os.environ.get("STOWMESH_FIELD_RECORDS") or ROOT / "build" / "no-field-records")
    if records.is_dir():
        print(f"\n== every action of the field-test records has a model step ({records})", flush=True)
        if session_coverage.main([str(records)]):
            closed("actions of field-test records without a step in app/test/field_sessions (tools/session_coverage.py)")
    else:
        print(f"\n== field-test records not here ({records}): their coverage is not checked")
    commit = git("rev-parse", "--short", "HEAD")
    base = seed_base(commit)
    done = [
        step("dependencies from pubspec.lock", [FLUTTER, "pub", "get", "--enforce-lockfile"]),
        step("analyze", [FLUTTER, "analyze"]),
        step("app tests", [FLUTTER, "test"]),
        step("the app against a real server (receipt, Move, FULL)",
             [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_app_live.py"],
             {"STOWMESH_APP_LIVE": "1"}, cwd=ROOT),
        step("sample sessions from field tests and flows, zebra", [FLUTTER, "test", FIELD_SESSIONS, *FLOWS],
             {"MONKEY_SCREEN": "zebra"}),
    ]
    for name, test in SIMULATORS:
        for screen in SCREENS:
            done.append(step(f"operator error simulator {name}, {screen} ({a.seeds} runs from {base + 1})",
                             [FLUTTER, "test", test],
                             {"MONKEY_SEEDS": str(a.seeds), "MONKEY_SEED_BASE": str(base), "MONKEY_SCREEN": screen,
                              "MONKEY_STATS": "1"}))
    if a.no_apk:
        print("\nGATE OPEN (without APK).")
        return
    if after := git("status", "--porcelain", "--", "app"):
        closed("testy zmenili strom app/ (pubspec.lock?) — APK by nezodpovedalo commitu:\n" + after)
    done.append(step("APK", [FLUTTER, "build", "apk", "--release", f"--dart-define=STOWMESH_COMMIT={commit}"]))
    version = apk_identity.pubspec_version(APP)
    ident = apk_identity.identity(APK)
    if why := apk_identity.problems(ident, apk_identity.approved_signer(), version):
        closed("APK identity: " + "; ".join(why))
    data = APK.read_bytes()
    stamp = {"commit": commit, "apk": str(APK.relative_to(ROOT)), "size": len(data), "version": version,
             "signer_sha256": ident["signer_sha256"], "package": ident["package"],
             "sha256": hashlib.sha256(data).hexdigest(), "flutter": have,
             "pubspec_lock_sha256": sha256(APP / "pubspec.lock"), "monkey_seeds": a.seeds,
             "monkey_seed_base": base, "monkey_screens": list(SCREENS),
             "monkey_simulators": [f for _, f in SIMULATORS], "steps": done,
             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    STAMP.parent.mkdir(exist_ok=True)
    STAMP.write_text(json.dumps(stamp, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGATE OPEN: APK {commit} {version}, {len(data)} B, SHA-256 {stamp['sha256']}, "
          f"signer {ident['signer_sha256']}\n→ {STAMP}")


if __name__ == "__main__":
    main()
