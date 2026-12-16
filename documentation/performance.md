# Performance and final quality assessment (checkpoint 8)

**In short**

| Question | Answer |
|---|---|
| How many users can the application handle? | **750 concurrent users** with 95 % of the requests answered within 1 s and no more than 1 % failed (about 560 requests/s). The original version managed **300**. Beyond 750 users nothing breaks: throughput stays at about 560 requests/s up to 2,000 users, with fewer than 0.1 % failed requests, but the answers get slower. |
| What limits it? | Now: the **equipment-service**, one Python process at full CPU (about 1.4 cores). Before the fixes: the **loan-service's database locks**. |
| Observability: can we follow a click? | **Yes.** 94–100 % of the sampled traces are complete. A new loan is one trace through the gateway, both services and RabbitMQ, and the traces located both bottlenecks. |
| Resilience: one service stopped? | **The rest keeps working, and everything recovers after the restart.** Nothing is lost, and the copy matches the loans exactly. |
| Pushed further after the submission (section 6) | **3,000 concurrent users** within the same target (about 2,800 requests/s), up to **5,000 users with under 0.1 % failed**, and at most **about 5,200 successful requests/s** (at 7,500 users). Five more bottlenecks were fixed, starting with several worker processes per service. The limit now: the loan-service's SQLite database, which takes one write at a time. |
| Modularity | **Good.** Each service has its own code, image, tests and database. They meet in only two places: one direct call each way, and the loan events with their contract. Both fixes stayed inside the service that needed them. |

Everything below comes from the notebook [`perf/analysis.ipynb`](../perf/analysis.ipynb), which draws every chart and table from
the raw results in [`perf/results/`](../perf/results/). The workload and the runner live in [`perf/`](../perf/).

## 1. How it was measured

[`perf/locustfile.py`](../perf/locustfile.py) defines one simulated user of the web page. It repeats the same
mix of requests with 0.5–1.5 s of think time, so each user sends about one request per second:

| weight | request | answered by |
|---|---|---|
| 4 | `GET /api/equipment` | equipment-service |
| 2 | `GET /api/equipment/search` | equipment-service (from its copy of the booked dates) |
| 3 | `GET /api/loans` | loan-service |
| 1 | `POST /api/loans`, then `POST /api/loans/{id}/cancel` | loan-service, with a direct call to the equipment-service; the events go through RabbitMQ to the equipment-service |

[`perf/run_load_test.py`](../perf/run_load_test.py) runs the whole measurement with one command:

* It starts a separate copy of the system (Compose project `lending-perf`, other ports, its own volumes), so the
  normal stack and its data are not touched. Locust runs in a container on the same Docker network and sends every
  request to the gateway, like the web page does.
* For each user count it starts from the same state: empty databases, 20 items, an empty queue and a fresh Jaeger.
  All users start within 10 s; then Locust resets its statistics and measures for **60 s**.
* A request **fails** on an error status, a connection error, or no answer within **10 s** (a user gives up).
  A 409 is the no-overlap rule answering correctly, so it counts as a success.
* During the run it samples `docker stats` (CPU and memory of every container) every 2 s. Afterwards it exports a
  sample of up to 650 traces from Jaeger: 10 windows over the minute, and in each the newest traces of each service.
* **Target** ("the system handles it"): **95 % of the requests answered within 1 s, and at most 1 % failed**.

The computer: Docker Desktop with 24 cores and 23 GiB of memory. A step started only while other containers used
less than 1.5 cores; their CPU during each step is recorded next to its results.

```bash
python perf/run_load_test.py          # about 30 minutes; writes perf/results/
pip install -r perf/requirements.txt
jupyter nbconvert --to notebook --execute --inplace perf/analysis.ipynb
```

CI runs a short version on every push: 20 users for 30 s against the stack started by Docker Compose; a single
failed request fails the job ([ci.md](ci.md)).

**Users tested.** Before the fixes: 10, 20, 50, 100, 200, 300, 500, 750, 1,000, 1,500 and 2,000 (stopped there:
91 % failed). With the database fix only: the same plus **3,000 and 5,000**. Final system: 10 to 2,000; it was
stopped there on purpose, because its throughput had been flat at about 560 requests/s since 750 users.
Resilience: 200 users for 7 minutes.

## 2. Results: three measurements, two bottlenecks fixed

Each cell: successful requests per second / 95th percentile response time / failed requests.
**Bold** = within the target.

