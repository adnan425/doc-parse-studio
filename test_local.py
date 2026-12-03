"""Smoke test for the local doc service.

Usage: .venv/bin/python test_local.py path/to/invoice.pdf
"""

import json
import os
import sys

import httpx

URL = os.getenv("DOC_SERVICE_URL", "http://127.0.0.1:8100")
INVOICE_SCHEMA = {
    "type": "object",
    "properties": {
        "invoice_number": {"type": "string"},
        "vendor": {"type": "string"},
        "invoice_date": {"type": "string"},
        "due_date": {"type": "string"},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "quantity": {"type": "number"},
                    "amount": {"type": "number"},
                },
                "required": ["description", "quantity", "amount"],
            },
        },
        "subtotal": {"type": "number"},
        "tax": {"type": "number"},
        "total": {"type": "number"},
    },
    "required": ["invoice_number", "vendor", "total", "line_items"],
}


def main(path: str) -> None:
    with httpx.Client(base_url=URL, timeout=600) as client:
        print("== /health")
        print(client.get("/health").json())

        print("\n== /parse")
        with open(path, "rb") as f:
            r = client.post("/parse", files={"file": f})
        r.raise_for_status()
        d = r.json()
        print(f"pages: {d['pages']}  seconds: {d['seconds']}")
        print(d["markdown"])

        print("\n== /extract")
        with open(path, "rb") as f:
            r = client.post("/extract", files={"file": f}, data={"schema": json.dumps(INVOICE_SCHEMA)})
        r.raise_for_status()
        print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
