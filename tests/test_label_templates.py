"""Label templates from blocks (Z88): the JSON check names the place of a mistake, fields and filters fill the text,
groups and defs move blocks together, codes are encoded correctly (GS1 check digit, FNC1), and the same layout goes to
ZPL and to a PDF preview."""
import datetime as dt
import json
import os
from decimal import Decimal

import pytest

from stowmesh import barcodes, label_layout as L, label_zpl
from stowmesh.labels_pdf import render_layouts
from tests.test_labels import parse, texts

HERE = os.path.join(os.path.dirname(L.__file__), "label_templates")
SSCC = "09999999000000123" + barcodes.check_digit("09999999000000123")
DATA = {
    "now": dt.datetime(2026, 12, 19, 14, 5),
    "warehouse": {"code": "HL", "name": "Sklad Žilina"},
    "order": {"doc_no": "OP26/04127", "short_no": 38, "customer": "C-1", "weight_kg": Decimal("7.350"),
              "carrier": "DPD", "areas": "A B", "note": None},
    "ship_to": {"name": "Autoservis Kováč", "street": "Hlavná 12", "zip": "010 01", "city": "Žilina"},
    "parcel": {"sscc": SSCC, "gs1": f"(00){SSCC}", "no": 1, "count": 2},
    "item": {"sku": "B17918", "name": "Brzdové platničky", "barcode": "8020584050129"},
    "location": {"code": "3BB04A2", "zone": "Hala 3B"},
    "tag": {"code": "TG000123", "received": dt.date(2026, 12, 1)},
}


