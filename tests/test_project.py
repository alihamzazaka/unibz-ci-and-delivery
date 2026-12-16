"""Checks on the structure of the system: separate services, gateway, documentation."""
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
SERVICES = {"equipment-service": "equipment_service", "loan-service": "loan_service"}


def code_of(service):
    return "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "services" / service).rglob("*.py")
                     if "tests" not in p.parts)


@pytest.mark.parametrize("service", SERVICES)
def test_each_service_is_self_contained(service):
    folder = ROOT / "services" / service
    for f in ("Dockerfile", "requirements.txt", ".dockerignore"):
        assert (folder / f).is_file(), f"{service} has no {f}"
    assert f"COPY {SERVICES[service]} " in (folder / "Dockerfile").read_text(encoding="utf-8")
    other = next(p for s, p in SERVICES.items() if s != service)
    code = code_of(service)
    assert not re.search(rf"\b(from|import)\s+{other}\b", code), "imports the other service's code"
    other_db = "equipment.db" if service == "loan-service" else "loans.db"
    assert other_db not in code, "opens the other service's database"


def test_compose_gives_each_service_its_own_image_and_volume():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert compose["equipment-service"]["build"] == "./services/equipment-service"
    assert compose["loan-service"]["build"] == "./services/loan-service"
    volumes = [compose[s]["volumes"][0].split(":")[0] for s in SERVICES]
    assert volumes == ["equipment-data", "loan-data"]


def test_every_service_sends_its_traces_to_jaeger():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert compose["jaeger"]["image"].startswith("jaegertracing/jaeger:2")
    for service in SERVICES:
        assert compose[service]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://jaeger:4318"
        requirements = (ROOT / "services" / service / "requirements.txt").read_text(encoding="utf-8")
        assert "opentelemetry-sdk==" in requirements and "opentelemetry-exporter-otlp-proto-http==" in requirements
        assert "tracing.instrument(app)" in code_of(service)
    nginx = (ROOT / "gateway" / "nginx.conf").read_text(encoding="utf-8")
    for needle in ("load_module modules/ngx_otel_module.so;", "endpoint jaeger:4317;",
                   "otel_trace_context propagate;", "otel_service_name gateway;"):
        assert needle in nginx
    assert "-otel" in (ROOT / "gateway" / "Dockerfile").read_text(encoding="utf-8")


def test_frontend_only_talks_to_the_gateway():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'const API_BASE = "/api"' in html and "fetch(API_BASE + path" in html
    assert "localhost:8000" not in html and "-service" not in html   # knows nothing about the backend layout


def test_gateway_routes_every_resource_but_not_the_internal_api():
    conf = (ROOT / "gateway" / "default.conf").read_text(encoding="utf-8")
    for needle in ("location /api/equipment", "location /api/loans", "equipment-service:8000",
                   "loan-service:8000", "frontend:8080"):
        assert needle in conf
    assert "internal" not in re.sub(r"#.*", "", conf)                 # /internal/... is not reachable from outside


@pytest.mark.parametrize("slug,module", [("equipment", "equipment_service.main"), ("loans", "loan_service.main")])
def test_openapi_spec_files_are_current(slug, module):
    app = __import__(module, fromlist=["app"]).app
    spec = json.loads((ROOT / "documentation" / f"openapi-{slug}.json").read_text(encoding="utf-8"))
    assert spec == json.loads(json.dumps(app.openapi())), "run: python tools/export_openapi.py"
    assert spec["servers"] == [{"url": "/api", "description": "Gateway"}]


def test_load_test_uses_only_the_public_api_through_the_gateway():
    locustfile = (ROOT / "perf" / "locustfile.py").read_text(encoding="utf-8")
    paths = re.findall(r'(?:get|post)\(f?"(/[^"?{]*)', locustfile)
    assert paths and all(p.startswith(("/api/equipment", "/api/loans")) for p in paths), paths
    assert "internal" not in locustfile and ":8000" not in locustfile
    runner = (ROOT / "perf" / "run_load_test.py").read_text(encoding="utf-8")
    assert "http://gateway:8080" in runner and '"-p", PROJECT' in runner   # own Compose project, via the gateway


def test_performance_analysis_is_committed_with_its_results():
    notebook = json.loads((ROOT / "perf" / "analysis.ipynb").read_text(encoding="utf-8"))
    code = [c for c in notebook["cells"] if c["cell_type"] == "code"]
    assert code and all(c["execution_count"] for c in code), "run: jupyter nbconvert --execute --inplace"
    assert not any(o["output_type"] == "error" for c in code for o in c["outputs"])
    for chart in ("response-time-vs-load", "throughput-errors-vs-load", "service-time-breakdown",
                  "cpu-memory-vs-load", "resilience"):
        assert (ROOT / "perf" / "results" / "charts" / f"{chart}.png").is_file(), chart
    for folder in ("load", "load-baseline"):       # the final system, and the same test before the fix
        results = ROOT / "perf" / "results" / folder
        runs = json.loads((results / "runs.json").read_text(encoding="utf-8"))["runs"]
        assert {10, 20, 50, 100} <= {r["users"] for r in runs}, folder
        for r in runs:
            assert (results / f"u{r['users']}_traces.json.gz").is_file(), (folder, r["users"])