| users | before the fixes | database fix only | final system |
|---:|---|---|---|
| 10 | **11 / 47 ms / 0.0 %** | **11 / 85 ms / 0.0 %** | **11 / 15 ms / 0.0 %** |
| 20 | **21 / 52 ms / 0.0 %** | **22 / 19 ms / 0.0 %** | **22 / 14 ms / 0.0 %** |
| 50 | **53 / 17 ms / 0.0 %** | **55 / 13 ms / 0.0 %** | **55 / 18 ms / 0.0 %** |
| 100 | **105 / 20 ms / 0.0 %** | **109 / 43 ms / 0.0 %** | **108 / 35 ms / 0.0 %** |
| 200 | **204 / 81 ms / 0.0 %** | **219 / 29 ms / 0.0 %** | 172 / 1,700 ms / 0.1 % ¹ |
| 300 | **265 / 1,000 ms / 0.0 %** | **324 / 47 ms / 0.0 %** | **301 / 120 ms / 0.0 %** |
| 500 | 335 / 1,800 ms / 0.0 % | **524 / 130 ms / 0.0 %** | **515 / 180 ms / 0.0 %** |
| 750 | 344 / 3,600 ms / 0.0 % | **589 / 750 ms / 0.0 %** | **562 / 820 ms / 0.0 %** |
| 1,000 | 375 / 5,800 ms / 0.1 % | 591 / 1,500 ms / 0.0 % | 562 / 1,700 ms / 0.0 % |
| 1,500 | 197 / 10,000 ms / 32.7 % | 591 / 3,100 ms / 0.0 % | 566 / 3,300 ms / 0.1 % |
| 2,000 | 18 / 10,000 ms / 90.8 % | 585 / 4,800 ms / 0.0 % | 555 / 5,100 ms / 0.1 % |
| 3,000 | – | 564 / 10,000 ms / 6.2 % | – |
| 5,000 | – | 349 / 10,000 ms / 39.5 % | – |

¹ Disturbed: the normal stack was rebuilt and started on the same computer during this step (an image build is not a
container, so the "other containers" column does not show it). The two other measurements show the real value at 200 users.

![Response time vs. load](../perf/results/charts/response-time-vs-load.png)

![Throughput and errors vs. load](../perf/results/charts/throughput-errors-vs-load.png)

### Bottleneck 1: the loan-service's database (fixed)

Before the fixes, from 500 users on, every loan-service request got slow; at 1,500 users all of them timed out, while
the equipment-service still answered in 2 ms (median). The loan-service never used more than about 1.7 CPU cores,
so it was not short of CPU: its requests queued for the **SQLite lock**.

* The database used SQLite's default rollback journal: while one request writes, **no other request can even read**.
* The outbox publisher marked every sent event in **its own commit**: one more fsync and one more exclusive lock per
  event, competing with the API.
* The same lock caused a resilience problem. After the RabbitMQ outage, about 1,700 waiting events were sent one commit
  at a time. For about 3.5 minutes this blocked the API: the loan-service logged 98 requests that ended with "database
  is locked" (most had already timed out for the user), and 7.7 % of new loans failed after the last restart.

**Fix 1** (`services/*/db.py`, `loan_service/events.py`):
* both databases use the **write-ahead log**, so reads never wait for a write;
* the publisher marks a batch of up to 100 sent events in **one commit**;
* an index finds the unsent events, and the cleanup of old events runs once an hour instead of after every batch.

Result: capacity from **300 to 750 users**, peak throughput from 375 to about 590 requests/s. After the RabbitMQ
outage, no request failed.

### Bottleneck 2: a slow service took the other one down (fixed)

With fix 1 the equipment-service became the bottleneck. From 750 users on it uses about 1.4 cores (one Python
process; it cannot use more for Python code) and its requests queue. At **5,000 users the loan-service failed as
well: 99 % of `GET /api/loans` failed, although the loan-service was almost idle.**

* Every new loan asks the equipment-service directly whether the item exists, with a timeout of 3 s and one retry.
* While waiting, each such request holds one of the **40 threads** that run the loan-service's endpoints. With a slow
  equipment-service all 40 were waiting, so even `GET /api/loans`, which does not need the equipment-service, got no
  thread.
* A probe during a repeat of that run confirmed it. The loan-service's event loop answered in 5 ms, but every endpoint
  that needs a thread timed out after 15 s.

