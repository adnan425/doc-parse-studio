<div align="center">

<img src="docs/logo.svg" alt="" width="72" height="72">

# Doc Parse Studio

**Turn PDFs, scans and Office files into clean Markdown and JSON — on your own machine, for free.**

No API keys. No per-page credits. Your documents never leave your computer.

[![License: MIT](https://img.shields.io/badge/license-MIT-f5c518.svg)](LICENSE)
![Python 3.11](https://img.shields.io/badge/python-3.11-1a1916.svg)
![Runs locally](https://img.shields.io/badge/runs-100%25%20local-2f9e44.svg)
![Powered by Docling + Ollama](https://img.shields.io/badge/powered%20by-Docling%20%2B%20Ollama-1c7ed6.svg)

<img src="docs/screenshot.png" alt="Doc Parse Studio: a parsed report with coloured layout regions on the left and Markdown output on the right" width="100%">

</div>

## Why

Cloud document parsers (LlamaParse, Azure Document Intelligence, and others) are excellent, but they charge per page and need your files on their servers. That is a problem when you parse thousands of pages, or when the documents are contracts, quotes and invoices you would rather keep private.

Doc Parse Studio is an open-source, local alternative. It combines [Docling](https://github.com/docling-project/docling) layout models, a local LLM through [Ollama](https://ollama.com), and some careful post-processing, and puts a visual playground on top so you can *see* what the parser found.

## What it does

- **See the layout.** Every page is shown with coloured boxes for headings, text, tables, forms, pictures and charts. Hover a box to find its Markdown, and the other way round.
- **Real time.** Pages appear as soon as you upload; regions stream in page by page while the rest is still being read.
- **Tables that survive.** Scanned tables with merged cells are repaired from the ruling lines on the page, so a rate printed once for two rows is not lost.
- **Forms become tables.** Borderless "label: value" layouts (common in quotes, policies and letters) are rebuilt as clean key/value tables.
- **Charts become tables.** A local vision model reads bar, line and pie charts into Markdown tables. Values read off an axis are marked as approximate.
- **Extract to JSON.** Give it a JSON Schema and get the fields back — every value links to the region of the page it came from.
- **Ask across documents.** An optional [LlamaIndex](https://github.com/run-llama/llama_index) script indexes a folder of documents for local question answering.
- **API first.** Everything in the playground is a plain HTTP endpoint.

Supports PDF (digital and scanned), DOCX, PPTX, XLSX, HTML, Markdown, PNG, JPG and TIFF.

## Quick start

You need [Ollama](https://ollama.com/download) and Python 3.11.

```bash
git clone https://github.com/adnan425/doc-parse-studio.git
cd doc-parse-studio
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
ollama pull qwen3:8b        # fills JSON fields (5 GB)
ollama pull qwen2.5vl:7b    # reads charts, optional (6 GB)
```

```bash
.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8100
```

Open **http://127.0.0.1:8100** and drop a document, or click **Try the sample report**.
The first parse downloads Docling's layout and table models (about two minutes, once).

## How it works

```mermaid
flowchart LR
  A[PDF / scan / DOCX] --> B[Docling<br/>layout, OCR, tables]
  B --> C[Repair<br/>merged cells, forms,<br/>reading blocks]
  C --> D[Vision model<br/>charts → tables]
  D --> E[Markdown + regions]
  E --> F[Playground]
  E --> G[LLM + JSON Schema<br/>→ cited JSON]
```

| Step | Tool | Licence |
|---|---|---|
| Layout, OCR, tables | Docling | MIT |
| Table and form repair, block grouping | this repo (`table_fix.py`, `blocks.py`) | MIT |
| Charts → tables | `qwen2.5vl:7b` via Ollama | see the model card |
| Field extraction | `qwen3:8b` via Ollama | Apache 2.0 |
| Question answering (optional) | LlamaIndex | MIT |

## API

Interactive docs: http://127.0.0.1:8100/docs

```bash
# Markdown
curl -F file=@examples/sample-report.pdf http://127.0.0.1:8100/parse

# Regions with boxes (0–1 page coordinates), page images and Markdown
curl -F file=@examples/sample-report.pdf http://127.0.0.1:8100/layout

# The same, streamed page by page as newline-delimited JSON
curl -N -F file=@examples/sample-report.pdf http://127.0.0.1:8100/layout/stream

# Fields from a JSON Schema, with citations back to regions
curl -F file=@invoice.pdf \
     -F 'schema={"type":"object","properties":{"vendor":{"type":"string"},"total":{"type":"number"}}}' \
     http://127.0.0.1:8100/extract
```

Parsed files are cached in memory by content hash, so `/extract` after `/layout` does not parse twice.

## Ask questions across documents

```bash
.venv/bin/pip install -r requirements-rag.txt
ollama pull nomic-embed-text
.venv/bin/python ask_docs.py index my-docs/*.pdf
.venv/bin/python ask_docs.py ask "Which supplier has the lowest price?"
```

## Configuration

| Variable | Default | |
|---|---|---|
| `OLLAMA_URL` | `http://localhost:11434` | |
| `OLLAMA_MODEL` | `qwen3:8b` | model for `/extract` |
| `VISION_MODEL` | `qwen2.5vl:7b` | model for charts |
| `CHARTS` | `1` | `0` skips chart reading (faster) |
| `CHART_MIN_AREA` | `0.04` | pictures smaller than this share of the page are skipped |
| `MAX_UPLOAD_MB` | `50` | |
| `MAX_EXTRACT_CHARS` | `40000` | longer documents are truncated for `/extract` |
| `MAX_VIEW_PAGES` | `30` | page images rendered for the playground |

## Hardware

Runs on a laptop. Tested on a MacBook Pro (Apple M4 Pro, 24 GB RAM): about 3–6 seconds per page for layout, 5–10 seconds per chart, and 30–90 seconds for a full JSON extraction. 16 GB is enough if you skip the vision model. A GPU makes everything faster.

## Honest limits

Local 7–8B models are not as strong as the large models behind paid cloud parsers. On clean digital documents the difference is small; on messy scans, handwriting and dense charts a cloud service will usually do better. Use this when cost, privacy or offline use matter, and measure it on your own documents.

## Roadmap

- [ ] Optional cloud model provider for the hardest pages (hybrid mode)
- [ ] MCP server, so coding agents can parse documents directly
- [ ] Docker image
- [ ] Side-by-side accuracy benchmark

Ideas and pull requests are welcome.

## Credits

Built on [Docling](https://github.com/docling-project/docling) (IBM), [Ollama](https://ollama.com), [Qwen](https://github.com/QwenLM) models and [LlamaIndex](https://github.com/run-llama/llama_index). Not affiliated with any of them.

## License

[MIT](LICENSE)
