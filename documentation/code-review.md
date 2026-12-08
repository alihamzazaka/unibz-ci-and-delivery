# Checkpoint 6 – Code review of the microservice system

Review of the Equipment Lending system against the questions on the *Code Review* slides.
For each point: what the code does (with the file and line as evidence), and what follows from it.
Questions 1, 2, 3 and 5 were the focus of this checkpoint; the review led to the changes listed
below, and the code now meets them. Questions 4, 6, 7 and 8 are answered more briefly at the end.

**How the review was done:** reading both services line by line, running all tests (each service on
its own, both together, and against a real RabbitMQ), and stopping each container of a running
Docker Compose stack to see what happens to the others.

## Summary: what the review found and what was changed

| # | Finding in the checkpoint 5 code | Consequence | Change in checkpoint 6 |
|---|---|---|---|
| 1, 5 | Both services were modules of one Python package `app/`, sharing `common.py`, `db.py` and `messaging.py`, built by **one** `Dockerfile` into **one** image; Compose started the same image twice with a different command | Not separate services: a change to the shared code or a dependency rebuilt and redeployed both; neither could be tested without the other's code | Two separate projects, [`services/equipment-service/`](../services/equipment-service/) and [`services/loan-service/`](../services/loan-service/), each with its own code, `Dockerfile`, `requirements.txt`, tests and image. No shared code |
| 2 | **Everything** went through RabbitMQ, including equipment changes, which are rare. The loan-service kept a copy of the catalogue (`equipment_copy`) to check that an item exists | A loan for an item added a moment ago could get 404 until the event arrived; removing an item was decided on a copy of the loans that could be a few ms old, so a loan created in that moment needed a clean-up afterwards | **RabbitMQ for frequent changes** (loans) only. **Direct HTTP calls for rare ones**: does the item exist (new loan), may the item be removed |
| 2 | (found while testing the new calls) The gateway replaced every 5xx answer of a service with its own generic text | The user saw "Service temporarily unavailable" instead of *which* service was down and that nothing was changed | The gateway now only answers for services it cannot reach; a service's own error passes through |
| 2 | (found while testing the new calls) A stopped container was asked twice; Docker's DNS needs about 4 s to say the name is unknown | The user waited 8 s for the 503 | No retry when the host name does not resolve: 503 after 4 s |
| 3 | Each service had its own database since checkpoint 5, but the loan-service stored a copy of data it does not own (equipment names) | Two copies of the catalogue to keep in sync | The loan-service stores only loans (and its outbox); it asks the owner of the equipment data when it needs it |

## 1. Service boundaries

**What each service does**