**Fix 2** (`equipment_client.py`, `loan_client.py`): a **bulkhead**. At most 10 requests wait for the other service at
the same time, and any further one gets a 503 at once, without taking a thread. In the final measurement at 2,000 users
`GET /api/loans` answers in 8 ms (95th percentile). The only failures are 9–20 new loans per minute that get an
immediate 503 while the equipment-service is overloaded: 0.6 % of the new loans, 0.06 % of all requests.

### What limits the final system

![Service time breakdown vs. load](../perf/results/charts/service-time-breakdown.png)

The breakdown adds up, for each service, the time of its own spans without their children, weighted by the request
mix. Up to 500 users the loan-service has the largest share: its writes are the slowest work, but only a few
milliseconds per request. **From 750 users on, the equipment-service increasingly dominates: 93 % at 750 users and
98–99 % from 1,000 users on.** The time a request waits until a busy service reads it counts for that service.

![CPU and memory vs. load](../perf/results/charts/cpu-memory-vs-load.png)

CPU confirms it. The equipment-service reaches about 1.4 cores at 750 users and stays there, the limit of one Python
process. All other containers stay below 0.5 cores, and memory stays below 200 MiB per container.

**Next steps** (the first was done after the submission, section 6):
* Run the equipment-service with several worker processes (`uvicorn --workers N`). The write-ahead log allows several
  processes on one SQLite file, and the event consumer may run once per process, because events are idempotent.
* Or cache the equipment list, which changes rarely.

**A third, smaller limit: the copy of the booked dates lags under load.** Up to 100 users, the equipment-service
updates its copy 9–28 ms after a loan was answered (median). From 300 users on, it lags by 3.6–26 s. Its one consumer handles one
event at a time, with a commit each (13–20 ms), so at about 100 loan events per second the queue grows.
* **Effect:** for that time the search can offer an item that was just loaned.
* **Why it is not a correctness problem:** the loan-service checks the no-overlap rule on its own data, so such a loan
  is refused with 409.
* **Remedy:** acknowledge the events in batches, with one commit per batch.

## 3. Observability: can we understand where a click goes?

Yes. Every request through the gateway is one Jaeger trace ([tracing.md](tracing.md)). The response carries the
trace id (`X-Trace-ID`), and the logs carry the request id that is also inside the events.

* **Complete under load.** Of the sampled traces, 100 % are complete up to 100 users, and 94–98 % from 200 to 2,000
  users: every span is there and no parent is missing. The few incomplete ones are requests that were still running
  when the sample was taken.
* **A new loan, end to end** (10 users), as the notebook prints it:

  ```
  gateway            server   POST /api/loans                          +  0.0 ms   40.0 ms
      loan-service       server   POST /loans                          +  1.3 ms   39.3 ms
          loan-service       client   GET equipment-service /equipment/{id}   +  1.8 ms    1.8 ms
              equipment-service  server   GET /equipment/{eid}         +  2.4 ms    1.1 ms
          loan-service       producer loan.created publish             + 40.9 ms    0.9 ms
              equipment-service  consumer loan.created process         + 41.8 ms    5.7 ms
  ```
* **It found the problems.** Locust showed *which* requests got slow, `docker stats` showed *whether* a service was
  short of CPU, and the traces showed *where* the time went. That included the time a request waited in front of a busy
  service before its span started. The same traces measure how long a loan event takes to reach the search (section 2).
* **Limits:** there are no metrics dashboards (Prometheus/Grafana) and no alerting. Jaeger keeps traces in memory only,
  so the analysis exports the samples it needs (`perf/results/*/u<N>_traces.json.gz`, which the Jaeger UI can open).

## 4. Resilience: shut down one service; does the rest work, and does it come back?

`run_load_test.py` ran 200 users for 7 minutes and stopped one container at a time for one minute
(`docker compose stop`, then `start`).

![Resilience under load](../perf/results/charts/resilience.png)

| | Equipment requests | `GET /api/loans` | New loans | After the restart |
|---|---|---|---|---|
| **equipment-service stopped** | fail (503) | **keep working (0 % failed)** | 503: the item cannot be checked, nothing is saved | works at once; waiting loan events are delivered |
| **loan-service stopped** | **keep working (0 % failed)**; the search uses the equipment-service's copy | fail (503) | fail (503) | works at once |
| **RabbitMQ stopped** | **keep working** | **keep working** | **keep working (0 % failed)**: events wait in the outbox | the outbox is sent, the copy catches up |

After everything was running again, the runner checked:
* the outbox and the queue are empty: nothing is lost;
* the equipment-service's copy has exactly the active loans of the loan-service;
* a new loan gets 201, and the search no longer offers its item.

