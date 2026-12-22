"""Labels as an ODS spreadsheet for OpenOffice/LibreOffice Calc — one label is one printed page of the roll's size.
A PDF printed from a browser on a roll printer (Brother QL with endless tape) gets a fixed paper of the driver, turned and
scaled; Calc sends the driver its own page size, so the label comes out 1:1 (Dielňa 21.12.2026: only the ODS printed
right). The layout is the one of the PDF (labels_pdf): the QR as a picture, the text in the cell."""
import io
import zipfile
from xml.sax.saxutils import escape

import segno

from .i18n import Msg
from .labels_pdf import MAX_LABELS, PT, _Enc, _fit, _lines

PAD = 1.5          # mm, as in the PDF
SLACK = 0.2        # mm the row and the column are smaller than the page: a rounding never pushes a label onto two pages
NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
      'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
      'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
      'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
      'xmlns:xlink="http://www.w3.org/1999/xlink" '
      'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" office:version="1.2"')
FONT = ('<office:font-face-decls><style:font-face style:name="Arial" svg:font-family="Arial" '
        'style:font-family-generic="swiss" style:font-pitch="variable"/></office:font-face-decls>')


def _png(data):
    buf = io.BytesIO()
    segno.make_qr(data, error="m").save(buf, kind="png", scale=12, border=2)
    return buf.getvalue()


def _mm(v):
    return f"{v:.2f}mm"


def _layout(enc, lab, w, h):
    """(QR side, x, y in mm or None, cell style, [(text, size pt, bold)]) of one label — the same rules as the PDF."""
    texts = [ln for ln in lab.lines if str(ln.text).strip()]
    wp, hp, pp = w * PT, h * PT, PAD * PT
    if lab.qr and len(texts) == 1:                                   # labels_pdf._stacked: QR on top, the code under it
        ln = texts[0]
        beside = min(hp - 2 * pp, wp * 0.5)
        text, size = _fit(enc, ln.text, max(ln.size, hp * 0.14), ln.bold, wp - 2 * pp)
        side = min(hp - 2 * pp - size * 1.2, wp - 2 * pp)
        if size >= ln.size and side >= 0.9 * beside:
            return side / PT, (w - side / PT) / 2, PAD, "stack", [(text, size, ln.bold)]
    tx = PAD
    side = None
    if lab.qr:
        side = min(hp - 2 * pp, wp * 0.5) / PT
        tx = PAD + side + PAD
    avail = (w - PAD - tx) * PT
    fitted = [(t, s, ln.bold) for ln in texts for t, s in _lines(enc, ln, avail)] if avail > 0 else []
    return side, PAD, (h - side) / 2 if side else 0, f"pad{tx:.2f}", fitted


