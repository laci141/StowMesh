"""Printing labels to PDF (Z76): piece tags, item labels and location QR labels; a PDF without a library must be
valid (xref), the QR is drawn from the segno matrix and the text carries Slovak characters too."""
import re
import zlib

import pytest
import segno
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, set_pin
from stowmesh.labels_pdf import Label, Line, render

S = "stowmesh"


def parse(pdf):
    """Verifies the PDF structure (xref offsets point to objects) and returns page contents (inflated) and encoding."""
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    start = int(re.search(rb"startxref\n(\d+)\n", pdf).group(1))
    assert pdf[start:start + 4] == b"xref"
    n = int(re.match(rb"xref\n0 (\d+)\n", pdf[start:]).group(1))
    offs = re.findall(rb"(\d{10}) 00000 n ", pdf[start:])
    assert len(offs) == n - 1
    for i, o in enumerate(offs, 1):
        assert pdf[int(o):].startswith(b"%d 0 obj" % i), i
    pages = int(re.search(rb"/Type /Pages /Kids \[[^\]]*\] /Count (\d+)", pdf).group(1))
    streams = [zlib.decompress(m) for m in re.findall(rb"stream\n(.*?)\nendstream", pdf, re.S)]
    assert len(streams) == pages
    enc = re.search(rb"/Differences \[128 ([^\]]*)\]", pdf)
    return streams, ([g.lstrip("/") for g in enc.group(1).decode().split()] if enc else [])


def texts(stream):
    return [m.decode("latin-1") for m in re.findall(rb"\((.*?)\) Tj", stream)]


def test_render_layout_qr_and_text():
    labels = [Label(f"TG00000000{i:02d}", [Line(f"KOD{i}", 11, True), Line("Ťažný čep – ľavý", 8)]) for i in range(25)]
    streams, glyphs = parse(render(labels, cols=3, rows=8))
    assert len(streams) == 2                                     # 24 per sheet, the 25th on the second
    assert texts(streams[1])[0] == "KOD24"
    assert {"Tcaron", "zcaron", "ccaron", "endash", "lcaron"} <= set(glyphs)
    first = texts(streams[0])[1]
    assert first.startswith("\\") and "\\" in first             # non-ASCII characters as octal codes 128+
    # QR: number of rectangles = number of contiguous dark runs in the matrix rows (full QR, not Micro)
    rows = list(segno.make_qr("TG0000000000", error="m").matrix_iter(scale=1, border=2))
    runs = sum(len(re.findall(r"1+", "".join("1" if v else "0" for v in r))) for r in rows)
    one = streams[0].split(b"BT", 1)[0]
    assert one.count(b" re") == runs


def test_long_name_wraps_and_shortens():
    name = "Hydraulická hadica vysokotlaková s rýchlospojkou a ochranným návlekom pre mobilné zariadenia dlhá"
    streams, glyphs = parse(render([Label("X", [Line("SKU", 9), Line(name, 8, wrap=2)])], cols=3, rows=8))
    t = texts(streams[0])
    assert len(t) == 3 and t[1].startswith("Hydraulick")          # SKU + 2 name lines
    assert t[2].endswith("\\%03o" % (128 + glyphs.index("ellipsis")))    # the rest truncated with an ellipsis


def test_roll_label_one_per_page():
    """Roll printer (Brother QL, 62 mm): page = one label, the printer cuts after every page."""
    pdf = render([Label("C4", [Line("C4", 20, True)]), Label("SPOJ1", [Line("SPOJ1", 20, True)])],
                 cols=1, rows=1, page=(62, 40), margin=(2, 1.5))
    streams, _ = parse(pdf)
    assert len(streams) == 2 and texts(streams[1]) == ["SPOJ1"]
    assert re.findall(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf)[0] == (b"175.75", b"113.39")


def _text_pos(stream):
    m = re.search(rb"/F\d ([\d.]+) Tf ([\d.]+) ([\d.]+) Td", stream)
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def _qr_box(stream):
    r = [[float(v) for v in m] for m in re.findall(rb"([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+) re", stream)]
    return min(x for x, *_ in r), min(y for _, y, *_ in r), max(x + w for x, _, w, _ in r), max(y + h for _, y, _, h in r)


def test_roll_tag_code_under_qr():
    """An unused tag on a 62 × 40 roll (Peter 21.12.2026): the QR at the top in the middle, the code under it bigger and
    across the width; a tag with goods (more lines) keeps the text beside the QR, and so does an A4 sheet."""
    one = [Label("TG0000000018", [Line("TG0000000018", 11, True)])]
    s = parse(render(one, cols=1, rows=1, page=(62, 40), margin=(1, 1)))[0][0]
    size, tx, ty = _text_pos(s)
    x1, y1, x2, y2 = _qr_box(s)
    assert size >= 14 and ty < y1                                 # bigger, under the QR
    assert abs((x1 + x2) / 2 - 175.75 / 2) < 3                    # QR in the middle of the label
    assert x2 - x1 > 22 * 72 / 25.4                               # the QR stays big (dark modules > 22 mm)
    more = [Label("TG0000000019", [Line("TG0000000019", 11, True), Line("SKU-1", 9)])]
    s = parse(render(more, cols=1, rows=1, page=(62, 40), margin=(1, 1)))[0][0]
    assert _text_pos(s)[1] > _qr_box(s)[2]                        # beside: the text right of the QR
    s = parse(render(one, cols=3, rows=8))[0][0]
    assert _text_pos(s)[1] > _qr_box(s)[2]


