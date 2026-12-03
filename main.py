"""Local document service: a free, self-hosted alternative to LlamaParse.

Endpoints:
  GET  /health   - service + Ollama status
  POST /parse          - document -> Markdown
  POST /layout         - page images + region boxes + Markdown, for the viewer
  POST /layout/stream  - the same, streamed page by page (NDJSON)
  POST /extract        - document + JSON schema -> filled JSON with citations
"""

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import httpx
from docling.document_converter import DocumentConverter
from docling_core.types.doc import (
    ContentLayer,
    DoclingDocument,
    ListItem,
    PictureItem,
    SectionHeaderItem,
    TableItem,
    TitleItem,
)
import base64
import hashlib
import io
from collections import OrderedDict

import pypdfium2 as pdfium

from blocks import attach_picture_texts, blocks_markdown, build_blocks, page_words, picture_texts, public
from charts import VISION_MODEL, convert_charts
from table_fix import fix_tables
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

STATIC_DIR = Path(__file__).parent / "static"

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3:8b")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "50"))
# Roughly what fits in the model's context window alongside the prompt.
MAX_EXTRACT_CHARS = int(os.getenv("MAX_EXTRACT_CHARS", "40000"))
MAX_VIEW_PAGES = int(os.getenv("MAX_VIEW_PAGES", "30"))  # page images rendered for the viewer
ALLOWED_SUFFIXES ={".pdf", ".docx", ".pptx", ".xlsx", ".html", ".md", ".png", ".jpg", ".jpeg", ".tiff"}

app = FastAPI(title="Doc Service", version="0.1.0")
converter = DocumentConverter()  # loads layout/table models once at startup


def _warm_up() -> None:
    """Parse a blank page in the background so the first real upload isn't slow."""
    try:
        pdf = pdfium.PdfDocument.new()
        pdf.new_page(595, 842)
        buf = io.BytesIO()
        pdf.save(buf)
        with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp:
            tmp.write(buf.getvalue())
            tmp.flush()
            converter.convert(tmp.name)
    except Exception:  # warm-up is only an optimisation
        pass


threading.Thread(target=_warm_up, daemon=True).start()


# Include page headers/footers: quotes and invoices often put the date or
# reference number there, and Docling drops them from the body by default.
LAYERS = {ContentLayer.BODY, ContentLayer.FURNITURE}


def _read_upload(upload: UploadFile) -> tuple[bytes, str]:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(400, f"Unsupported file type '{suffix}'. Allowed: {sorted(ALLOWED_SUFFIXES)}")
    data = upload.file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File larger than {MAX_UPLOAD_MB} MB")
    return data, suffix


def _page_blocks(path: str, data: bytes, suffix: str, page_range=None) -> tuple[list[dict], int]:
    """Parse the whole file, or one page range of a PDF, into reader-level blocks."""
    try:
        result = converter.convert(path, page_range=page_range) if page_range else converter.convert(path)
    except Exception as e:  # Docling raises various errors on corrupt input
        raise HTTPException(422, f"Could not parse document: {e}") from e
    doc = result.document
    if suffix == ".pdf":
        try:
            fix_tables(doc, data)
        except Exception:  # repair is best-effort; the unrepaired parse is still valid
            pass
    blocks = build_blocks(_regions(doc), page_words(result))
    attach_picture_texts(blocks, picture_texts(result))
    return blocks, doc.num_pages()


def _iter_parse(data: bytes, suffix: str):
    """Yield ("page", page_no, blocks) per parsed page, then ("charts", None, changed blocks).

    PDFs are parsed one page at a time so a viewer can show results as they
    arrive. Block ids are numbered across the whole document.
    """
    blocks: list[dict] = []
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        tmp.write(data)
        tmp.flush()
        if suffix == ".pdf":
            n = len(pdfium.PdfDocument(data))
            ranges = [(p, p) for p in range(1, n + 1)]
        else:
            ranges = [None]
        for rng in ranges:
            page, _ = _page_blocks(tmp.name, data, suffix, rng)
            for b in page:
                b["id"] = len(blocks)
                blocks.append(b)
            yield "page", (rng[0] if rng else 1), [public(b) for b in page]
    changed = convert_charts(blocks, data, suffix)  # chart pictures -> tables (local vision model)
    yield "charts", None, [public(b) for b in changed]