def render(labels, *, page, margin=(1.0, 1.0), border=False):
    """An ODS (bytes) with the labels, one label per page of size page = (width, height) mm with margin = (left/right,
    top/bottom) mm. border = a thin frame of the label (a test print)."""
    labels = list(labels)
    if len(labels) > MAX_LABELS:
        raise ValueError(Msg("At most {n} labels at once", n=MAX_LABELS))
    pw, ph = page
    w, h = pw - 2 * margin[0] - SLACK, ph - 2 * margin[1] - SLACK
    if w < 10 or h < 8:
        raise ValueError(Msg("A label is smaller than 10 × 8 mm"))
    enc, rows, pics, cells, spans = _Enc(), [], {}, set(), set()
    for n, lab in enumerate(labels):
        side, x, y, cell, lines = _layout(enc, lab, w, h)
        cells.add(cell)
        frame = ""
        if side:
            name = f"Pictures/qr{n + 1}.png"
            pics[name] = _png(lab.qr)
            frame = (f'<draw:frame draw:z-index="{n}" draw:name="QR {n + 1}" svg:width="{_mm(side)}" '
                     f'svg:height="{_mm(side)}" svg:x="{_mm(x)}" svg:y="{_mm(y)}" '
                     f'table:end-cell-address="Labels.A{n + 1}" table:end-x="{_mm(x + side)}" '
                     f'table:end-y="{_mm(y + side)}"><draw:image xlink:href="{name}" xlink:type="simple" '
                     f'xlink:show="embed" xlink:actuate="onLoad"><text:p/></draw:image></draw:frame>')
        paras = []
        for text, size, bold in lines:
            key = f"T{round(size * 10)}{'b' if bold else ''}"
            spans.add((key, size, bold))
            paras.append(f'<text:p><text:span text:style-name="{key}">{escape(text)}</text:span></text:p>')
        kind = "string" if paras else None
        rows.append(f'<table:table-row table:style-name="{"ro1" if n == 0 else "ro2"}">'
                    f'<table:table-cell table:style-name="{cell}"'
                    + (f' office:value-type="{kind}"' if kind else "") + f'>{frame}{"".join(paras)}</table:table-cell>'
                    '</table:table-row>')
    line = 'fo:border="0.06pt solid #000000" ' if border else 'fo:border="none" '
    styles = [
        f'<style:style style:name="co1" style:family="table-column"><style:table-column-properties '
        f'style:column-width="{_mm(w)}"/></style:style>',
        f'<style:style style:name="ro1" style:family="table-row"><style:table-row-properties style:row-height="{_mm(h)}" '
        'style:use-optimal-row-height="false" fo:break-before="auto"/></style:style>',
        f'<style:style style:name="ro2" style:family="table-row"><style:table-row-properties style:row-height="{_mm(h)}" '
        'style:use-optimal-row-height="false" fo:break-before="page"/></style:style>',
        '<style:style style:name="ta1" style:family="table" style:master-page-name="Default"><style:table-properties '
        'table:display="true" style:writing-mode="lr-tb"/></style:style>']
    for cell in sorted(cells):
        if cell == "stack":
            props = (f'style:vertical-align="bottom" fo:padding-bottom="{_mm(PAD * 0.5)}" ', 'center', '0mm')
        else:
            props = ('style:vertical-align="middle" ', 'start', cell[3:] + "mm")
        styles.append(
            f'<style:style style:name="{cell}" style:family="table-cell"><style:table-cell-properties {props[0]}{line}'
            f'fo:wrap-option="no-wrap" style:text-align-source="fix" style:repeat-content="false"/>'
            f'<style:paragraph-properties fo:text-align="{props[1]}" fo:margin-left="{props[2]}"/>'
            '<style:text-properties style:font-name="Arial" fo:font-size="9pt"/></style:style>')
    for key, size, bold in sorted(spans):
        styles.append(f'<style:style style:name="{key}" style:family="text"><style:text-properties style:font-name="Arial" '
                      f'fo:font-size="{size:.1f}pt" fo:font-weight="{"bold" if bold else "normal"}"/></style:style>')
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS}>{FONT}'
               f'<office:automatic-styles>{"".join(styles)}</office:automatic-styles><office:body><office:spreadsheet>'
               '<table:table table:name="Labels" table:style-name="ta1"><table:table-column table:style-name="co1"/>'
               f'{"".join(rows)}</table:table></office:spreadsheet></office:body></office:document-content>')
    page_xml = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS}>{FONT}<office:automatic-styles>'
                f'<style:page-layout style:name="pm1"><style:page-layout-properties fo:page-width="{_mm(pw)}" '
                f'fo:page-height="{_mm(ph)}" fo:margin-top="{_mm(margin[1])}" fo:margin-bottom="{_mm(margin[1])}" '
                f'fo:margin-left="{_mm(margin[0])}" fo:margin-right="{_mm(margin[0])}" style:scale-to="100%" '
                'style:print="charts drawings objects zero-values" style:writing-mode="lr-tb"/>'
                '</style:page-layout></office:automatic-styles><office:master-styles>'
                '<style:master-page style:name="Default" style:page-layout-name="pm1">'
                '<style:header style:display="false"/><style:footer style:display="false"/></style:master-page>'
                '</office:master-styles></office:document-styles>')
    manifest = ('<?xml version="1.0" encoding="UTF-8"?><manifest:manifest '
                'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
                '<manifest:file-entry manifest:full-path="/" manifest:version="1.2" '
                'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
                + "".join(f'<manifest:file-entry manifest:full-path="{p}" manifest:media-type="image/png"/>' for p in pics)
                + '</manifest:manifest>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.spreadsheet",
                   compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/manifest.xml", manifest)
        z.writestr("content.xml", content)
        z.writestr("styles.xml", page_xml)
        for p, data in pics.items():
            z.writestr(p, data, compress_type=zipfile.ZIP_STORED)
    return buf.getvalue()
