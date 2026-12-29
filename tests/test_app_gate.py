"""Gate before the APK (tools/app_gate.py): pinned Flutter, skipped tests, seeds, --verify."""
import json
import re
from pathlib import Path

from tools import app_gate

ROOT = Path(__file__).resolve().parent.parent


def test_ci_runs_the_pinned_flutter():
    ci = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert re.findall(r'flutter-version:\s*(.+)', ci) == ["${{ steps.flutter.outputs.version }}"]
    assert "< app/.flutter-version)" in ci                               # review v19 #2 A16: not written by hand


def test_A16_ci_runs_the_gate_2017_on_every_branch_and_actions_pinned_to_a_commit():
    flows = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / ".github" / "workflows").glob("*.yml")}
    assert "python -m tools.app_gate --no-apk --seeds 200" in flows["tests.yml"]
    assert re.search(r"(?m)^  push:\n  pull_request:", flows["mssql2017.yml"])      # not only main
    for name, text in flows.items():
        for use in re.findall(r"uses:\s*(\S+)", text):
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", use), (name, use)
    gate = (ROOT / "tools" / "app_gate.py").read_text(encoding="utf-8")
    assert '"pub", "get", "--enforce-lockfile"' in gate


def test_skip_is_found_but_not_skip_false():
    assert app_gate.SKIP.search("testWidgets('x', (t) async {}, skip: true);")
    assert app_gate.SKIP.search("test('x', () {}, skip: 'broken on CI');")
    assert not app_gate.SKIP.search("test('x', () {}, skip: false);")
    assert not app_gate.SKIP.search("final skipped = 3;")


def test_only_findings_of_the_simulators_are_skipped():
    """A skipped test closes the gate. Only a simulator finding awaiting a fix in main may be skipped
    (app/test/found_by_sim_test.dart, group with reason 'finding Sxx'); nothing else."""
    for where in app_gate.skipped_tests():
        path, line = where.rsplit(":", 1)
        assert path == "app/test/found_by_sim_test.dart", where
        text = (ROOT / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]
        assert re.search(r"skip: 'finding S\d+ — fix in main'", text), where


def test_the_gate_runs_every_simulator_and_each_exists():
    files = [f for _, f in app_gate.SIMULATORS]
    assert files == ["test/operator_monkey_test.dart", "test/count_monkey_test.dart", "test/receive_monkey_test.dart",
                     "test/receive_free_monkey_test.dart", "test/tag_store_monkey_test.dart",
                     "test/putaway_monkey_test.dart", "test/returns_monkey_test.dart",
                     "test/review_v24_away_monkey_test.dart"]
    # a new simulator not in the gate would ship with only the full suite's default runs on the phone
    assert sorted(files) == sorted(f"test/{p.name}" for p in (ROOT / "app" / "test").glob("*_monkey_test.dart"))
    for f in files:
        assert (ROOT / "app" / f).exists(), f


def test_the_gate_replays_every_field_test_session():
    """Each field trial has a sample session (app/test/field_sessions) and a README row; the gate runs it on Zebra."""
    folder = ROOT / "app" / app_gate.FIELD_SESSIONS
    sessions = sorted(p.name for p in folder.glob("*_test.dart"))
    assert {"pilot65_picker_test.dart", "pilot67_picker_test.dart", "pilot70_picker_test.dart"} <= set(sessions)
    readme = (folder / "README.md").read_text(encoding="utf-8")
    for name in sessions:
        assert f"`{name}`" in readme, name


def test_the_gate_runs_the_flow_tests_on_zebra_too():
    """Systematic flows outside the simulators exist and are in the simulators' README."""
    readme = (ROOT / "app" / "test" / "README_sim.md").read_text(encoding="utf-8")
    for f in app_gate.FLOWS:
        assert (ROOT / "app" / f).exists(), f
        assert f"`{Path(f).name}`" in readme, f


def test_seed_base_is_stable_per_commit_and_differs_between_commits():
    assert app_gate.seed_base("b3a4330") == app_gate.seed_base("b3a4330")
    assert app_gate.seed_base("b3a4330") != app_gate.seed_base("24a2c9c")
    assert 0 <= app_gate.seed_base("fffffff") < 1_000_000


