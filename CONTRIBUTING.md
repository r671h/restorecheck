# Contributing to restorecheck

Thanks for your interest. The requirements live in [docs/SPEC.md](docs/SPEC.md) and the work plan in
[docs/PLAN.md](docs/PLAN.md). Read both before starting larger changes, and open an issue first for anything
that changes behaviour described in the spec.

## Prerequisites

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)
- GNU make (on Windows, for example: `winget install ezwinports.make`)
- Docker, for the integration tests. The S3 tests run MinIO from `cgr.dev/chainguard/minio:latest`;
  set `RESTORECHECK_TEST_S3_IMAGE` to use another S3-compatible image.

## Setup

```sh
uv sync                          # create .venv with runtime and development dependencies
uv run pre-commit install        # run the same checks as CI before every commit
```

## Commands

| Command | What it does |
|---|---|
| `make check` | lint, format check, type check and unit tests: what CI runs |
| `make test` | unit tests with coverage |
| `make test-integration` | integration tests (need Docker) |
| `make fmt` | format the code and apply safe lint fixes |
| `uv run restorecheck --help` | run the CLI from the working tree |
| `make image` | build the container image `restorecheck:dev` (needs Docker) |
| `make lint-docker` | lint the `Dockerfile` with hadolint (needs Docker) |
| `make test-rules` | check and unit-test the alert rules and the demo's Prometheus and Alertmanager configuration (needs Docker) |
| `make docs` | check the generated configuration reference and build the documentation site |
| `make docs-reference` | regenerate `docs/reference/configuration.md` after changing the configuration models |
| `make lint-chart` | lint the Helm chart, validate what it renders and check its README (needs Docker) |
| `make e2e-kind` | install the chart in the current kind cluster and verify a good and a broken dump (needs Docker, kind, kubectl, helm) |
| `make e2e` | run the Compose demo end to end: a good backup passes, a broken one fails (needs Docker; on Linux set `DOCKER_GID`, see `examples/compose/README.md`) |

On Windows and macOS, Docker Desktop does not route container addresses to the host, so the
end-to-end `run` tests are skipped there. To run every integration test, run them in a Linux
container with the Docker socket (in Git Bash, prefix the command with `MSYS_NO_PATHCONV=1`):

```sh
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD:/src:ro" -w /src \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_CACHE_DIR=/tmp/uv -e UV_LINK_MODE=copy \
  -e PYTHONDONTWRITEBYTECODE=1 -e TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal \
  ghcr.io/astral-sh/uv:python3.12-bookworm \
  sh -c 'uv sync --frozen && uv run --no-sync pytest -m integration -p no:cacheprovider'
```

## Code and tests

- Type hints everywhere; `mypy --strict` must pass.
- Every external call (Docker, S3, PostgreSQL, HTTP) has a timeout.
- Never log or report secrets or the contents of restored rows.
- Every change comes with unit tests. Use integration tests (marked `@pytest.mark.integration`, using
  testcontainers) where real Docker, PostgreSQL or S3 behaviour matters.
- Test failure paths too: corrupt or empty dumps, timeouts, unreachable services, denied access.
- Never commit real dumps or large test data. Generate test dumps inside the tests.

## Commit messages

The project uses [Conventional Commits](https://www.conventionalcommits.org/). Versions and the changelog
are generated from them, so the type matters:

| Type | Use for | Release effect |
|---|---|---|
| `feat:` | a new user-facing capability | minor version |
| `fix:` | a bug fix | patch version |
| `docs:` | documentation only | none |
| `test:` | tests only | none |
| `ci:` | CI workflows | none |
| `chore:` | tooling, dependencies, housekeeping | none |
| `refactor:` | code change without behaviour change | none |

Add `!` after the type (`feat!:`) or a `BREAKING CHANGE:` footer for incompatible changes. Keep one logical
change per commit.

## Pull requests

Before opening a pull request:

- [ ] `make check` passes, and `make test-integration` passes if the change touches Docker, PostgreSQL or S3
- [ ] tests cover the new behaviour, including failure paths
- [ ] docs (`docs/SPEC.md`, README, examples) are updated if behaviour changed
- [ ] no secrets, `.env` files or dumps are included
