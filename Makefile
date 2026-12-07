# Development commands. CI runs the same targets, so a green `make check` locally means a green CI.

.PHONY: install fmt lint typecheck test test-integration check image lint-docker test-rules e2e \
	lint-chart e2e-kind docs docs-reference docs-serve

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

# The configuration reference is generated from the models; docs fails when it is out of date.
docs-reference:
	uv run python scripts/config_reference.py

docs:
	uv run python scripts/config_reference.py --check
	uv run --group docs mkdocs build --strict

docs-serve:
	uv run --group docs mkdocs serve

# The targets below need Docker. Tool images are pinned by digest, as in CI.
IMAGE ?= restorecheck:dev
HADOLINT_IMAGE := hadolint/hadolint:v2.15.1@sha256:32dac94127fd60b7b7e3fbfc65e1383b9b5e25c9bfd7b8536de7a539fe68a12d
PROMETHEUS_IMAGE := prom/prometheus:v3.16.0@sha256:e04987641b57704f408e31f6373ba4138ecf27cb4a165d24aabb6c38fddd0f06
ALERTMANAGER_IMAGE := prom/alertmanager:v0.35.1@sha256:4e3d029e69c7f61dd53a2b31a3dc427a2b81736cffca185c0854075e07969e36
CHART_TESTING_IMAGE := quay.io/helmpack/chart-testing:v3.15.0@sha256:54317f2d93730ea9ca1236e3d79cd95d74110b8d733b6ab124e5829209b5f4e4
KUBECONFORM_IMAGE := ghcr.io/yannh/kubeconform:v0.8.0@sha256:faffaf43f95aa6425306e1ab8d6fcad72acb9049158f38e574c085ea1ec0f64e
HELM_DOCS_IMAGE := jnorwood/helm-docs:v1.15.1@sha256:7461e4371ac7fe04f1d7057d65f4c3b60c15e3c3485c246a793e82a4ae58d60a
# Schemas of the ServiceMonitor and PrometheusRule resources.
CRD_SCHEMAS := https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json
KUBERNETES_VERSION := 1.35.0
# Git Bash on Windows would otherwise rewrite the container paths of these targets. Only these:
# for other programs, such as curl in e2e, it breaks paths like /dev/null.
lint-docker test-rules lint-chart: export MSYS_NO_PATHCONV := 1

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

# Lints the chart with each set of CI values, validates what it renders against the Kubernetes
# schemas and checks that the chart README matches values.yaml (helm-docs).
lint-chart:
	docker run --rm -v "$(CURDIR):/work:ro" -w /work $(CHART_TESTING_IMAGE) \
		ct lint --charts charts/restorecheck --validate-maintainers=false --check-version-increment=false
	docker run --rm -v "$(CURDIR):/work:ro" -w /work $(CHART_TESTING_IMAGE) sh -c \
		'for values in charts/restorecheck/ci/*-values.yaml; do \
			helm template restorecheck charts/restorecheck -f "$$values" && echo ---; done' \
		| docker run --rm -i $(KUBECONFORM_IMAGE) -strict -summary \
			-kubernetes-version $(KUBERNETES_VERSION) -schema-location default -schema-location '$(CRD_SCHEMAS)'
	docker run --rm -v "$(CURDIR):/helm-docs" $(HELM_DOCS_IMAGE) --chart-search-root charts
	git diff --exit-code -- charts/restorecheck/README.md

# Installs the chart in the current kind cluster and verifies a good and a broken dump.
e2e-kind:
	docker build -t restorecheck:e2e .
	kind load docker-image restorecheck:e2e --name $(or $(KIND_CLUSTER),kind)
	bash tests/kind/e2e.sh