def builtin(kind):
    with open(os.path.join(HERE, f"{kind}.json"), encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("kind", L.KINDS)
def test_builtin_templates_lay_out_to_zpl_and_pdf(kind):
    lay = L.layout(builtin(kind), DATA)
    zpl = label_zpl.label(lay)
    assert zpl.startswith("^XA\n^CI28\n") and zpl.rstrip().endswith("^XZ")
    streams, _ = parse(render_layouts([lay]))
    assert len(streams) == 1


def test_parcel_codes_carry_the_sscc_as_gs1():
    lay = L.layout(builtin("parcel"), DATA)
    bars = [x for x in lay.items if isinstance(x, L.Bars)]
    mats = [x for x in lay.items if isinstance(x, L.Matrix)]
    assert [b.data for b in bars] == [f"(00){SSCC}"] and bars[0].gs1
    assert [m.symbology for m in mats] == ["gs1-datamatrix"]
    zpl = label_zpl.label(lay)
    assert f"^BCN,128,Y,N,N,D^FH\\^FD(00){SSCC}^FS" in zpl           # GS1-128 (UCC/EAN mode)
    assert f"^FH\\^FD#100{SSCC}^FS" in zpl                            # Data Matrix starts with FNC1
    assert "Note:" not in zpl                                          # "if": order.note — empty


def test_gs1_values_take_only_the_gs1_character_set():
    t = {"kind": "parcel", "size_mm": [100, 50],
         "blocks": [{"type": "code", "at": [5, 5], "symbology": "gs1-datamatrix", "data": "(400){order.doc_no}"}]}
    for bad in ("X^XZ^XA^JUF^XZ", "A~JR", "A\\5EXZ", "A B", "A#1"):
        with pytest.raises(L.TemplateError, match="GS1 character set"):
            L.layout(t, {**DATA, "order": {**DATA["order"], "doc_no": bad}})
        with pytest.raises(ValueError):
            barcodes.gs1_flat(f"(400){bad}")
    lay = L.layout(t, {**DATA, "order": {**DATA["order"], "doc_no": "OP26/04_127"}})
    zpl = label_zpl.label(lay)
    assert "^BXN" in zpl and "^FH\\^FD#1400OP26/04_127^FS" in zpl
    assert zpl.count("^XA") == 1 and zpl.count("^XZ") == 1


def test_check_names_the_place_of_the_mistake():
    t = builtin("parcel")
    t["blocks"][3]["blocks"][1]["height"] = 0
    with pytest.raises(L.TemplateError, match=r"blocks\[3\]\.blocks\[1\]: height"):
        L.check(t)
    with pytest.raises(L.TemplateError, match="unknown type"):
        L.check({"kind": "item", "size_mm": [50, 25], "blocks": [{"type": "circle"}]})
    with pytest.raises(L.TemplateError, match="unknown keys colour"):
        L.check({"kind": "item", "size_mm": [50, 25], "blocks": [{"type": "text", "text": "x", "colour": 1}]})
    with pytest.raises(L.TemplateError, match="unknown def"):
        L.check({"kind": "item", "size_mm": [50, 25], "blocks": [{"type": "use", "def": "x"}]})
    with pytest.raises(L.TemplateError, match="not valid JSON"):
        L.check("{")
    with pytest.raises(L.TemplateError, match="kind"):
        L.check({"kind": "pallet", "size_mm": [50, 25], "blocks": []})


def test_fields_filters_and_decimal_comma():
    d = {"a": {"w": Decimal("7.350"), "d": dt.datetime(2026, 1, 2, 3, 4), "s": "Žilina", "none": None, "n": 3}}
    assert L.fill("{a.w} kg", d) == "7.35 kg"
    assert L.fill("{a.w|num:1} kg", d, ",") == "7,4 kg"
    assert L.fill("{a.d|date} / {a.d}", d) == "2. 1. 2026 / 2. 1. 2026 3:04"
    assert L.fill("{a.s|upper}|{a.missing}|{a.none}|{{x}}", d) == "ŽILINA|||{x}"
    assert L.fill("{a.s|max:3}", d) == "Ži…"
    with pytest.raises(L.TemplateError, match="Unknown filter"):
        L.fill("{a.s|bold}", d)


def test_groups_defs_and_conditions_move_and_hide_blocks():
    t = {"kind": "item", "size_mm": [60, 40], "decimal": ",",
         "defs": {"pair": [{"type": "text", "at": [0, 0], "text": "{item.sku}", "height": 3},
                           {"type": "box", "at": [0, 5], "size": [10, 2]}]},
         "blocks": [{"type": "group", "at": [10, 20], "blocks": [{"type": "use", "at": [1, 1], "def": "pair"}]},
                    {"type": "text", "at": [0, 0], "text": "ON", "if": "item.flag"},
                    {"type": "text", "at": [0, 0], "text": "OFF", "unless": "item.flag"}]}
    lay = L.layout(t, {"item": {"sku": "A1"}})
    txt = [x for x in lay.items if isinstance(x, L.Text)]
    box = [x for x in lay.items if isinstance(x, L.Box)][0]
    assert [(x.text, x.x, x.y) for x in txt] == [("A1", 11, 21), ("OFF", 0, 0)]
    assert (box.x, box.y) == (11, 26)


def test_long_text_wraps_shrinks_and_ends_with_an_ellipsis():
    t = {"kind": "item", "size_mm": [50, 25],
         "blocks": [{"type": "text", "at": [0, 0], "text": "{item.name}", "height": 4, "width": 30, "lines": 2}]}
    lay = L.layout(t, {"item": {"name": "Veľmi dlhý názov artikla, ktorý sa nikdy nezmestí do dvoch riadkov štítku"}})
    rows = [x for x in lay.items if isinstance(x, L.Text)]
    assert len(rows) == 2 and rows[-1].text.endswith("…") and rows[0].size < 4
    assert rows[1].y == pytest.approx(rows[0].size * L.LEADING)


def test_invert_draws_a_black_box_and_white_text():
    t = {"kind": "item", "size_mm": [50, 25],
         "blocks": [{"type": "text", "at": [5, 5], "text": "B", "height": 10, "width": 20, "invert": True}]}
    lay = L.layout(t, {})
    assert isinstance(lay.items[0], L.Box) and lay.items[0].fill and lay.items[1].invert
    zpl = label_zpl.label(lay)
    assert "^FR^FH\\^FDB^FS" in zpl
    streams, _ = parse(render_layouts([lay]))
    assert b"1 g BT" in streams[0] and texts(streams[0]) == ["B"]


def test_gs1_check_digit_and_lengths():
    assert barcodes.check_digit("0950110153000") == "3"                # GTIN-13 9501101530003
    with pytest.raises(ValueError, match="check digit"):
        barcodes.gs1_parts("(00)099999990000001234" if SSCC[-1] != "4" else "(00)099999990000001235")
    with pytest.raises(ValueError, match="length"):
        barcodes.gs1_parts("(00)123")
    assert barcodes.gs1_flat("(01)09501101530003(10)AB(21)X") == ["0109501101530003", "10AB", None, "21X"]
    t = {"kind": "parcel", "size_mm": [50, 25],
         "blocks": [{"type": "code", "symbology": "gs1-128", "data": "(00){parcel.sscc}"}]}
    with pytest.raises(L.TemplateError, match="gs1-128"):
        L.layout(t, {"parcel": {"sscc": "123"}})


def test_code128_switches_to_numeric_set_for_digit_runs():
    v = barcodes.code128_values("12345678")
    assert v[:5] == [barcodes.START_C, 12, 34, 56, 78] and v[-1] == barcodes.STOP
    v = barcodes.code128_values("AB12345")
    assert v[0] == barcodes.START_B and barcodes.CODE_C in v
    assert barcodes.code128_values(f"(00){SSCC}", gs1=True)[:2] == [barcodes.START_C, barcodes.FNC1]


def test_module_is_a_whole_number_of_printer_dots():
    t = {"kind": "item", "size_mm": [50, 25],
         "blocks": [{"type": "code", "symbology": "code128", "data": "TG000123", "width": 40}]}
    for dpi in (203, 300):
        bars = L.layout(t, {}, dpi).items[0]
        dots = bars.module / (25.4 / dpi)
        assert dots == pytest.approx(round(dots)) and sum(bars.widths) * bars.module <= 40