def test_roll_labels_as_ods():
    """A roll printer prints a browser's PDF on a fixed paper of the driver (turned, scaled); OpenOffice Calc sends its own
    page size (Dielňa 21.12.2026). One label = one page of the roll's size: a row with a manual page break."""
    import io
    import xml.etree.ElementTree as ET
    import zipfile

    from stowmesh.labels_ods import render as render_ods
    labels = [Label("TG0000000018", [Line("TG0000000018", 11, True)]),
              Label("TG0000000019", [Line("TG0000000019", 11, True), Line("SKU-1", 9), Line("Ťažný čep & <ľavý>", 8, wrap=2)]),
              Label(None, [Line("BEZ QR", 20, True)])]
    z = zipfile.ZipFile(io.BytesIO(render_ods(labels, page=(62, 29), margin=(1, 1), border=True)))
    first = z.infolist()[0]
    assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
    assert z.read("mimetype") == b"application/vnd.oasis.opendocument.spreadsheet"
    ns = {"table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0", "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
          "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0", "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
          "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}
    content = ET.fromstring(z.read("content.xml"))
    rows = content.findall(".//table:table-row", ns)
    assert len(rows) == 3
    brk = {s.get(f"{{{ns['style']}}}name"): s.find("style:table-row-properties", ns).get(f"{{{ns['fo']}}}break-before")
           for s in content.findall(".//style:style[@style:family='table-row']", ns)}
    assert [brk[r.get(f"{{{ns['table']}}}style-name")] for r in rows] == ["auto", "page", "page"]
    assert len(content.findall(".//draw:image", ns)) == 2 == len([n for n in z.namelist() if n.startswith("Pictures/")])
    assert z.read("Pictures/qr1.png")[:8] == b"\x89PNG\r\n\x1a\n"
    said = ["".join(p.itertext()) for p in rows[1].findall(".//text:p", ns) if "".join(p.itertext())]
    assert said[:2] == ["TG0000000019", "SKU-1"] and said[2].startswith("Ťažný čep & <ľavý")
    page = ET.fromstring(z.read("styles.xml")).find(".//style:page-layout-properties", ns)
    assert (page.get(f"{{{ns['fo']}}}page-width"), page.get(f"{{{ns['fo']}}}page-height")) == ("62.00mm", "29.00mm")
    manifest = z.read("META-INF/manifest.xml").decode()
    assert "Pictures/qr2.png" in manifest and "Pictures/qr3.png" not in manifest


def test_layout_limits():
    for kw in ({"cols": 0}, {"rows": 41}, {"cols": 20, "margin": (100, 5)}):
        with pytest.raises(ValueError):
            render([Label("A", [])], **kw)


@pytest.fixture(scope="module")
def lab(world):
    w = world
    set_pin(w.db, "jano", "123456")
    client = TestClient(create_app(w.db))
    device = issue_token(w.db, "RF-01")
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {device}"})
    assert r.status_code == 200, r.text
    w.client, w.token = client, r.json()["token"]
    (w.used, w.blank) = w.tags(2)
    w.received_stock("X100", 4, to=w.a3, tag_code=w.used)
    return w


def post(w, **body):
    return w.client.post("/v1/labels", json=body, headers={"Authorization": f"Bearer {w.token}"})


def test_tag_labels(lab):
    w = lab
    r = post(w, kind="tags", codes=[w.blank.lower(), w.used], border=True)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    (s,), _ = parse(r.content)
    t = texts(s)
    assert t[0] == w.blank and t[1] == w.used                   # unused tag with just the code, order as given
    assert t[2:4] == ["X-100", "Filter X"] and re.fullmatch(r"\d+\. \d+\. \d{4}", t[4])
    r = post(w, kind="tags", codes=[w.used, "TG0000000000", "NIECO"])
    assert r.status_code == 422 and r.json()["error"] == "bad_tag"
    assert post(w, kind="tags", codes=[]).status_code == 422


def test_item_and_location_labels(lab):
    w = lab
    r = post(w, kind="items", item_ids=[w.y, w.x])
    assert r.status_code == 200, r.text
    (s,), _ = parse(r.content)
    assert [x for x in texts(s) if x in ("X-100", "Y-200")] == ["Y-200", "X-100"]
    assert post(w, kind="items", item_ids=[w.x, 99999]).status_code == 404
    r = post(w, kind="locations", warehouse_id=w.wh, prefix="a-0", cols=2, rows=5)
    assert r.status_code == 200, r.text
    (s,), _ = parse(r.content)
    assert [x for x in texts(s) if x.startswith("A-")] == ["A-01", "A-02", "A-03"]
    r = post(w, kind="locations", warehouse_id=w.wh, codes=["A-03", "prijem"])
    (s,), _ = parse(r.content)
    assert [x for x in texts(s) if x in ("A-03", "PRIJEM")] == ["A-03", "PRIJEM"]
    assert post(w, kind="locations", warehouse_id=w.wh, codes=["A-03", "Z-99"]).status_code == 404
    assert post(w, kind="locations").json()["error"] == "warehouse_required"
    assert post(w, kind="locations", warehouse_id=w.wh, margin_mm=[100, 5], cols=20).status_code == 422
    r = post(w, kind="locations", warehouse_id=w.wh, prefix="a-0", page_mm=[62, 40], cols=1, rows=1,
             margin_mm=[2, 1.5])
    assert r.status_code == 200, r.text
    assert len(parse(r.content)[0]) == 3 and b"/MediaBox [0 0 175.75 113.39]" in r.content
    assert post(w, kind="locations", warehouse_id=w.wh, page_mm=[5, 40]).status_code == 422


def test_labels_need_login(lab):
    w = lab
    assert w.client.post("/v1/labels", json={"kind": "items", "item_ids": [w.x]}).status_code == 401
