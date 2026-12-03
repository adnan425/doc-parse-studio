"""Turn Docling's line-level regions into reader-level blocks.

Docling reports roughly one region per text line. That is precise but loses
the structure a reader sees:

* Forms without borders (label column on the left, values on the right) come
  out as unrelated lines, and Docling sometimes glues a value onto its label's
  text. We rebuild such forms from the positioned words of the layout stage,
  where labels and values are still separate, and emit one key/value table.
* Consecutive lines of a paragraph or list become one block.
* A heading directly followed by another heading (title + subtitle) becomes
  one block.

Everything works on normalised page coordinates (0-1, top-left origin).
"""

from __future__ import annotations

from dataclasses import dataclass

TEXTY = {"text", "paragraph", "list_item", "section_header", "caption", "footnote"}
LABEL_MAX_W = 0.30   # a form label is a short line...
LABEL_MAX_L = 0.25   # ...starting near the left margin
ALIGN_TOL = 0.015    # labels share a left edge within this
MIN_ROWS = 3
MIN_PICTURE_AREA = 0.002  # fraction of the page; smaller pictures are dropped


@dataclass
class Word:
    l: float
    t: float
    r: float
    b: float
    text: str

    @property
    def cy(self) -> float:
        return (self.t + self.b) / 2


def page_words(conv_result) -> dict[int, list[Word]]:
    """Positioned text of every text-like layout element, per page (1-based)."""
    out: dict[int, list[Word]] = {}
    for page in conv_result.pages:
        if not page.assembled or not page.size:
            continue
        w, h = page.size.width, page.size.height
        words = out.setdefault(page.page_no, [])  # Docling page numbers are 1-based
        for el in page.assembled.elements:
            label = str(getattr(el.label, "value", el.label))
            if label not in TEXTY or not getattr(el, "cluster", None):
                continue
            for c in el.cluster.cells:
                b = c.rect.to_bounding_box().to_top_left_origin(h)
                if c.text.strip():
                    words.append(Word(b.l / w, b.t / h, b.r / w, b.b / h, c.text.strip()))
    return out


def picture_texts(conv_result) -> dict[int, list[tuple[list[float], list[str]]]]:
    """Text the layout/OCR stage found inside each picture, per page: [(bbox, texts)].

    Used to tell printed chart values from values read off an axis.
    """
    out: dict[int, list[tuple[list[float], list[str]]]] = {}
    for page in conv_result.pages:
        if not page.assembled or not page.size:
            continue
        w, h = page.size.width, page.size.height
        for el in page.assembled.elements:
            if str(getattr(el.label, "value", el.label)) != "picture" or not getattr(el, "cluster", None):
                continue
            b = el.cluster.bbox.to_top_left_origin(h)
            texts = [c.text.strip() for c in el.cluster.cells if c.text.strip()]
            out.setdefault(page.page_no, []).append(([b.l / w, b.t / h, b.r / w, b.b / h], texts))
    return out


def attach_picture_texts(blocks: list[dict], texts_by_page) -> None:
    """Store OCR text on picture blocks as `_ocr` (internal; stripped before output)."""
    for b in blocks:
        if b["label"] != "picture":
            continue
        best, best_area = None, 0.0
        for box, texts in texts_by_page.get(b["page"], []):
            l, t = max(box[0], b["bbox"][0]), max(box[1], b["bbox"][1])
            r, bt = min(box[2], b["bbox"][2]), min(box[3], b["bbox"][3])
            area = max(0.0, r - l) * max(0.0, bt - t)
            if area > best_area:
                best, best_area = texts, area
        if best is not None:
            b["_ocr"] = best


def public(block: dict) -> dict:
    """A block without internal keys, for API output."""
    return {k: v for k, v in block.items() if not k.startswith("_")}


def _lines(words: list[Word]) -> list[str]:
    """Group words into visual lines (by vertical overlap) and read left to right."""
    lines: list[list[Word]] = []
    for wd in sorted(words, key=lambda x: (x.cy, x.l)):
        if lines and abs(lines[-1][0].cy - wd.cy) < (wd.b - wd.t) * 0.6:
            lines[-1].append(wd)
        else:
            lines.append([wd])
    return [" ".join(x.text for x in sorted(ln, key=lambda x: x.l)) for ln in lines]


def _cell(text_lines: list[str]) -> str:
    return "<br>".join(t.replace("|", "\\|") for t in text_lines)


