# Continuous Integration (Checkpoint 4)

The same checks also exist as GitHub Actions workflows in
[`.github/workflows/`](../.github/workflows/) (`build-test.yml`, `quality.yml`)
for a GitHub mirror of the repository.

CI runs on the university GitLab (`gitlab.inf.unibz.it`) on every push and
every merge request. [`.gitlab-ci.yml`](../.gitlab-ci.yml) is the entry point
and includes two pipeline definitions:

| File | Jobs | Purpose |
|------|------|---------|
| [`ci/build-test.yml`](../ci/build-test.yml) | `build:app`, `build:docker-image`, `test:unit` | install and import the app, build the Docker image (Kaniko, no daemon needed), run the pytest unit tests |
| [`ci/quality.yml`](../ci/quality.yml) | `quality:lint`, `quality:coverage` | ruff static analysis ([`ruff.toml`](../ruff.toml)), test coverage with an 80 % minimum |

Where the results show up in GitLab:

- **Build → Pipelines → (pipeline) → Tests** tab: every unit test (JUnit report).
- Coverage percentage on the `quality:coverage` job and in merge requests;
  the HTML report is downloadable from the job artifacts (`htmlcov/`).
- Lint findings in the merge request Code Quality widget and job log.
- The built image is kept for a day as the `image.tar` artifact
  (`docker load -i image.tar`).

Run the same checks locally:

```bash
pip install -r requirements.txt ruff pytest-cov
pytest -v
ruff check .
pytest --cov=app --cov-fail-under=80
docker build -t equipment-lending .
```

## Runs

| Run | Link |
|-----|------|
| Passing pipeline | _add link_ |
| Failing pipeline (deliberately broken test) | _add link_ |
| Passing pipeline after the fix | _add link_ |
