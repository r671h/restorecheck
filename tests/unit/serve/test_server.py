import io
import socket
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from restorecheck.config import RestorecheckConfig, Target
from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.metrics import RunMetrics
from restorecheck.serve.dispatcher import Dispatcher
from restorecheck.serve.server import Endpoints, listen_address, make_server
from tests.unit.serve.helpers import THREAD_TIMEOUT, make_config

TOKEN = "s3cret-trigger-token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@dataclass
class App:
    """A running server and what its handlers see."""

    client: httpx.Client
    config: RestorecheckConfig
    dispatcher: Dispatcher
    release: threading.Event
    started: list[str] = field(default_factory=list)
    readiness: tuple[bool, str] = (True, "ready")


def serve(config: RestorecheckConfig, listen: str = "127.0.0.1:0") -> Iterator[App]:
    release = threading.Event()
    started: list[str] = []

    def job(job_target: Target, _run_id: str) -> None:
        started.append(job_target.name)
        assert release.wait(THREAD_TIMEOUT)

    dispatcher = Dispatcher(job, 1)
    metrics = RunMetrics()
    app = App(httpx.Client(), config, dispatcher, release, started)
    server = make_server(
        listen,
        Endpoints(
            registry=metrics.registry,
            config=lambda: app.config,
            dispatcher=dispatcher,
            readiness=lambda: app.readiness,
        ),
    )
    host, port = str(server.server_address[0]), server.server_address[1]
    base = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    app.client = httpx.Client(base_url=base, timeout=THREAD_TIMEOUT)
    # A short poll interval keeps shutdown() quick.
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield app
    finally:
        release.set()
        app.client.close()
        server.shutdown()
        server.server_close()


TARGETS: tuple[dict[str, Any], ...] = ({"name": "shop"}, {"name": "wiki"})


@pytest.fixture
def app() -> Iterator[App]:
    yield from serve(make_config(*TARGETS, api={"enable_trigger": True, "token": TOKEN}))


@pytest.fixture
def closed_api() -> Iterator[App]:
    yield from serve(make_config(*TARGETS))


@pytest.mark.parametrize(
    ("listen", "expected"),
    [
        ("0.0.0.0:9187", ("0.0.0.0", 9187)),  # noqa: S104 - parsed, never bound
        ("[::]:9187", ("::", 9187)),
        ("localhost:80", ("localhost", 80)),
    ],
)
def test_listen_address_splits_host_and_port(listen: str, expected: tuple[str, int]) -> None:
    assert listen_address(listen) == expected


def test_healthz_answers_while_the_process_lives(app: App) -> None:
    response = app.client.get("/healthz")
    assert (response.status_code, response.text) == (200, "ok\n")
    assert response.headers["server"] == "restorecheck"


def test_metrics_are_in_the_prometheus_text_format(app: App) -> None:
    response = app.client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=")
    assert "restorecheck_build_info{version=" in response.text


def test_a_query_string_does_not_change_the_route(app: App) -> None:
    assert app.client.get("/healthz?verbose=1").status_code == 200


@pytest.mark.parametrize(
    ("readiness", "status"), [((True, "ready"), 200), ((False, "Docker is not reachable"), 503)]
)
def test_readyz_reports_readiness_and_its_reason(
    app: App, readiness: tuple[bool, str], status: int
) -> None:
    app.readiness = readiness
    response = app.client.get("/readyz")
    assert (response.status_code, response.text) == (status, f"{readiness[1]}\n")


def test_unknown_paths_are_not_found(app: App) -> None:
    assert app.client.get("/").status_code == 404
    assert app.client.get("/admin").status_code == 404
    assert app.client.post("/admin", headers=AUTH).status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "allow"),
    [
        ("POST", "/metrics", "GET"),
        ("POST", "/healthz", "GET"),
        ("PUT", "/readyz", "GET"),
        ("DELETE", "/healthz", "GET"),
        ("GET", "/run/shop", "POST"),
        ("PATCH", "/run/shop", "POST"),
        ("OPTIONS", "/run/shop", "POST"),
    ],
)
def test_other_methods_are_not_allowed(app: App, method: str, path: str, allow: str) -> None:
    response = app.client.request(method, path, headers=AUTH)
    assert response.status_code == 405
    assert response.headers["allow"] == allow


def test_head_gets_a_405_without_a_body(app: App) -> None:
    response = app.client.head("/healthz")
    assert response.status_code == 405
    assert response.content == b""


def test_the_trigger_does_not_exist_unless_enabled(closed_api: App) -> None:
    response = closed_api.client.post("/run/shop", headers=AUTH)
    assert response.status_code == 404
    assert closed_api.started == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token-0123456789"},
        {"Authorization": TOKEN},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN}x"},
    ],
)
def test_the_trigger_needs_the_bearer_token(app: App, headers: dict[str, str]) -> None:
    response = app.client.post("/run/shop", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer realm="restorecheck"'
    assert app.started == []


def test_unknown_targets_are_reported_only_after_authentication(app: App) -> None:
    assert app.client.post("/run/nope").status_code == 401
    response = app.client.post("/run/nope", headers=AUTH)
    assert (response.status_code, response.text) == (404, "unknown target\n")


def test_the_trigger_queues_a_run(app: App) -> None:
    response = app.client.post("/run/shop", headers=AUTH)
    assert (response.status_code, response.text) == (202, "queued\n")
    app.release.set()
    assert app.dispatcher.wait_idle(THREAD_TIMEOUT)
    assert app.started == ["shop"]


def test_a_target_that_is_queued_or_running_is_a_conflict(app: App) -> None:
    assert app.client.post("/run/shop", headers=AUTH).status_code == 202
    assert app.client.post("/run/shop", headers=AUTH).status_code == 409
    assert app.client.post("/run/wiki", headers=AUTH).status_code == 202


def test_the_trigger_is_unavailable_while_shutting_down(app: App) -> None:
    app.dispatcher.close()
    response = app.client.post("/run/shop", headers=AUTH)
    assert (response.status_code, response.text) == (503, "shutting down\n")


def test_a_reloaded_api_section_applies_to_the_next_request(app: App) -> None:
    app.config = make_config(*TARGETS)
    assert app.client.post("/run/shop", headers=AUTH).status_code == 404


def test_request_logs_never_contain_the_token_or_the_query(app: App) -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.DEBUG, LogFormat.JSON, stream)
    app.client.post("/run/shop?token=from-query", headers=AUTH)
    app.client.post("/run/shop", headers={"Authorization": "Bearer guessed-token-0123"})
    app.client.get("/healthz")
    log = stream.getvalue()
    assert '"path": "/run/shop"' in log
    assert '"status": "401"' in log
    assert TOKEN not in log
    assert "guessed-token" not in log
    assert "from-query" not in log


def test_a_malformed_request_is_logged_at_debug(app: App) -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.DEBUG, LogFormat.JSON, stream)
    host, port = app.client.base_url.host, app.client.base_url.port
    with socket.create_connection((host, port or 80), timeout=THREAD_TIMEOUT) as raw:
        raw.sendall(b"NONSENSE\r\n\r\n")
        # The error is logged before the answer is written.
        assert raw.recv(1024)
    assert '"event": "http error"' in stream.getvalue()


def _ipv6_loopback() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback")
def test_ipv6_addresses_are_served() -> None:
    for app in serve(make_config(*TARGETS), listen="[::1]:0"):
        assert app.client.get("/healthz").status_code == 200