No request failed after the last restart. Before fix 1, 7.7 % of new loans failed there because of the database lock
(section 2).

This test ran with fix 1. The bulkhead of fix 2 changes what happens when a service is *slow*. A *stopped* service
answers "host not found" at once, so the bulkhead does not take part. Its own test is the 5,000-user case of section 2,
plus a unit test in each service.

**Open points:**
* A direct call to a stopped service waits about 4 s before its 503, because Docker's DNS needs that long to report
  that the container is gone ([architecture.md](architecture.md)).
* A *slow* service is now contained by the bulkhead, but not detected: there is no circuit breaker that stops calling
  it for a while.

## 5. Modularity

Measured from the source code (notebook section 7):

| | equipment-service | loan-service |
|---|---|---|
| lines of code / of tests / tests | 625 / 285 / 17 | 737 / 356 / 28 |
| own Dockerfile, dependencies, database | yes, `equipment.db` | yes, `loans.db` |
| imports the other service's code / opens its database | no / no | no / no |
| direct HTTP calls to the other service | 1 (may the item be removed?) | 1 (does the item exist?) |
| events | consumes `loan.*` (1 binding) | publishes 4 types (`loan.created/changed/cancelled/deleted`) |

* **Separate.** Each service is built, tested and started on its own (CI tests each in its own folder with the other one
  stubbed). They share no code and no database.
* **Small, explicit contracts.** They meet in only two places: the two direct calls (OpenAPI files in `documentation/`)
  and the loan events (AsyncAPI contract, checked by a system test).
* **The measurement confirms it.** Both fixes stayed inside the service that needed them: the database fix in each
  service's `db.py` and the loan-service's outbox, the bulkhead in each service's client for the other. Nothing changed
  in the public API, the event contract or the gateway.
* **Coupling that remains:**
  * creating a loan needs the equipment-service (a deliberate choice: the answer must be current);
  * the search depends on the loan events for its copy, so it lags when the events lag (section 2).

(The numbers are from the current code, including the changes of section 6; as submitted, the services had 590 and
659 lines of code and 17 and 26 tests. The changes of section 6 also stayed inside each service and the gateway.)

## 6. After the submission: pushing to the most users

