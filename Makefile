# Development commands. CI runs the same targets, so a green `make check` locally means a green CI.

.PHONY: install fmt lint typecheck test test-integration check image lint-docker test-rules

install:
	uv sync

fmt:
	uv run ruff format .
	uv run ruff check --fix .

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy

test:
	uv run pytest -m "not integration" --cov --cov-report=term-missing

test-integration:
	uv run pytest -m integration

check: lint typecheck test

# The targets below need Docker. Tool images are pinned by digest, as in CI.
IMAGE ?= restorecheck:dev
HADOLINT_IMAGE := hadolint/hadolint:v2.15.1@sha256:32dac94127fd60b7b7e3fbfc65e1383b9b5e25c9bfd7b8536de7a539fe68a12d
PROMETHEUS_IMAGE := prom/prometheus:v3.16.0@sha256:e04987641b57704f408e31f6373ba4138ecf27cb4a165d24aabb6c38fddd0f06
# Git Bash on Windows would otherwise rewrite the container paths below.
export MSYS_NO_PATHCONV := 1

image:
	docker build -t $(IMAGE) .

lint-docker:
	docker run --rm -v "$(CURDIR):/work:ro" -w /work $(HADOLINT_IMAGE) hadolint Dockerfile

test-rules:
	docker run --rm -v "$(CURDIR)/monitoring/prometheus:/work:ro" -w /work --entrypoint promtool \
		$(PROMETHEUS_IMAGE) check rules --lint-fatal alerts.yml
	docker run --rm -v "$(CURDIR)/monitoring/prometheus:/work:ro" -w /work --entrypoint promtool \
		$(PROMETHEUS_IMAGE) test rules alerts.test.yml
