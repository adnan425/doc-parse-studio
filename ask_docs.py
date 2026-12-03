"""Ask questions across your documents with LlamaIndex, fully local: no cloud, no credits.

Uses the open-source LlamaIndex framework (MIT) with:
  - Docling to read PDFs/DOCX/etc. (instead of paid LlamaParse)
  - Ollama qwen3:8b as the LLM
  - Ollama nomic-embed-text for embeddings
  - a local on-disk vector store in ./storage

Usage:
  .venv/bin/python ask_docs.py index examples/*.pdf my-docs/*.pdf
  .venv/bin/python ask_docs.py ask "Which supplier has the lowest price?"
  .venv/bin/python ask_docs.py chat
"""

import os
import sys
from pathlib import Path

from llama_index.core import (
    Settings,
    SimpleDirectoryReader,
    StorageContext,
    VectorStoreIndex,
    load_index_from_storage,
)
from llama_index.core.node_parser import MarkdownNodeParser
from llama_index.embeddings.ollama import OllamaEmbedding
from llama_index.llms.ollama import Ollama
from llama_index.readers.docling import DoclingReader

STORAGE = Path(os.getenv("RAG_STORAGE", Path(__file__).parent / "storage"))
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")

Settings.llm = Ollama(
    model=os.getenv("OLLAMA_MODEL", "qwen3:8b"),
    base_url=OLLAMA_URL,
    temperature=0,
    context_window=16384,
    request_timeout=600,
    thinking=False,
)
Settings.embed_model = OllamaEmbedding(model_name="nomic-embed-text", base_url=OLLAMA_URL)


def build_index(files: list[str]) -> None:
    files = [f for f in files if Path(f).is_file()]
    if not files:
        sys.exit("No files to index.")
    reader = DoclingReader(export_type=DoclingReader.ExportType.MARKDOWN)
    docs = SimpleDirectoryReader(
        input_files=files,
        file_extractor={ext: reader for ext in (".pdf", ".docx", ".pptx", ".xlsx", ".html")},
    ).load_data(show_progress=True)
    # Keep the source file name on every chunk so answers can cite it.
    for d in docs:
        d.metadata = {"file_name": Path(d.metadata.get("file_path", d.metadata.get("file_name", "?"))).name}
    nodes = MarkdownNodeParser().get_nodes_from_documents(docs)
    for n in nodes:  # give every chunk its document's name for retrieval context
        n.text = f"[Source: {n.metadata['file_name']}]\n{n.text}"
    index = VectorStoreIndex(nodes, show_progress=True)
    index.storage_context.persist(persist_dir=STORAGE)
    print(f"Indexed {len(docs)} documents into {len(nodes)} chunks -> {STORAGE}")


def load_index() -> VectorStoreIndex:
    if not STORAGE.exists():
        sys.exit("No index yet. Run: ask_docs.py index <files...>")
    return load_index_from_storage(StorageContext.from_defaults(persist_dir=STORAGE))


def ask(question: str) -> None:
    engine = load_index().as_query_engine(similarity_top_k=8)
    response = engine.query(question)
    print(response.response.strip())
    sources = sorted({n.metadata.get("file_name", "?") for n in response.source_nodes})
    print("\nSources:", *sources, sep="\n  - ")


def chat() -> None:
    engine = load_index().as_chat_engine(chat_mode="condense_plus_context", similarity_top_k=8)
    print("Ask about your documents (Ctrl-C to quit).")
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if q:
            print(engine.chat(q).response.strip())


if __name__ == "__main__":
    cmd, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if cmd == "index":
        build_index(args)
    elif cmd == "ask" and args:
        ask(" ".join(args))
    elif cmd == "chat":
        chat()
    else:
        sys.exit(__doc__)
