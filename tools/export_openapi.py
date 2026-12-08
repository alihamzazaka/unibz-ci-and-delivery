"""Write the OpenAPI specification of the API to documentation/openapi.json.

    python tools/export_openapi.py
"""
import json
from pathlib import Path

from app.main import app

OUT = Path(__file__).resolve().parent.parent / "documentation" / "openapi.json"

if __name__ == "__main__":
    OUT.write_text(json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("written", OUT)