_CACHE: "OrderedDict[str, list[dict]]" = OrderedDict()  # sha256 of file -> blocks
_PARSE_SECONDS: dict[str, float] = {}  # how long the first parse took, for the viewer
CACHE_SIZE = 16


def _cache_put(key: str, blocks: list[dict]) -> None:
    _CACHE[key] = blocks
    _CACHE.move_to_end(key)
    while len(_CACHE) > CACHE_SIZE:
        old, _ = _CACHE.popitem(last=False)
        _PARSE_SECONDS.pop(old, None)


def _parse(data: bytes, suffix: str) -> list[dict]:
    """All blocks of a file, from the cache when the same file was parsed before."""
    key = hashlib.sha256(data).hexdigest()
    if key not in _CACHE:
        start = time.perf_counter()
        blocks: list[dict] = []
        for kind, _page, items in _iter_parse(data, suffix):
            if kind == "page":
                blocks.extend(items)
            else:
                for b in items:  # charts converted to tables
                    blocks[b["id"]] = b
        _cache_put(key, blocks)
        _PARSE_SECONDS[key] = round(time.perf_counter() - start, 2)
    return _CACHE[key]


def _page_count(blocks: list[dict]) -> int:
    return max((b["page"] for b in blocks), default=1)


def _markdown(doc: DoclingDocument) -> str:
    return doc.export_to_markdown(included_content_layers=LAYERS, escape_html=False)


def _page_images(data: bytes, suffix: str, max_pages: int):
    """Yield (page_no, PNG data URL) for the viewer (PDFs and images only)."""
    if suffix in {".png", ".jpg", ".jpeg"}:
        mime = "png" if suffix == ".png" else "jpeg"
        yield 1, f"data:image/{mime};base64," + base64.b64encode(data).decode()
        return
    if suffix != ".pdf":
        return
    pdf = pdfium.PdfDocument(data)
    for i in range(min(len(pdf), max_pages)):
        buf = io.BytesIO()
        pdf[i].render(scale=1.6).to_pil().save(buf, format="PNG", optimize=True)
        yield i + 1, "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _page_sizes(data: bytes, suffix: str) -> list[dict]:
    if suffix != ".pdf":
        return []
    pdf = pdfium.PdfDocument(data)
    return [{"page": i + 1, "width": pdf[i].get_width(), "height": pdf[i].get_height()} for i in range(len(pdf))]


def _region_markdown(item, doc: DoclingDocument) -> str:
    if isinstance(item, TableItem):
        return item.export_to_markdown(doc=doc)
    if isinstance(item, PictureItem):
        return "<!-- image -->"
    text = getattr(item, "text", "") or ""
    if isinstance(item, SectionHeaderItem):
        return "## " + text
    if isinstance(item, TitleItem):
        return "# " + text
    if isinstance(item, ListItem):
        return "- " + text
    return text


def _strict_schema(schema):
    """Make every object property required but nullable.

    With optional fields, constrained decoding lets the model skip them, and it
    tends to jump straight to the required ones (e.g. writing the subtotal as
    `total`). Requiring all fields, in the caller's order, makes it walk through
    each one; null still covers values the document doesn't have.
    """
    if isinstance(schema, list):
        return [_strict_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _strict_schema(v) for k, v in schema.items()}
    props = out.get("properties")
    if isinstance(props, dict):
        required = set(schema.get("required", []))
        for name, prop in props.items():
            if name not in required and isinstance(prop, dict) and "type" in prop:
                types = prop["type"] if isinstance(prop["type"], list) else [prop["type"]]
                prop["type"] = types if "null" in types else types + ["null"]
        out["required"] = list(props)
    return out


@app.get("/", include_in_schema=False)
def playground():
    return FileResponse(STATIC_DIR / "index.html")


EXAMPLES_DIR = Path(__file__).parent / "examples"