def test_verify_refuses_an_apk_the_gate_did_not_stamp_fully(tmp_path, monkeypatch):
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"apk")
    stamp = tmp_path / "app_gate.json"
    monkeypatch.setattr(app_gate, "STAMP", stamp)
    assert "missing" in app_gate.verify(apk)

    # review v17 B1: the certificate of the file is checked too — a fake APK has none, so give it an identity
    signer = "ab" * 32
    ident = {"signer_sha256": signer, "package": app_gate.apk_identity.PACKAGE, "version_code": 37,
             "version_name": "0.2.0"}
    monkeypatch.setattr(app_gate.apk_identity, "identity", lambda _apk: dict(ident))
    monkeypatch.setenv("STOWMESH_APK_SIGNER", signer)
    good = {"sha256": app_gate.sha256(apk), "monkey_seeds": 1000, "monkey_screens": ["phone", "zebra"],
            "monkey_simulators": [f for _, f in app_gate.SIMULATORS], "version": "0.2.0+37", "signer_sha256": signer,
            "commit": app_gate.git("rev-parse", "--short", "origin/main")}
    stamp.write_text(json.dumps(good), encoding="utf-8")
    assert app_gate.verify(apk) is None
    for change, why in [({"monkey_seeds": 1}, "runs"), ({"monkey_screens": ["phone"]}, "did not run"),
                        ({"sha256": "0" * 64}, "SHA-256"), ({"commit": "0000000"}, "origin/main"),
                        ({"monkey_simulators": ["test/operator_monkey_test.dart"]}, "count_monkey_test"),
                        ({"signer_sha256": "cd" * 32}, "gate stamp"), ({"version": "0.2.0+38"}, "pubspec")]:
        stamp.write_text(json.dumps({**good, **change}), encoding="utf-8")
        assert why in app_gate.verify(apk)
    stamp.write_text(json.dumps(good), encoding="utf-8")
    monkeypatch.setenv("STOWMESH_APK_SIGNER", "cd" * 32)
    assert "debug or foreign key" in app_gate.verify(apk)


def test_A15_the_server_says_its_commit(monkeypatch, tmp_path):
    """review v19 #2 A15: STOWMESH_COMMIT, otherwise stowmesh/COMMIT written by git archive, otherwise the checkout."""
    from stowmesh import server_commit as sc
    monkeypatch.setenv("STOWMESH_COMMIT", "AB12CD3")
    assert sc.server_commit() == "ab12cd3"
    monkeypatch.setenv("STOWMESH_COMMIT", "not a commit")
    assert sc.server_commit() is None
    monkeypatch.delenv("STOWMESH_COMMIT")
    assert (ROOT / "stowmesh" / "COMMIT").read_text(encoding="ascii").strip() == "$Format:%h$"
    assert "stowmesh/COMMIT export-subst" in (ROOT / ".gitattributes").read_text(encoding="utf-8")
    head = app_gate.git("rev-parse", "--short", "HEAD")
    assert sc.server_commit().split("-")[0] == head                       # this checkout (-dirty while developing)
    archive = tmp_path / "stowmesh"                                       # an installation from git archive
    archive.mkdir()
    (archive / "COMMIT").write_text("c8e9bd2\n", encoding="ascii")
    monkeypatch.setattr(sc, "_HERE", archive)
    assert sc.server_commit() == "c8e9bd2"
    (archive / "COMMIT").write_text("$Format:%h$\n", encoding="ascii")    # copied without git archive, no checkout
    assert sc.server_commit() is None


def test_A15_verify_with_the_server_wants_main_with_the_apps_commit(monkeypatch):
    main = app_gate.git("rev-parse", "--short", "origin/main")
    older = app_gate.git("rev-parse", "--short", "origin/main~1")
    for says, why in [(None, "does not say"), (main + "-dirty", "code changed"), ("0000000", "not on origin/main"),
                      (older, "update the server first")]:
        monkeypatch.setattr(app_gate, "server_commit", lambda _url, c=says: c)
        assert why in " ".join(app_gate.server_problems("https://wms.example.com", main)), says
    monkeypatch.setattr(app_gate, "server_commit", lambda _url: main)
    assert app_gate.server_problems("https://wms.example.com", older) == []

    def down(_url):
        raise RuntimeError("timed out")
    monkeypatch.setattr(app_gate, "server_commit", down)
    assert "did not answer" in app_gate.server_problems("https://wms.example.com", main)[0]