def _find_forms(regions: list[dict], words: list[Word]) -> list[dict]:
    """Detect label/value forms on one page and return synthetic table blocks."""
    texts = [r for r in regions if r["label"] in ("text", "paragraph")]
    labels = [r for r in texts
              if r["bbox"][0] < LABEL_MAX_L and r["bbox"][2] - r["bbox"][0] < LABEL_MAX_W]
    if len(labels) < MIN_ROWS:
        return []
    # The largest group of labels sharing a left edge is the label column.
    best: list[dict] = []
    for anchor in labels:
        group = [r for r in labels if abs(r["bbox"][0] - anchor["bbox"][0]) <= ALIGN_TOL]
        if len(group) > len(best):
            best = group
    if len(best) < MIN_ROWS:
        return []
    best.sort(key=lambda r: r["bbox"][1])
    label_r = max(r["bbox"][2] for r in best)
    top, last_t = best[0]["bbox"][1], best[-1]["bbox"][1]

    # Value column: text that starts right of the labels, level with them.
    value_l = min((r["bbox"][0] for r in regions
                   if r["bbox"][0] > label_r - 0.005 and top - 0.01 <= r["bbox"][1] <= last_t + 0.05),
                  default=None)
    if value_l is None:
        return []
    split = value_l - 0.005

    # The last row runs down while right-column content continues without a big gap.
    bottom = best[-1]["bbox"][3]
    for r in sorted(regions, key=lambda r: r["bbox"][1]):
        if r["bbox"][1] >= last_t - 0.005 and r["bbox"][0] >= split and r["label"] in TEXTY:
            if r["bbox"][1] - bottom > 0.03:
                break
            bottom = max(bottom, r["bbox"][3])

    rows, starts = [], [r["bbox"][1] - 0.004 for r in best] + [bottom + 0.001]
    for i in range(len(best)):
        y0, y1 = starts[i], starts[i + 1]
        in_row = [w for w in words if y0 <= w.cy < y1]
        key = _lines([w for w in in_row if w.r <= split + 0.01 and w.l < split])
        val = _lines([w for w in in_row if w.l >= split])
        if key:
            rows.append((" ".join(key), val))
    if sum(1 for _, v in rows if v) < MIN_ROWS:
        return []

    md = "| Field | Value |\n|---|---|\n" + "\n".join(f"| {_cell([k])} | {_cell(v)} |" for k, v in rows)
    used = [w for w in words if starts[0] <= w.cy < starts[-1]]
    bbox = [min(w.l for w in used), starts[0], max(w.r for w in used), bottom]
    return [{"label": "key_value", "bbox": [round(x, 4) for x in bbox], "markdown": md}]


def _inside(r: dict, box: list[float]) -> bool:
    cx, cy = (r["bbox"][0] + r["bbox"][2]) / 2, (r["bbox"][1] + r["bbox"][3]) / 2
    return box[0] - 0.01 <= cx <= box[2] + 0.01 and box[1] - 0.005 <= cy <= box[3] + 0.005


def _mergeable(a: dict, b: dict) -> bool:
    if a["page"] != b["page"]:
        return False
    la, lb = a["label"], b["label"]
    same = (la == lb and la in ("text", "paragraph", "list_item")) or (la == lb == "section_header")
    if not same:
        return False
    (al, at, ar, ab), (bl, bt, br, bb) = a["bbox"], b["bbox"]
    line_h = min(ab - at, bb - bt) if la != "list_item" else 0.02
    gap = bt - ab
    if gap < -0.005 or gap > max(0.012, line_h * 1.1):
        return False
    overlap = min(ar, br) - max(al, bl)
    return overlap > 0.5 * min(ar - al, br - bl)


def build_blocks(regions: list[dict], words_by_page: dict[int, list[Word]]) -> list[dict]:
    """Regions in reading order -> blocks in reading order, re-numbered from 0."""
    out: list[dict] = []
    pages = sorted({r["page"] for r in regions})
    for page in pages:
        page_regions = [r for r in regions if r["page"] == page]
        forms = _find_forms(page_regions, words_by_page.get(page, []))
        absorbed: set[int] = set()
        placed: dict[int, dict] = {}
        for form in forms:
            members = [r for r in page_regions
                       if r["label"] in TEXTY and _inside(r, form["bbox"])]
            if not members:
                continue
            absorbed |= {r["id"] for r in members}
            placed[min(r["id"] for r in members)] = {**form, "page": page}

        merged: list[dict] = []
        for r in page_regions:
            if r["id"] in placed:
                merged.append(placed[r["id"]])
            if r["id"] in absorbed:
                continue
            l, t, rr, b = r["bbox"]
            if r["label"] == "picture" and (rr - l) * (b - t) < MIN_PICTURE_AREA:
                continue  # icons, bullets, stamps: noise for a reader
            if merged and _mergeable(merged[-1], r):
                prev = merged[-1]
                prev["bbox"] = [min(prev["bbox"][0], r["bbox"][0]), min(prev["bbox"][1], r["bbox"][1]),
                                max(prev["bbox"][2], r["bbox"][2]), max(prev["bbox"][3], r["bbox"][3])]
                sep = "\n"
                prev["markdown"] = prev["markdown"] + sep + (
                    "#" * (prev["markdown"].count("#", 0, 3) + 1) + r["markdown"].lstrip("#")
                    if r["label"] == "section_header" else r["markdown"])
            else:
                merged.append(dict(r))
        out.extend(merged)
    for i, r in enumerate(out):
        r["id"] = i
    return out


def blocks_markdown(blocks: list[dict]) -> str:
    return "\n\n".join(b["markdown"] for b in blocks if b["markdown"])
