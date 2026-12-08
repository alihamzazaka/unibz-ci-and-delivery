"""Write the OpenAPI specification of each service to documentation/openapi-<service>.json.

    python tools/export_openapi.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "services" / "equipment-service"), str(ROOT / "services" / "loan-service")]

from equipment_service.main import app as equipment_app  # noqa: E402
from loan_service.main import app as loan_app  # noqa: E402

if __name__ == "__main__":
    for slug, app in (("equipment", equipment_app), ("loans", loan_app)):
        out = ROOT / "documentation" / f"openapi-{slug}.json"
        out.write_text(json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("written", out)