@app.get("/examples/{name}", include_in_schema=False)
def example(name: str):
    """Sample documents for the playground's "Try the sample" button."""
    path = (EXAMPLES_DIR / name).resolve()
    if path.parent != EXAMPLES_DIR.resolve() or path.suffix.lower() not in ALLOWED_SUFFIXES or not path.is_file():
        raise HTTPException(404, "No such example")
    return FileResponse(path)


@app.get("/health")
def health():
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3)
        models = [m["name"] for m in r.json().get("models", [])]
        ollama = {"ok": True, "models": models, "model_ready": OLLAMA_MODEL in models,
                  "vision_model": VISION_MODEL, "vision_ready": VISION_MODEL in models}
    except Exception as e:
        ollama = {"ok": False, "error": str(e)}
    return {"ok": True, "model": OLLAMA_MODEL, "ollama": ollama}


@app.post("/parse")
def parse(file: UploadFile = File(...)):
    start = time.perf_counter()
    data, suffix = _read_upload(file)
    blocks = _parse(data, suffix)
    return {
        "filename": file.filename,
        "pages": _page_count(blocks),
        "seconds": round(time.perf_counter() - start, 2),
        "markdown": blocks_markdown(blocks),
    }


def _regions(doc: DoclingDocument) -> list[dict]:
    """Every laid-out item with its page, label, box (0-1, top-left) and Markdown.

    Region ids are their reading-order index, so /layout and /extract on the
    same file agree on them.
    """
    regions = []
    for item, _level in doc.iterate_items(included_content_layers=LAYERS):
        if not getattr(item, "prov", None):
            continue
        prov = item.prov[0]
        page = doc.pages.get(prov.page_no)
        if not page:
            continue
        w, h = page.size.width, page.size.height
        box = prov.bbox.to_top_left_origin(h)
        regions.append({
            "id": len(regions),
            "page": prov.page_no,
            "label": str(item.label.value if hasattr(item.label, "value") else item.label),
            "bbox": [round(box.l / w, 4), round(box.t / h, 4), round(box.r / w, 4), round(box.b / h, 4)],
            "markdown": _region_markdown(item, doc),
        })
    return regions


_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[float]:
    out = set()
    for tok in _NUM_RE.findall(text):
        try:
            out.add(round(float(tok.replace(",", "")), 6))
        except ValueError:
            pass
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _citations(data, regions: list[dict]) -> dict[str, list[int]]:
    """Link each extracted value to the regions whose text contains it.

    Keys are JSON paths like `vehicle_rates[0].rate_percent`. Numbers match
    numerically (so 4000 matches "4,000/-"); strings match as a normalised
    substring. Booleans, nulls and very short strings are not cited.
    """
    region_nums = [_numbers(r["markdown"]) for r in regions]
    region_text = [_norm(r["markdown"]) for r in regions]
    cites: dict[str, list[int]] = {}

    def walk(value, path):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, f"{path}[{i}]")
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, (int, float)):
            n = round(float(value), 6)
            hits = [r["id"] for r, nums in zip(regions, region_nums) if n in nums]
            if hits:
                cites[path] = hits[:3]
        elif isinstance(value, str) and len(value.strip()) >= 3:
            needle = _norm(value)
            hits = [r["id"] for r, text in zip(regions, region_text) if needle in text]
            if not hits:  # numeric strings like "AED 2,500" or "17.4%"
                nums = _numbers(value)
                if nums:
                    hits = [r["id"] for r, rn in zip(regions, region_nums) if nums <= rn]
            if hits:
                cites[path] = hits[:3]

    walk(data, "")
    return cites


@app.post("/layout")
def layout(file: UploadFile = File(...)):
    """Parse and return what the viewer needs: page images, region boxes, Markdown.

    Region boxes are fractions of the page (0-1, top-left origin) so the
    frontend can overlay them on the page image at any size.
    """
    start = time.perf_counter()
    data, suffix = _read_upload(file)
    blocks = _parse(data, suffix)
    pages = {p["page"]: p for p in _page_sizes(data, suffix)} or {
        n: {"page": n} for n in range(1, _page_count(blocks) + 1)}
    for no, img in _page_images(data, suffix, MAX_VIEW_PAGES):
        pages.setdefault(no, {"page": no})["image"] = img
    return {
        "filename": file.filename,
        "pages": list(pages.values()),
        "regions": blocks,
        "markdown": blocks_markdown(blocks),
        "seconds": round(time.perf_counter() - start, 2),
    }


