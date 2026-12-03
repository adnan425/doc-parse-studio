"""Turn chart images into Markdown tables with a local vision model (Ollama).

Docling finds pictures but only reports them as `<!-- image -->`. For each
picture big enough to hold a chart, we crop it from the page render and ask
the vision model what it is. Charts (and tables that were pasted as images)
come back as rows and columns, which replace the placeholder; logos, photos
and stamps are left alone.

Values that are not printed on the chart (read off an axis instead) are
flagged as approximate in the output, so nobody mistakes them for exact data.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re

import httpx
import pypdfium2 as pdfium
from PIL import Image

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
VISION_MODEL = os.getenv("VISION_MODEL", "qwen2.5vl:7b")
CHARTS = os.getenv("CHARTS", "1") != "0"
MIN_AREA = float(os.getenv("CHART_MIN_AREA", "0.04"))  # share of the page; logos are usually smaller
MAX_PER_DOC = int(os.getenv("CHART_MAX_PER_DOC", "12"))
RENDER_SCALE = 2.0

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["chart", "table", "logo", "photo", "diagram", "other"]},
        "title": {"type": ["string", "null"]},
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
    },
    "required": ["kind", "title", "columns", "rows"],
}

PROMPT = """This image was cropped from a document page. Classify it as one of:
chart (bar, line, pie, area, scatter or any plot of data), table (a grid of
cells), logo, photo, diagram, other.

If it is a chart or table, transcribe its data:
- columns: the header row. For a chart, the first column is the category or
  x-axis label, then one column per data series (use the legend names).
- rows: one row per category / x value, cells as strings, numbers exactly as
  printed including units and % signs.
- title: the chart or table title if one is printed, else null.
- If a value is not written on the chart, read it off the axis as closely as
  you can.

For logo, photo, diagram or other, return empty columns and rows."""


def _png_b64(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _cell(s) -> str:
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ").strip()


_NUM = re.compile(r"-?\d+(?:[.,]\d+)*")


def _nums(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUM.findall(str(text))}


def _same(a: str, b: str) -> bool:
    norm = lambda x: re.sub(r"[^a-z0-9%]+", "", x.lower())
    return norm(a) == norm(b)


def estimated(ans: dict, ocr: list[str] | None) -> bool:
    """True when some value in the table is not a number printed in the image.

    The model's own judgement of this is unreliable, so we compare its values
    with the text OCR found inside the picture. Without OCR text we can't tell,
    and say the values may be approximate.
    """
    if not ocr:
        return True
    printed = set().union(*(_nums(x) for x in ocr))
    values = set().union(*(_nums(c) for r in ans.get("rows") or [] for c in r))
    return bool(values - printed)


def to_markdown(ans: dict, ocr: list[str] | None = None) -> str | None:
    cols, rows = ans.get("columns") or [], ans.get("rows") or []
    if not rows:
        return None
    if len(rows) == 1 and len(cols) > 2:  # categories laid out sideways: one row per category reads better
        cols, rows = ["Category", "Value"], [[c, v] for c, v in zip(cols, rows[0])]
    width = max(len(cols), *(len(r) for r in rows))
    cols = list(cols) + [""] * (width - len(cols))
    lines = []
    if ans.get("title"):
        lines += [f"**{_cell(ans['title'])}**", ""]
    lines.append("| " + " | ".join(_cell(c) for c in cols) + " |")
    lines.append("|" + "---|" * width)
    for r in rows:
        r = list(r) + [""] * (width - len(r))
        lines.append("| " + " | ".join(_cell(c) for c in r) + " |")
    if ans.get("kind") == "chart" and estimated(ans, ocr):
        lines += ["", "*Some values were read from the chart axis and are approximate.*"]
    return "\n".join(lines)


def ask(img: Image.Image, ocr: list[str] | None = None) -> dict:
    prompt = PROMPT
    if ocr:
        prompt += ("\n\nOCR found this text in the image (use it to copy printed labels and "
                   "values exactly; it may contain errors): " + " | ".join(ocr[:200]))
    r = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": VISION_MODEL,
            "messages": [{"role": "user", "content": prompt, "images": [_png_b64(img)]}],
            "format": SCHEMA,
            "stream": False,
            "options": {"temperature": 0},
        },
        timeout=240,
    )
    r.raise_for_status()
    return json.loads(r.json()["message"]["content"])


class _Pages:
    """Lazily rendered page images (PDF pages, or the uploaded image itself)."""

    def __init__(self, data: bytes, suffix: str):
        self.data, self.suffix, self.cache = data, suffix, {}
        self.pdf = pdfium.PdfDocument(data) if suffix == ".pdf" else None

    def get(self, page_no: int) -> Image.Image | None:
        if page_no not in self.cache:
            if self.pdf is not None:
                img = self.pdf[page_no - 1].render(scale=RENDER_SCALE).to_pil()
            elif self.suffix in {".png", ".jpg", ".jpeg", ".tiff"}:
                img = Image.open(io.BytesIO(self.data))
            else:
                img = None
            self.cache[page_no] = img
        return self.cache[page_no]


def convert_charts(blocks: list[dict], data: bytes, suffix: str) -> list[dict]:
    """Replace chart pictures in `blocks` with tables, in place. Returns the changed blocks."""
    if not CHARTS:
        return []
    pages, changed, tried = _Pages(data, suffix), [], 0
    for i, b in enumerate(blocks):
        if b["label"] != "picture":
            continue
        l, t, r, bt = b["bbox"]
        if (r - l) * (bt - t) < MIN_AREA or tried >= MAX_PER_DOC:
            continue
        img = pages.get(b["page"])
        if img is None:
            continue
        W, H = img.size
        pad = 0.01
        crop = img.crop((int(max(0, l - pad) * W), int(max(0, t - pad) * H),
                         int(min(1, r + pad) * W), int(min(1, bt + pad) * H)))
        tried += 1
        try:
            ans = ask(crop, b.get("_ocr"))
        except Exception:  # model missing or busy: keep the placeholder
            continue
        if ans.get("kind") not in ("chart", "table"):
            continue
        prev = blocks[i - 1] if i else None
        if ans.get("title") and prev and prev["page"] == b["page"] and _same(prev["markdown"], ans["title"]):
            ans["title"] = None  # the heading right above already says it
        md = to_markdown(ans, b.get("_ocr"))
        if md:
            b["label"], b["markdown"] = ("chart" if ans["kind"] == "chart" else "table"), md
            changed.append(b)
    return changed
