# Development commands. CI runs the same targets, so a green `make check` locally means a green CI.

.PHONY: install fmt lint typecheck test test-integration check image lint-docker test-rules e2e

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
ALERTMANAGER_IMAGE := prom/alertmanager:v0.35.1@sha256:4e3d029e69c7f61dd53a2b31a3dc427a2b81736cffca185c0854075e07969e36
# Git Bash on Windows would otherwise rewrite the container paths of these targets. Only these:
# for other programs, such as curl in e2e, it breaks paths like /dev/null.
lint-docker test-rules: export MSYS_NO_PATHCONV := 1

image:
	docker build -t $(IMAGE) .

lint-docker:
	docker run --rm -v "$(CURDIR):/work:ro" -w /work $(HADOLINT_IMAGE) hadolint Dockerfile

test-rules:
	docker run --rm -v "$(CURDIR)/monitoring/prometheus:/work:ro" -w /work --entrypoint promtool \
		$(PROMETHEUS_IMAGE) check rules --lint-fatal alerts.yml
	docker run --rm -v "$(CURDIR)/monitoring/prometheus:/work:ro" -w /work --entrypoint promtool \
		$(PROMETHEUS_IMAGE) test rules alerts.test.yml
	docker run --rm --entrypoint promtool \
		-v "$(CURDIR)/examples/compose/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
		-v "$(CURDIR)/monitoring/prometheus/alerts.yml:/etc/prometheus/rules/alerts.yml:ro" \
		$(PROMETHEUS_IMAGE) check config /etc/prometheus/prometheus.yml
	docker run --rm --entrypoint amtool \
		-v "$(CURDIR)/examples/compose/alertmanager:/etc/alertmanager:ro" \
		$(ALERTMANAGER_IMAGE) check-config /etc/alertmanager/alertmanager.yml

e2e:
	bash examples/compose/e2e.sh
