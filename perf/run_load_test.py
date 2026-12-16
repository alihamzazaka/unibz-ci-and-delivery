"""Runs the load test for every user count, then the resilience test, and writes perf/results/.

    python perf/run_load_test.py                     # everything (about an hour)
    python perf/run_load_test.py --users 10 20 50    # only these user counts
    python perf/run_load_test.py --skip-resilience   # only the load test
    python perf/run_load_test.py --only-resilience   # only the resilience test
    python perf/run_load_test.py --out load-baseline --skip-resilience   # into another folder
                                                     # (results/load-baseline: the code before the fix)
    python perf/run_load_test.py --quiet-cores 1.5   # if other containers keep the computer a little busy

Needs only Docker and Python 3 (standard library). It starts its own copy of the system as the
Compose project "lending-perf" (other ports, its own volumes), so the normal stack and its data
are not touched, and removes it at the end (--keep to keep it). Locust runs in a container on the
same Compose network and calls the gateway, like the web page does.

For every user count (results/load/u<N>_*):
  * the same starting state: empty databases, 20 items, empty queue, Jaeger restarted;
  * Locust: <N> users with the fixed request mix of locustfile.py, started within 10 s, then
    --steady seconds measured (statistics reset once all users run) -> _stats.csv, _failures.csv;
  * CPU and memory of every container, sampled with `docker stats` -> _docker_stats.csv;
  * a sample of the traces from Jaeger, spread over the measured period and taken for each service, so
    that fast and slow operations are both in it -> _traces.json.gz (OTLP JSON).
The steps stop early once the system is clearly overloaded (more than half the requests fail).

Resilience (results/resilience/): 200 users for 7 minutes while equipment-service, loan-service and
RabbitMQ are stopped and started again in turn; Locust's per-second history, the times of the
stops/starts, and checks that nothing was lost once everything is back.
"""
import argparse
import base64
import csv
import gzip
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PERF = Path(__file__).resolve().parent
ROOT = PERF.parent
RESULTS = PERF / "results"
PROJECT = "lending-perf"
PORTS = {"API_PORT": "8020", "RABBITMQ_UI_PORT": "15682", "JAEGER_UI_PORT": "16696"}
API = f"http://localhost:{PORTS['API_PORT']}"
JAEGER = f"http://127.0.0.1:{PORTS['JAEGER_UI_PORT']}"
RABBITMQ = f"http://127.0.0.1:{PORTS['RABBITMQ_UI_PORT']}"
RABBITMQ_AUTH = "Basic " + base64.b64encode(b"lending:lending").decode()
QUEUE = "equipment-service.events"
LOCUST_IMAGE = "locustio/locust:2.48.0"
LOCUST_PROCESSES = 8
USERS = [10, 20, 50, 100, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000]
ITEMS = 20
# Traces: 10 windows over the measured period; in each, traces that involve each service, so that the
# fast operations are sampled as well (Jaeger returns the traces that arrived last, i.e. the slow ones)
TRACE_WINDOWS = 10
TRACES_PER_WINDOW = {"gateway": 25, "equipment-service": 20, "loan-service": 20}     # up to 650 traces

# Worker processes per service (docker-compose.yml): the best split found on the test computer
# (24 cores for Docker); another split can be given as environment variables
WORKERS = {name: os.getenv(name, default) for name, default in (("EQUIPMENT_WORKERS", "6"), ("LOAN_WORKERS", "12"))}

ENV = {**os.environ, **WORKERS, **PORTS}


def log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S}  {msg}", flush=True)


# ---------------------------------------------------------------- docker / http helpers
def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "compose", "-p", PROJECT, *args], cwd=ROOT, env=ENV, check=check,
                          capture_output=True, text=True)


def container(service: str) -> str:
    return f"{PROJECT}-{service}-1"