@app.post("/layout/stream")
def layout_stream(file: UploadFile = File(...)):
    """Same as /layout, streamed as newline-delimited JSON events.

    {"type":"start","filename","pages":[{page,width,height}]}
    {"type":"image","page","image"}          one per page, before parsing starts
    {"type":"regions","page","regions":[..]} as each page is parsed
    {"type":"update","regions":[..]}         blocks changed later (charts -> tables)
    {"type":"done","seconds","cached","markdown"}  or  {"type":"error","detail"}
    """
    start = time.perf_counter()
    data, suffix = _read_upload(file)
    name = file.filename

    def events():
        def ev(obj):
            return json.dumps(obj) + "\n"

        try:
            key = hashlib.sha256(data).hexdigest()
            sizes = _page_sizes(data, suffix)
            yield ev({"type": "start", "filename": name, "pages": sizes})
            for no, img in _page_images(data, suffix, MAX_VIEW_PAGES):
                yield ev({"type": "image", "page": no, "image": img})
            cached = key in _CACHE
            if cached:
                blocks = _CACHE[key]
                for p in sorted({b["page"] for b in blocks}):
                    yield ev({"type": "regions", "page": p, "regions": [b for b in blocks if b["page"] == p]})
            else:
                blocks = []
                for kind, page, items in _iter_parse(data, suffix):
                    if kind == "page":
                        blocks.extend(items)
                        yield ev({"type": "regions", "page": page, "regions": items})
                    elif items:
                        for b in items:
                            blocks[b["id"]] = b
                        yield ev({"type": "update", "regions": items})
                _cache_put(key, blocks)
                _PARSE_SECONDS[key] = round(time.perf_counter() - start, 2)
            yield ev({"type": "done", "seconds": _PARSE_SECONDS.get(key, round(time.perf_counter() - start, 2)), "cached": cached,
                      "markdown": blocks_markdown(blocks)})
        except HTTPException as e:
            yield ev({"type": "error", "detail": e.detail})
        except Exception as e:  # keep the stream well-formed for the viewer
            yield ev({"type": "error", "detail": str(e)})

    return StreamingResponse(events(), media_type="application/x-ndjson")


@app.post("/extract")
def extract(
    file: UploadFile = File(...),
    extraction_schema: str = Form(..., alias="schema", description="JSON Schema describing the fields to extract"),
    instructions: str = Form("", description="Optional extra guidance for the model"),
):
    try:
        json_schema = json.loads(extraction_schema)
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"schema is not valid JSON: {e}") from e

    start = time.perf_counter()
    data, suffix = _read_upload(file)
    blocks = _parse(data, suffix)
    markdown, pages = blocks_markdown(blocks), _page_count(blocks)
    truncated = len(markdown) > MAX_EXTRACT_CHARS
    text = markdown[:MAX_EXTRACT_CHARS]

    prompt = (
        "Extract the requested fields from the document below. "
        "Use only information present in the document; use null when a field is missing.\n"
        f"{instructions}\n\n<document>\n{text}\n</document>"
    )
    try:
        r = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": OLLAMA_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                # Ollama structured output: constrains reply to the schema
                "format": _strict_schema(json_schema),
                "stream": False,
                "think": False,
                "options": {"temperature": 0, "num_ctx": 16384},
            },
            timeout=300,
        )
        r.raise_for_status()
        data = json.loads(r.json()["message"]["content"])
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Ollama request failed: {e}") from e
    except (KeyError, json.JSONDecodeError) as e:
        raise HTTPException(502, f"Model returned invalid JSON: {e}") from e

    return {
        "filename": file.filename,
        "pages": pages,
        "truncated": truncated,
        "seconds": round(time.perf_counter() - start, 2),
        "data": data,
        "citations": _citations(data, blocks),
    }
