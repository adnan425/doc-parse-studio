"""Repair Docling tables using the PDF's own drawn ruling lines.

Two problems this fixes:

1. Vertically merged cells. A value printed once in a cell spanning several
   rows (e.g. one rate for "Saloon" and "Station") is assigned by Docling to a
   single row, leaving the others empty. If the page shows no horizontal line
   between those rows in that column, the cells are really one merged cell,
   so we widen the value's row span to cover them.

2. Horizontally merged cells. Docling repeats a cell's text in every column it
   spans, which triples long paragraphs in the Markdown. We keep the text in
   the first column only.

Lines are detected in a render of the page, so this works for scans too. A
merge is only inferred when no rule is visible between the rows.
"""

from __future__ import annotations

import pypdfium2 as pdfium
from docling_core.types.doc import DoclingDocument, TableItem

LINE_TOL = 3.0  # pt: how close a drawn edge must be to a row boundary


class _PageImage:
    """Grayscale render of a page, used to look for drawn horizontal rules.

    Works for digital and scanned PDFs alike, since both show lines as pixels.
    """

    SCALE = 2.0

    def __init__(self, page: pdfium.PdfPage):
        self.img = page.render(scale=self.SCALE, grayscale=True).to_pil().convert("L")
        self.px = self.img.load()
        self.w, self.h = self.img.size

    def has_rule(self, y: float, x0: float, x1: float) -> bool:
        """Is there a dark horizontal line near y (pt) across the middle of [x0, x1]?"""
        s = self.SCALE
        a, b = int((x0 + (x1 - x0) * 0.2) * s), int((x1 - (x1 - x0) * 0.2) * s)
        a, b = max(0, a), min(self.w - 1, b)
        if b - a < 4:
            return True  # too narrow to judge: assume separated (never merge blindly)
        for yy in range(int((y - LINE_TOL) * s), int((y + LINE_TOL) * s) + 1):
            if not 0 <= yy < self.h:
                continue
            dark = sum(1 for xx in range(a, b) if self.px[xx, yy] < 150)
            if dark / (b - a) > 0.6:
                return True
        return False


def _fix_table(table: TableItem, page_img: _PageImage, page_height: float) -> int:
    data = table.data
    cells = data.table_cells
    if not cells:
        return 0

    # Collapse horizontal spans: keep text in the first column only.
    for c in cells:
        if c.col_span > 1 and not c.column_header:
            c.end_col_offset_idx = c.start_col_offset_idx + 1
            c.col_span = 1

    def bbox(c):
        return c.bbox.to_top_left_origin(page_height) if c.bbox else None

    # Row extents (top/bottom) and column extents (left/right) from cells that
    # occupy a single row / column.
    rows: dict[int, list[float]] = {}
    cols: dict[int, list[float]] = {}
    for c in cells:
        b = bbox(c)
        if not b:
            continue
        if c.row_span == 1:
            r = rows.setdefault(c.start_row_offset_idx, [b.t, b.b])
            r[0], r[1] = min(r[0], b.t), max(r[1], b.b)
        if c.col_span == 1:
            k = cols.setdefault(c.start_col_offset_idx, [b.l, b.r])
            k[0], k[1] = min(k[0], b.l), max(k[1], b.r)

    # Every grid slot a cell covers, so slots inside an existing merge are
    # never mistaken for empty ones.
    occ: dict[tuple[int, int], object] = {}
    for c in cells:
        for r in range(c.start_row_offset_idx, c.end_row_offset_idx):
            for k in range(c.start_col_offset_idx, c.end_col_offset_idx):
                occ[(r, k)] = c

    def filled(r, k):
        c = occ.get((r, k))
        return c is not None and bool(c.text.strip())

    def open_between(r_top, r_bottom, x0, x1):
        """No visible rule between consecutive rows r_top and r_bottom in this column."""
        if r_top not in rows or r_bottom not in rows:
            return False
        return not page_img.has_rule((rows[r_top][1] + rows[r_bottom][0]) / 2, x0, x1)

    def owner(row, col, step, x0, x1):
        """Walk from an empty slot towards a filled cell, only through open boundaries."""
        r = row
        while True:
            nxt = r + step
            if nxt not in rows:
                return None
            top, bottom = (nxt, r) if step < 0 else (r, nxt)
            if not open_between(top, bottom, x0, x1):
                return None
            if filled(nxt, col):
                c = occ[(nxt, col)]
                return None if c.column_header else c
            if (nxt, col) in occ and occ[(nxt, col)].column_header:
                return None
            r = nxt

    fixed = 0
    for col, (x0, x1) in cols.items():
        for row in sorted(rows):
            if filled(row, col):
                continue
            # Only real data rows: something else on this row has text.
            if not any(filled(row, k) for k in cols if k != col):
                continue
            up, down = owner(row, col, -1, x0, x1), owner(row, col, 1, x0, x1)
            if (up is None) == (down is None):
                continue  # nobody, or ambiguous: leave it empty rather than guess
            cell = up or down
            if cell.col_span != 1:
                continue
            ph = occ.get((row, col))
            if ph is not None and ph in cells:
                cells.remove(ph)
            cell.start_row_offset_idx = min(cell.start_row_offset_idx, row)
            cell.end_row_offset_idx = max(cell.end_row_offset_idx, row + 1)
            cell.row_span = cell.end_row_offset_idx - cell.start_row_offset_idx
            for r in range(cell.start_row_offset_idx, cell.end_row_offset_idx):
                occ[(r, col)] = cell
            fixed += 1
    return fixed


def fix_tables(doc: DoclingDocument, pdf_bytes: bytes) -> int:
    """Repair merged cells in every table of a PDF-derived document. Returns #fixes."""
    pdf = pdfium.PdfDocument(pdf_bytes)
    images: dict[int, _PageImage] = {}
    fixed = 0
    for table in doc.tables:
        if not table.prov:
            continue
        page_no = table.prov[0].page_no
        if page_no not in images:
            images[page_no] = _PageImage(pdf[page_no - 1])
        fixed += _fix_table(table, images[page_no], doc.pages[page_no].size.height)
    return fixed