def http(method: str, url: str, body=None, headers=None, timeout: float = 10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return r.status, (json.loads(raw) if raw else None)


def wait_until(check, what: str, timeout: float = 300) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if check():
                return
        except (OSError, urllib.error.URLError, ValueError, KeyError, subprocess.CalledProcessError):
            pass                                # not ready yet: try again
        time.sleep(2)
    raise TimeoutError(f"timed out waiting for {what}")


def up() -> None:
    """docker compose up, retried: on a busy computer RabbitMQ can take minutes for its first start."""
    for attempt in range(1, 6):
        if compose("up", "-d", "--wait", "--wait-timeout", "300", check=False).returncode == 0:
            break
        log(f"  stack not healthy yet (attempt {attempt}), waiting")
    wait_until(lambda: http("GET", API + "/api/equipment")[0] == 200
               and http("GET", API + "/api/loans")[0] == 200, "the gateway")


def queue_purge() -> None:
    try:
        http("DELETE", f"{RABBITMQ}/api/queues/%2F/{QUEUE}/contents", headers={"Authorization": RABBITMQ_AUTH})
    except urllib.error.HTTPError as e:
        if e.code != 404:                       # 404: the queue does not exist yet
            raise


def queue_depth() -> int:
    return http("GET", f"{RABBITMQ}/api/queues/%2F/{QUEUE}", headers={"Authorization": RABBITMQ_AUTH})[1]["messages"]


def reset_stack(first: bool) -> None:
    """The same starting state for every run: empty service databases, 20 items, empty queue and
    a fresh Jaeger. RabbitMQ keeps running (its first start is slow), its queue is emptied."""
    if first:
        log("building and starting the stack (project lending-perf)")
        compose("down", "-v", "--remove-orphans")
        compose("build")
    else:
        compose("rm", "-s", "-f", "-v", "gateway", "equipment-service", "loan-service", "jaeger")
        for volume in ("equipment-data", "loan-data"):
            subprocess.run(["docker", "volume", "rm", "-f", f"{PROJECT}_{volume}"], capture_output=True, check=True)
        queue_purge()
    up()
    for i in range(1, ITEMS + 1):
        http("POST", API + "/api/equipment", {"name": f"Item {i}", "description": "load test"})
    assert len(http("GET", API + "/api/equipment")[1]) == ITEMS


# ---------------------------------------------------------------- measurements
class DockerStats(threading.Thread):
    """Samples CPU and memory of every running container (`docker stats`, about every 2 s)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.rows, self.stopped = [], threading.Event()

    @staticmethod
    def mib(text: str) -> float:
        value = text.split("/")[0].strip()
        for unit, factor in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("kB", 1 / 1024), ("B", 1 / 1024 ** 2)):
            if value.endswith(unit):
                return float(value[: -len(unit)]) * factor
        return float("nan")

    def run(self):
        while not self.stopped.is_set():
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}"],
                                 capture_output=True, text=True).stdout
            t = time.time()
            for line in out.splitlines():
                s = json.loads(line)
                try:
                    cpu = float(s["CPUPerc"].rstrip("%")) / 100
                except ValueError:
                    continue
                self.rows.append({"time": round(t, 1), "container": s["Name"], "cpu_cores": round(cpu, 4),
                                  "memory_mib": round(self.mib(s["MemUsage"]), 1)})

    def save(self, path: Path):
        self.stopped.set()
        self.join()
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, ["time", "container", "cpu_cores", "memory_mib"])
            w.writeheader()
            w.writerows(self.rows)


def other_containers_cpu() -> float:
    """CPU cores used right now by containers that are not part of this test."""
    out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"],
                         capture_output=True, text=True).stdout
    return sum(float(cpu.rstrip("%")) / 100 for name, cpu in (line.rsplit(" ", 1) for line in out.splitlines())
               if not name.startswith(PROJECT) and cpu.rstrip("%").replace(".", "", 1).isdigit())


WAIT_FOR_QUIET = True
QUIET_CORES = 0.5


def wait_for_quiet(limit: float | None = None) -> None:
    """Measure only while nothing else keeps the computer busy: other containers together below
    `limit` cores in three samples in a row (they are recorded during the run as well)."""
    limit = QUIET_CORES if limit is None else limit
    quiet, said = 0, False
    while WAIT_FOR_QUIET and quiet < 3:
        busy = other_containers_cpu()
        quiet = quiet + 1 if busy < limit else 0
        if quiet == 0:
            if not said:
                log(f"  other containers use {busy:.1f} CPU cores: waiting until they are idle")
                said = True
            time.sleep(10)


def background_cpu(rows: list[dict], start: float, end: float) -> float:
    """Mean CPU cores of other containers during the run (from the docker stats samples)."""
    per_sample: dict[float, float] = {}
    for r in rows:
        if start <= r["time"] <= end and not r["container"].startswith(PROJECT):
            per_sample[r["time"]] = per_sample.get(r["time"], 0) + r["cpu_cores"]
    times = {r["time"] for r in rows if start <= r["time"] <= end}
    return round(sum(per_sample.values()) / len(times), 2) if times else 0.0


def locust(name: str, users: int, seconds: int, *extra: str) -> list[str]:
    rate = max(10, users // 10)                       # all users running within 10 s
    return ["docker", "run", "--rm", "--name", f"{PROJECT}-locust", "--network", f"{PROJECT}_default",
            "--ulimit", "nofile=65536:65536",
            # thousands of users open many connections; a closed one keeps its local port for 60 s
            "--sysctl", "net.ipv4.ip_local_port_range=1024 65535", "--sysctl", "net.ipv4.tcp_tw_reuse=1",
            "-v", f"{PERF}:/mnt/locust", "-w", "/mnt/locust", LOCUST_IMAGE,
            "-f", "locustfile.py", "--headless", "-H", "http://gateway:8080", "-u", str(users), "-r", str(rate),
            "-t", f"{seconds}s", "--csv", f"results/{name}", "--processes", str(LOCUST_PROCESSES),
            "--stop-timeout", "10", "--exit-code-on-error", "0", "--loglevel", "WARNING", *extra]


def rfc3339(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def export_traces(start: float, end: float, path: Path) -> int:
    """Traces that started between start and end, spread evenly over that period: in every window the
    newest traces of each service (TRACES_PER_WINDOW). Written as OTLP JSON, gzipped."""
    resource_spans, trace_ids = [], set()
    step = (end - start) / TRACE_WINDOWS
    for i in range(TRACE_WINDOWS):
        for service, depth in TRACES_PER_WINDOW.items():
            query = (f"query.service_name={service}&query.start_time_min={rfc3339(start + i * step)}"
                     f"&query.start_time_max={rfc3339(start + (i + 1) * step)}&query.search_depth={depth}")
            try:
                with urllib.request.urlopen(f"{JAEGER}/api/v3/traces?{query}", timeout=120) as r:
                    raw = r.read().decode()
            except urllib.error.HTTPError as e:
                if e.code == 404:               # Jaeger's answer for "no traces in this window"
                    continue
                raise
            # grpc-gateway streams one {"result": {...}} object per chunk of traces
            decoder, pos, found = json.JSONDecoder(), 0, set()
            while pos < len(raw):
                while pos < len(raw) and raw[pos].isspace():
                    pos += 1
                if pos >= len(raw):
                    break
                obj, pos = decoder.raw_decode(raw, pos)
                for rs in obj.get("result", {}).get("resourceSpans", []):
                    for ss in rs.get("scopeSpans", []):          # a trace found for an earlier service: skip
                        ss["spans"] = [sp for sp in ss.get("spans", []) if sp["traceId"] not in trace_ids]
                        found.update(sp["traceId"] for sp in ss["spans"])
                    if any(ss["spans"] for ss in rs.get("scopeSpans", [])):
                        resource_spans.append(rs)
            trace_ids |= found
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump({"resourceSpans": resource_spans}, f, separators=(",", ":"))
    return len(trace_ids)


def summary(stats_csv: Path) -> dict:
    with stats_csv.open() as f:
        total = next(r for r in csv.DictReader(f) if r["Name"] == "Aggregated")
    n, fails = int(total["Request Count"]), int(total["Failure Count"])
    if n == 0:
        raise RuntimeError(f"{stats_csv.name}: no requests were measured (the computer was too busy to start the users)")
    return {"requests": n, "error_rate": fails / n if n else 1.0, "rps": float(total["Requests/s"]),
            "p95_ms": float(total["95%"] or 0)}


# ---------------------------------------------------------------- the two tests
def load_test(user_counts: list[int], steady: int, first: bool, folder: str = "load") -> None:
    out = RESULTS / folder
    out.mkdir(parents=True, exist_ok=True)
    runs = []
    for users in user_counts:
        reset_stack(first)
        first = False
        wait_for_quiet()
        log(f"{users} users: {steady} s measured")
        stats = DockerStats()
        stats.start()
        started = time.time()
        subprocess.run(locust(f"{folder}/u{users}", users, 10 + steady, "--reset-stats", "--only-summary"),
                       check=True, capture_output=True)
        ended = time.time()
        stats.save(out / f"u{users}_docker_stats.csv")
        traces = export_traces(started + 15, ended - 3, out / f"u{users}_traces.json.gz")
        s = summary(out / f"u{users}_stats.csv")
        runs.append({"users": users, "started": round(started, 1), "ended": round(ended, 1),
                     "traces_exported": traces,
                     "other_containers_cpu": background_cpu(stats.rows, started + 15, ended - 3), **s})
        log(f"  {s['rps']:.0f} req/s, {s['error_rate']:.1%} failed, p95 {s['p95_ms']:.0f} ms, {traces} traces, "
            f"other containers {runs[-1]['other_containers_cpu']} cores")
        for extra in ("_stats_history.csv", "_exceptions.csv"):
            (out / f"u{users}{extra}").unlink(missing_ok=True)       # not used: keeps the results small
        if s["error_rate"] > 0.5:
            log("  more than half of the requests failed: the system is overloaded, no higher user counts")
            break
    previous = {}
    if (out / "runs.json").exists():                                   # keep counts measured in earlier calls
        previous = {r["users"]: r for r in json.loads((out / "runs.json").read_text())["runs"]}
    previous.update({r["users"]: r for r in runs})
    (out / "runs.json").write_text(json.dumps({
        "locust_image": LOCUST_IMAGE, "locust_processes": LOCUST_PROCESSES, "steady_seconds": steady,
        "items": ITEMS, "workers": {k: int(v) for k, v in WORKERS.items()}, "runs": [previous[u] for u in sorted(previous)]}, indent=2))


def health(service: str) -> dict:
    code = "import json,urllib.request;print(urllib.request.urlopen('http://localhost:8000/health').read().decode())"
    return json.loads(subprocess.run(["docker", "exec", container(service), "python", "-c", code],
                                     capture_output=True, text=True, check=True).stdout)


def active_booking_copies() -> int:
    code = ("import sqlite3;print(sqlite3.connect('/data/equipment.db').execute("
            "\"SELECT COUNT(*) FROM booking_copy WHERE status='active'\").fetchone()[0])")
    return int(subprocess.run(["docker", "exec", container("equipment-service"), "python", "-c", code],
                              capture_output=True, text=True, check=True).stdout)


def running_users(history: Path) -> int:
    """Users running now, from the last line of Locust's history file."""
    lines = history.read_text().splitlines()
    return int(lines[-1].split(",")[1]) if len(lines) > 1 else 0


def resilience_test(users: int = 200, first: bool = True, phase: int = 60, folder: str = "resilience") -> None:
    out = RESULTS / folder
    out.mkdir(parents=True, exist_ok=True)
    reset_stack(first)
    plan = [(1, "stop", "equipment-service"), (2, "start", "equipment-service"),
            (3, "stop", "loan-service"), (4, "start", "loan-service"),
            (5, "stop", "rabbitmq"), (6, "start", "rabbitmq")]
    plan = [(n * phase, action, service) for n, action, service in plan]
    duration = 7 * phase
    wait_for_quiet()
    log(f"resilience: {users} users for {duration} s; stopping and starting one service at a time")
    stats = DockerStats()
    stats.start()
    proc = subprocess.Popen(locust(f"{folder}/r", users, duration + 20, "--csv-full-history", "--only-summary"),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_until(lambda: running_users(out / "r_stats_history.csv") >= users, "all Locust users to run")
    started = time.time()                         # the plan counts from here: every user is running
    events = []
    for at, action, service in plan:
        time.sleep(max(0, started + at - time.time()))
        t = time.time()
        compose(action, service)
        events.append({"time": round(t, 1), "done": round(time.time(), 1), "action": action, "service": service})
        log(f"  {action} {service}")
    proc.wait()
    stats.save(out / "docker_stats.csv")
    (out / "events.json").write_text(json.dumps({"users": users, "phase_seconds": phase, "events": events}, indent=2))

    # once everything is back: was anything lost or left behind?
    wait_until(lambda: health("loan-service")["outbox_pending"] == 0 and queue_depth() == 0,
               "the outbox and the queue to be empty", timeout=120)
    loans = http("GET", API + "/api/loans")[1]
    status, loan = http("POST", API + "/api/loans", {"equipment_id": 1, "borrower": "after the test",
                                                     "date_from": "2045-01-01", "date_to": "2045-01-02"})
    time.sleep(3)
    checks = {
        "loan_service_health": health("loan-service"),
        "equipment_service_health": health("equipment-service"),
        "queue_messages_left": queue_depth(),
        "active_loans_in_loan_service": len(loans),
        "active_bookings_in_equipment_service_copy": None,
        "new_loan_after_the_test": status,
        "new_loan_visible_in_search": loan["equipment_id"] not in
        [e["id"] for e in http("GET", API + "/api/equipment/search?from=2045-01-01&to=2045-01-02")[1]],
    }
    checks["active_bookings_in_equipment_service_copy"] = active_booking_copies()
    checks["copy_matches_loans"] = checks["active_bookings_in_equipment_service_copy"] == len(loans) + 1
    (out / "checks.json").write_text(json.dumps(checks, indent=2))
    (out / "r_stats_history.csv").rename(out / "history.csv")
    for name in ("r_exceptions.csv",):
        (out / name).unlink(missing_ok=True)
    log(f"  checks: {json.dumps(checks)}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--users", type=int, nargs="+", default=USERS)
    p.add_argument("--steady", type=int, default=60, help="seconds measured per user count")
    p.add_argument("--skip-resilience", action="store_true")
    p.add_argument("--only-resilience", action="store_true")
    p.add_argument("--phase", type=int, default=60, help="resilience: seconds per phase (7 phases)")
    p.add_argument("--busy-ok", action="store_true", help="measure even while other containers are busy")
    p.add_argument("--quiet-cores", type=float, default=0.5,
                   help="measure only while other containers use fewer CPU cores than this (default 0.5)")
    p.add_argument("--keep", action="store_true", help="keep the lending-perf stack running at the end")
    p.add_argument("--out", default="load", help="load test: folder under perf/results/ (default: load)")
    p.add_argument("--resilience-out", default="resilience",
                   help="resilience test: folder under perf/results/ (default: resilience)")
    args = p.parse_args()
    global WAIT_FOR_QUIET, QUIET_CORES
    WAIT_FOR_QUIET, QUIET_CORES = not args.busy_ok, args.quiet_cores
    subprocess.run(["docker", "pull", "-q", LOCUST_IMAGE], check=True, capture_output=True)
    first = True
    try:
        if not args.only_resilience:
            load_test(args.users, args.steady, first, args.out)
            first = False
        if not args.skip_resilience:
            resilience_test(first=first, phase=args.phase, folder=args.resilience_out)
    finally:
        if not args.keep:
            compose("down", "-v", "--remove-orphans", check=False)
    log("done: results in perf/results/; charts: jupyter nbconvert --execute --to notebook --inplace "
        "perf/analysis.ipynb")


if __name__ == "__main__":
    sys.exit(main())