| Service | Responsibility | Evidence |
|---|---|---|
| equipment-service | The catalogue of items (add, update, remove, list) and the availability search | [`equipment_service/main.py`](../services/equipment-service/equipment_service/main.py#L1-L10), endpoints at lines 109–185 |
| loan-service | Loans (create, change, cancel) and the rule that two active loans of one item may not overlap | [`loan_service/main.py`](../services/loan-service/loan_service/main.py#L1-L11), the rule in `_check_no_overlap` at [line 124](../services/loan-service/loan_service/main.py#L124) |
| gateway | Routing only, no business logic | [`gateway/default.conf`](../gateway/default.conf#L44-L79) |

**Duplicated or awkwardly split responsibilities**

* The overlap rule exists **once**, in the loan-service, and runs on its own data inside one
  transaction ([main.py:167-173](../services/loan-service/loan_service/main.py#L167-L173)).
  *Consequence:* two concurrent requests for the same dates cannot both succeed.
* The availability search is the one place where the two services' data meet: it needs the
  catalogue (equipment-service) and the booked dates (loan-service). It lives in the
  equipment-service, which keeps a **read-only copy of the booked dates** (`booking_copy`),
  filled from loan events ([loan_events.py:33-42](../services/equipment-service/equipment_service/loan_events.py#L33-L42)).
  It does not decide anything about loans. *Consequence:* the search works even when the
  loan-service is down; the price is that it can be a few milliseconds behind (see 2).
* Removing an item affects both services (its loan history must go too). This is split
  deliberately: the equipment-service decides when the item is removed, the loan-service decides
  whether its loans allow it ([main.py:210-224](../services/loan-service/loan_service/main.py#L210-L224)).
  Each service changes only its own data.
* Before this review the split was only logical: both services were modules of one package and
  imported shared helpers. Now there is no shared code, and
  [`tests/test_project.py`](../tests/test_project.py) fails if a service imports the other's
  package or names the other's database file.

## 2. Communication

**How the services communicate**

| Interaction | Frequency | Mechanism | Evidence |
|---|---|---|---|
| Loan created / changed / cancelled / deleted → equipment-service updates `booking_copy` | frequent (every loan action) | **RabbitMQ**, asynchronous, topic exchange `lending.events`, queue `equipment-service.events` bound to `loan.*` | publisher [events.py:56-110](../services/loan-service/loan_service/events.py#L56-L110), consumer [loan_events.py:45-100](../services/equipment-service/equipment_service/loan_events.py#L45-L100) |
| New loan: does item *N* exist? | rare change (catalogue) | **direct HTTP** `GET /equipment/{id}` | [equipment_client.py:38-56](../services/loan-service/loan_service/equipment_client.py#L38-L56), called at [main.py:161](../services/loan-service/loan_service/main.py#L161) |
| Remove item *N*: has it active or upcoming loans? | rare | **direct HTTP** `DELETE /internal/equipment/{id}/loans` | [loan_client.py:45-63](../services/equipment-service/equipment_service/loan_client.py#L45-L63), called at [main.py:177](../services/equipment-service/equipment_service/main.py#L177) |

Why this split: loans change all the time, and the search needs them all; a local copy kept up to
date by events avoids a call to the loan-service on every search. The catalogue changes rarely,
and the two questions about it need an **exact** answer at that moment, so a direct call is
simpler and more correct than a copy plus events.

**What happens on a timeout or when the other service is unavailable**

* *Direct calls:* 1 s to connect, 3 s for the answer
  ([equipment_client.py:20](../services/loan-service/loan_service/equipment_client.py#L20),
  [loan_client.py:23](../services/equipment-service/equipment_service/loan_client.py#L23)).
  Both calls are idempotent, so after a network error, a timeout or a 5xx they are tried
  **once more**; not when the host name does not resolve (stopped container,
  [loan_client.py:52-62](../services/equipment-service/equipment_service/loan_client.py#L52-L62)).
  Then the caller answers **503 and changes nothing**:
  "The equipment service is unavailable, so equipment 3 cannot be checked. The loan was not
  created; try again later." The call is made *before* the database transaction
  ([main.py:159](../services/loan-service/loan_service/main.py#L159)), so no lock is held while
  waiting. *Consequence:* the worst case is a clear refusal after at most about 8 s, never a
  half-done change; every other endpoint keeps working.
* *Events:* the loan and its event are written in **one transaction** (transactional outbox,
  [main.py:136-138](../services/loan-service/loan_service/main.py#L136-L138), [events.py:33](../services/loan-service/loan_service/events.py#L33)).
  A worker sends the event with publisher confirms and `mandatory=True` and marks it as sent only
  when RabbitMQ has it ([events.py:88-104](../services/loan-service/loan_service/events.py#L88-L104)).
  The consumer acknowledges only after `booking_copy` was committed, and the update is ignored
  if its version is not newer ([loan_events.py:41-42](../services/equipment-service/equipment_service/loan_events.py#L41-L42)).
  *Consequence:* if RabbitMQ or the equipment-service is down, loans can still be created; the
  events wait (in the outbox or in the queue) and are delivered when it is back. Duplicates and
  late events do no harm.
* *What a user sees* (measured on the running stack):

  | Stopped | Still works | 503 with an explanation, nothing changed |
  |---|---|---|
  | loan-service | equipment list/add/update, search | removing an item (after 4 s) |
  | equipment-service | loan list, change, cancel | creating a loan (after 3 s) |
  | rabbitmq | everything | – (the search is up to date again once it is back) |

**Remaining issues found**

* *A loan created while its item is being removed.* `create_loan` checks that the item exists,
  then saves the loan; `remove_equipment` asks the loan-service, then deletes the item. If both
  happen within the same few milliseconds, the loan can be saved after the loan-service said "no
  loans". *Consequence:* a loan for an item that no longer exists (it blocks nothing; very
  unlikely, as both actions are rare). A fix is proposed in point 8.
* *A temporary database error in the consumer* (e.g. a locked file) sends the event to the
  dead-letter queue instead of retrying it ([loan_events.py:96-98](../services/equipment-service/equipment_service/loan_events.py#L96-L98)).
  *Consequence:* the search may show that loan's item as free until the loan changes again. The
  overlap rule is not affected (it is checked by the loan-service on its own data), so a user who
  tries to book it gets 409.

## 3. Data ownership

| Data | Owner | Stored in | Who else has it |
|---|---|---|---|
| Equipment (id, name, description) | equipment-service | `equipment.db`, table `equipment`, volume `equipment-data` | nobody; the loan-service asks for it by HTTP |
| Loans (id, item, borrower, dates, status, version) | loan-service | `loans.db`, table `loan`, volume `loan-data` | the equipment-service has a read-only copy of the dates and status (`booking_copy`) for the search |
| Events not yet sent | loan-service | `loans.db`, table `outbox` | – |

Evidence:

* Each service opens only its own file: [equipment db.py:63](../services/equipment-service/equipment_service/db.py#L63)
  `equipment.db`, [loan db.py:69](../services/loan-service/loan_service/db.py#L69) `loans.db`.
* Each volume is mounted into **one** container only ([docker-compose.yml:46-57](../docker-compose.yml#L46-L57)).
  The loan-service's container cannot reach `equipment.db` even by mistake.
* `loan.equipment_id` refers to the other service's data, so there is no foreign key
  ([loan db.py:17](../services/loan-service/loan_service/db.py#L17)); the reference is checked by
  the direct call when the loan is created.
* Tests: [`tests/test_system.py`](../tests/test_system.py) `test_each_service_has_its_own_database`
  checks that each file holds only its own tables; [`tests/test_project.py`](../tests/test_project.py)
  checks that neither code base names the other's file.

*Consequence:* each service can change its schema or move to another database without the other
noticing; the only things the other side relies on are the HTTP API and the event format.
The copy in the equipment-service is never written by its own API, only by events from the owner,
so there is exactly one place where a loan can be changed.

## 5. Independence

**Can a service be built, tested and deployed without changing the others? Yes.**

| | equipment-service | loan-service |
|---|---|---|
| Code | `services/equipment-service/equipment_service/` | `services/loan-service/loan_service/` |
| Dockerfile / image | own [`Dockerfile`](../services/equipment-service/Dockerfile) → `equipment-lending-equipment-service` | own [`Dockerfile`](../services/loan-service/Dockerfile) → `equipment-lending-loan-service` |
| Dependencies | own [`requirements.txt`](../services/equipment-service/requirements.txt) | own [`requirements.txt`](../services/loan-service/requirements.txt) |
| Tests | 11, the loan-service replaced by a stub | 16, the equipment-service replaced by a stub |
| CI | own job `test:service: [equipment-service]`, own image job | own job `test:service: [loan-service]`, own image job |

Evidence:

* Each image contains only its own package (checked in the running image: `/srv` holds only
  `equipment_service` or only `loan_service`; [Dockerfile:29](../services/loan-service/Dockerfile#L29)).
* Each service's tests run inside its folder with only its own dependencies
  (`cd services/loan-service && pip install -r requirements.txt pytest && pytest`), in CI too
  ([ci/build-test.yml](../ci/build-test.yml), job `test:service`).
* The services do not wait for each other at start-up (no `depends_on` between them in
  [docker-compose.yml](../docker-compose.yml)); a service starts and runs while the other is down.
  One service can be redeployed alone: `docker compose up -d --build loan-service`.

**Dependencies that still make it harder**

* *The contracts between them*: the public `GET /equipment/{id}`, the internal
  `DELETE /internal/equipment/{id}/loans`, and the format of the `loan.*` events (fields `id`,
  `equipment_id`, `date_from`, `date_to`, `status`, `version`). Adding a field is safe (the consumer
  ignores fields it does not use); renaming or removing one needs both services to change, in the
  right order.
* *RabbitMQ*: the exchange and queue names are agreed in both code bases
  ([events.py](../services/loan-service/loan_service/events.py), [loan_events.py:24-28](../services/equipment-service/equipment_service/loan_events.py#L24-L28)).
  Compose starts the services only after RabbitMQ is healthy; the code itself does not need it to
  start (it reconnects with back-off).
* *The gateway* lists each service's URL prefix. A new endpoint under `/api/equipment` or
  `/api/loans` needs no change there; a new resource does.

## 4. API contracts (brief)

Each service publishes its own OpenAPI 3.1 file ([openapi-equipment.json](openapi-equipment.json),
[openapi-loans.json](openapi-loans.json)), with examples and every error response; a test fails if
a file is out of date. All errors have the same shape `{"detail": "..."}` with 404, 409, 422 and
now 503. *Gap:* the internal endpoint and the event format are documented only in docstrings and
[architecture.md](architecture.md), not in a machine-readable contract (e.g. AsyncAPI), so a
breaking change there is not caught automatically.

## 6. Testing (brief)

Tested interactions: the direct calls in both directions, including unknown item, active loans,
timeout retried once, service down, stopped container not asked twice, and the request id passed
on; event delivery, duplicates and old versions; the outbox while the broker is down; both
services together in-process ([`tests/test_system.py`](../tests/test_system.py)); a real RabbitMQ
([`tests/test_rabbitmq.py`](../tests/test_rabbitmq.py)); and the whole stack through the gateway
([`ci/smoke-test.sh`](../ci/smoke-test.sh)). *Missing:* the remove-while-creating race from point 2,
and a temporary database error in the consumer.

## 7. Observability (brief)

The gateway gives every request an `X-Request-ID`; it is returned to the client, passed on in the
direct calls, and written in the warning when a call fails, e.g.
`loan-service call failed (host not found), attempt 1, request 5d287c30…`. Every answer carries
`X-Service` (which container answered), and `/health` shows the broker connection and the number
of unsent events (`outbox_pending`). *Gap:* the request id is not put into the events, so a loan
event that ends in the dead-letter queue cannot be linked back to the request that caused it.

## 8. Improvement (recommended change)

**Close the remove-while-creating window in the loan-service.** In `release_equipment`, record the
removed item's id in a small table `removed_equipment` in `loans.db`, in the same transaction; in
`create_loan`, refuse with 404 if the id is in that table, also inside the transaction. Both
transactions use `BEGIN IMMEDIATE` on the same file, so one always sees the other: either the loan
is saved first and the removal gets 409, or the removal is first and the loan gets 404. This solves
the only case found in which the two services' data can disagree permanently, without adding a call
or a lock across services. (Ids are never reused – `AUTOINCREMENT` – so the table cannot block a
new item.)
