# Continuous Integration (Checkpoint 4)

The same checks also exist as GitHub Actions workflows in
[`.github/workflows/`](../.github/workflows/) (`build-test.yml`, `quality.yml`)
for a GitHub mirror of the repository.

CI runs on the university GitLab (`gitlab.inf.unibz.it`) on every push and
every merge request. [`.gitlab-ci.yml`](../.gitlab-ci.yml) is the entry point
and includes two pipeline definitions:

| File | Jobs | Purpose |
|------|------|---------|
| [`ci/build-test.yml`](../ci/build-test.yml) | `build:app`, `build:docker-image` (×4: equipment-service, loan-service, frontend, gateway), `test:service` (×2: equipment-service, loan-service), `test:system`, `test:messaging`, `test:nginx-config`, `test:gateway-config` | install and import both services, build one Docker image per service (Kaniko, no daemon needed), test **each service on its own** (inside its folder, only its own dependencies, the other service stubbed), test both together (including one trace through both services), run the messaging test against a real RabbitMQ service container (the trace context crosses it in the message headers), check the nginx configs (the gateway's in its OpenTelemetry image) |
| [`ci/quality.yml`](../ci/quality.yml) | `quality:lint`, `quality:coverage` | ruff static analysis ([`ruff.toml`](../ruff.toml)), test coverage with an 80 % minimum |

Where the results show up in GitLab:

- **Build → Pipelines → (pipeline) → Tests** tab: every unit test (JUnit report).
- Coverage percentage on the `quality:coverage` job and in merge requests;
  the HTML report is downloadable from the job artifacts (`htmlcov/`).
- Lint findings in the merge request Code Quality widget and job log.
- The built images are kept for a day as `image-<name>.tar` artifacts
  (`docker load -i image-loan-service.tar`).
- GitHub Actions has the same split: a `service` job per microservice (its own tests and
  `docker build` of its own folder), a `system` job with a RabbitMQ service container, and a job that
  starts the whole stack with Docker Compose and runs [`ci/smoke-test.sh`](../ci/smoke-test.sh)
  through the gateway; it also reads two traces back from Jaeger and checks that they go through the
  gateway, both services and RabbitMQ. Then it runs a short load test with Locust
  ([`perf/locustfile.py`](../perf/locustfile.py): 20 users for 30 s through the gateway); a single
  failed request fails the job. The full measurement with 10 to 2000 users is not part of CI. It
  takes about an hour and needs a quiet machine, so it runs on a workstation
  ([performance.md](performance.md)).

Run the same checks locally:

```bash
pip install -r requirements-dev.txt
pytest -v                                                   # all tests
(cd services/loan-service && pytest)                        # one service on its own
ruff check .
pytest --cov=equipment_service --cov=loan_service --cov-fail-under=80
docker build -t loan-service services/loan-service
```

## Runs

### GitLab (submission)

All pipelines: https://gitlab.inf.unibz.it/Ali.Hamza/equipment-lending/-/pipelines

| Run | Result | Link |
|-----|--------|------|
| First pipeline (all 5 jobs) | passed | https://gitlab.inf.unibz.it/Ali.Hamza/equipment-lending/-/pipelines/102969 |
| Deliberately broken unit test (`test:unit` and `quality:coverage` fail) | failed | https://gitlab.inf.unibz.it/Ali.Hamza/equipment-lending/-/pipelines/102970 |
| Failing `test:unit` job in that pipeline | failed | https://gitlab.inf.unibz.it/Ali.Hamza/equipment-lending/-/jobs/180412 |
| Test fixed | passed | https://gitlab.inf.unibz.it/Ali.Hamza/equipment-lending/-/pipelines/102971 |

### GitHub Actions (mirror)

All runs: https://github.com/alihamzazaka/unibz-ci-and-delivery/actions

| Run | Result | Link |
|-----|--------|------|
| Build and test - deliberately broken unit test | failed | https://github.com/alihamzazaka/unibz-ci-and-delivery/actions/runs/48084114577 |
| Quality - deliberately broken unit test | failed | https://github.com/alihamzazaka/unibz-ci-and-delivery/actions/runs/48084114491 |
| Build and test - test fixed | passed | https://github.com/alihamzazaka/unibz-ci-and-delivery/actions/runs/48084334727 |
| Quality - test fixed | passed | https://github.com/alihamzazaka/unibz-ci-and-delivery/actions/runs/48084334579 |
