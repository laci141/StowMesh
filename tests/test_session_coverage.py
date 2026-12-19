"""tools/session_coverage.py: every action of a field-test record has a step in its model session."""
import io

from tools.session_coverage import check, key_matches, main

RECORD = """\
12:00 Home           > HomeScreen
12:00 Home           tap menu.pick 'VYCHYSTÁVANIE'
12:01 PickList       api work/pick 200
12:01 PickList       tap scan.big 'NASKENOVAŤ'
12:01 PickList       scan CODE [18]
12:02 Pick           tap pick.confirm 'POTVRDIŤ'
12:02 Pick           tap ask.yes 'ÁNO'
12:03 Login          tap login.key ''
12:20 Pick           tap pick.close_parcel 'UZAVRIEŤ'
12:30 Pick           tap  'Príjem | nič nečaká'
12:40 Pick           scan CODE [13]
12:50 Pick           scan CODE [13]
12:56 Pick           scan CODE [13]
"""

MODEL = """\
/// Field test (record 1219_1200): the list, a pick, the parcel closed.
void main() {
  Future<void> pinLogin(FieldSession s) async {
    await s.tap('login.key.$d');
  }

  testWidgets('x', (tester) async {
    await s.step('12:00', 'Picking', () async {
      await s.tap('menu.pick');
      await s.scan('000000000000000123');
    });
    await s.step('12:02', 'Confirm, yes', () async {
      await s.tap('pick.confirm');
      await s.answer('yes');
      await pinLogin(s);
    });
    await s.step('12:19', 'the parcel', () async {
      await s.tap('pick.new_parcel');
    });
    await s.step('12:40-12:50', 'the same item scanned again and again', () async {
      await s.scan('8580000000001');
    });
    // not in the model: 12:30 a menu tile tapped by mistake
    for (final (at, key) in [('12:20', 'pick.close_parcel')]) {
      await s.step(at, key, () async => s.tap(key));
    }
  });
}
"""


def _dirs(tmp_path, record=RECORD, model=MODEL, rid="1219_1200_x"):
    rec, mod = tmp_path / "rec", tmp_path / "mod"
    rec.mkdir()
    mod.mkdir()
    (rec / f"{rid}.short").write_text(record, encoding="utf-8")
    (mod / "field_test.dart").write_text(model, encoding="utf-8")
    return rec, mod


def test_keys_match_with_wildcards():
    assert key_matches("pick.order.4711", "pick.order.$id")
    assert key_matches("login.key", "login.key.$d")             # the PIN digit is not in the record
    assert not key_matches("pick.confirm", "pick.close_parcel")
    assert not key_matches("pick.short_reason.INY", "pick.short")


def test_reports_only_what_the_model_left_out(tmp_path):
    report = check(*_dirs(tmp_path, model=MODEL.replace("('12:20', 'pick.close_parcel')", "('12:21', 'x.y')")))
    found = [(a.line[:5], why) for a, why in report["1219_1200"]]
    assert found == [("12:20", "no step near it taps pick.close_parcel"),  # the steps near tap other keys
                     ("12:56", "no step near this minute")]                # past the span 12:40-12:50 + 3


def test_steps_in_a_loop_count(tmp_path):
    found = [(a.line[:5], why) for a, why in check(*_dirs(tmp_path))["1219_1200"]]
    assert found == [("12:56", "no step near this minute")]


def test_a_record_no_model_names_is_a_gap(tmp_path):
    rec, mod = _dirs(tmp_path, rid="1219_0800_x")
    assert check(rec, mod) == {"1219_0800": [(None, "no model session names this record")]}
    out = io.StringIO()
    assert main([str(rec), str(mod)], out) == 1
    assert "1 records, 1 actions without a step" in out.getvalue()


def test_helpers_of_the_session_class_count(tmp_path):
    """s.keysPin() in field_session.dart taps the PIN keys; an `=>` method before it does not break the reading."""
    rec, mod = _dirs(tmp_path, model=MODEL.replace("await pinLogin(s);", "await s.keysPin('1234');"))
    assert ("12:03", "no step near it taps login.key") in [(a.line[:5], w) for a, w in check(rec, mod)["1219_1200"]]
    (mod / "field_session.dart").write_text("""\
class FieldSession {
  String get prompt => promptOf(tester);
  Future<void> keysPin(String pin) async {
    await tap('login.key.$d');
  }
}
""", encoding="utf-8")
    assert [(a.line[:5], w) for a, w in check(rec, mod)["1219_1200"]] == [("12:56", "no step near this minute")]


def test_all_covered_passes(tmp_path):
    model = MODEL.replace("12:40-12:50", "12:40-12:56")
    out = io.StringIO()
    assert main([str(p) for p in _dirs(tmp_path, model=model)], out) == 0
    assert "0 actions without a step" in out.getvalue()
