# Development commands. CI runs the same targets, so a green `make check` locally means a green CI.

.PHONY: install fmt lint typecheck test test-integration check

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