After the submission the system was pushed further with the same workload, runner and target: measure, find what
limits, fix it, measure again. The tools that found each limit: CPU per container (`docker stats`), the stacks of the
busy Python processes ([py-spy](https://github.com/benfred/py-spy) attached to a running worker), and the gateway's
error log.

| # | What limited | Change | Where |
|---|---|---|---|
| 1 | One Python process per service uses at most about one core | **Several worker processes per service** (`WEB_CONCURRENCY`, set by `EQUIPMENT_WORKERS` / `LOAN_WORKERS`). Only one loan-service process sends the outbox's events (it holds a file lock; the others stand by and one takes over if it ends). The processes set up the database file one at a time (all at once got "database is locked") | `docker-compose.yml`, `loan_service/events.py`, `*/db.py` |
| 2 | The gateway opened a new connection for every request; above about 470 requests/s per service it ran out of local ports (`connect() failed (99: Address not available)`) and answered 503 | The gateway **keeps its connections to the services open** (upstream keepalive) and opens a new one after every 100 requests, so the load spreads over all worker processes | `gateway/default.conf` |
| 3 | Listing the loans and checking for overlaps read the whole `loan` table, which keeps every loan ever made | Two **indexes** (active loans; loans per item) | `loan_service/db.py` |
| 4 | Lists were slow when many threads ran: Python's `sqlite3` gives up and takes back the interpreter lock (GIL) for every row. A list of 1,400 loans took seconds, and the waiting threads used 130 % CPU per process without progress | SQLite builds the **whole JSON list as one value** (`json_group_array`), one row for Python to read | `GET /loans`, `GET /equipment`, `GET /equipment/search` |
| 5 | Writes queued: SQLite has one write lock, and a writer that finds it taken sleeps and polls (up to 100 ms per try), so the lock stood unused between the waiting threads | **One writer at a time per process** (a Python lock that wakes the next writer at once), and `synchronous=NORMAL` (with the write-ahead log the disk is synced at checkpoints, not at every commit) | `*/db.py` |
| 6 | From 7,500 users on, Locust itself ran out of local ports | A wider port range for the Locust container | `perf/run_load_test.py` |

**Tried and dropped** (measured worse): a file lock that lets one *process* at a time write (the process holding it
waited for its own interpreter lock while all others waited for it); 12 instead of 40 threads per process; 12
equipment-service processes (unsteady: more processes reading while the event consumers write). The best split on this
computer was **6 equipment-service and 12 loan-service processes**, the default of `run_load_test.py`; the normal
`docker compose up` starts 2 of each (18 processes take about 1.5 GiB of memory).

**Result** ([`perf/results/load-scaled/`](../perf/results/load-scaled/), notebook section 8). Each cell: successful
requests per second / 95th percentile / failed. **Bold** = within the target.

| users | as submitted | scaled out |
|---:|---|---|
| 1,000 | 562 / 1,700 ms / 0.0 % | **1,077 / 44 ms / 0.0 %** |
| 2,000 | 555 / 5,100 ms / 0.1 % | **2,049 / 180 ms / 0.0 %** |
| 3,000 | – | **2,816 / 770 ms / 0.0 %** |
| 4,000 | – | 3,031 / 2,100 ms / 0.0 % |
| 5,000 | – | 3,052 / 3,800 ms / 0.1 % |
| 7,500 | – | 5,178 / 680 ms / 7.4 % |
| 10,000 | – | 5,011 / 1,500 ms / 9.0 % |

![Scaled out vs. as submitted](../perf/results/charts/scaled-vs-submitted.png)

* **Capacity: 3,000 users** (4 times the 750 as submitted), with 2,816 successful requests/s.
* **Up to 5,000 users nothing breaks** (at most 0.1 % failed), but the answers get slower. The limit is the
  **loan-service's database**: SQLite takes one write at a time, and the system reaches about 500 writes per second
  (new loans and cancellations). At 5,000 users a new loan takes 8 s (95th percentile), while the equipment requests
  still answer within 65 ms.
* **From 7,500 users on, the equipment-service is at its limit** too (about 8 cores for its 6 processes). Its answers
  to the loan-service's checks get slower, and the **bulkhead** refuses new loans at once with 503: these are all of
  the 7–9 % failed requests. Because fewer loans are written, everything else gets faster again (95th percentile 0.7 s
  at 7,500 users), and the system serves its most requests: **about 5,200 per second**. It sheds the expensive
  operation instead of falling over.
* **Resilience is unchanged** ([`perf/results/resilience-scaled/`](../perf/results/resilience-scaled/), 200 users).
  While one container is stopped, the requests that do not need it keep working (0 % failed). After the restart all
  checks pass: the outbox and the queue are empty, the copy matches the loans, and a new loan gets 201. Starting 6 or 12
  processes takes a few seconds longer than one: failures end about 19–21 s after the start instead of 15–18 s.
* **Observability** still works: 94–100 % of the sampled traces are complete up to 7,500 users. At 10,000 users
  only 36 % are: spans get lost under that load (not investigated further).

**How far this goes.** The limit is SQLite: one database file, one writer at a time. Going further needs a database
server (for example PostgreSQL), which would also let each service run as several containers. The numbers depend on
the computer (Docker Desktop on Windows, 24 cores for Docker) and vary more from run to run than at lower load. The
table is one run of the final configuration, with every step started while the computer was otherwise quiet.

**Users tested after the submission:** 1,000, 2,000, 3,000, 4,000, 5,000, 7,500 and 10,000, plus trial runs of the
intermediate versions (not kept).

## 7. Files

| File | What |
|---|---|
| [`perf/locustfile.py`](../perf/locustfile.py) | the workload |
| [`perf/run_load_test.py`](../perf/run_load_test.py) | the whole measurement (load test for every user count, resilience test) |
| [`perf/analysis.ipynb`](../perf/analysis.ipynb) | all charts and tables, from the raw results |
| [`perf/results/load/`](../perf/results/load/), [`load-wal/`](../perf/results/load-wal/), [`load-baseline/`](../perf/results/load-baseline/) | per user count: Locust statistics and failures, `docker stats` samples, Jaeger traces; `runs.json` |
| [`perf/results/resilience/`](../perf/results/resilience/), [`resilience-baseline/`](../perf/results/resilience-baseline/) | Locust's per-second history, the stop/start times, the checks afterwards |
| [`perf/results/load-scaled/`](../perf/results/load-scaled/), [`resilience-scaled/`](../perf/results/resilience-scaled/) | the same tests after the submission, scaled out (section 6) |
| [`perf/results/charts/`](../perf/results/charts/) | the charts shown here |
