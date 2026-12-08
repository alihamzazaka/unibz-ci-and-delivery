"""Write the OpenAPI specification of each service to documentation/openapi-<service>.json.

    python tools/export_openapi.py
"""
import json
from pathlib import Path

from app import equipment_service, loan_service

DOCS = Path(__file__).resolve().parent.parent / "documentation"

if __name__ == "__main__":
    for slug, app in (("equipment", equipment_service.app), ("loans", loan_service.app)):
        out = DOCS / f"openapi-{slug}.json"
        out.write_text(json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("written", out)
