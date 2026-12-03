"""The HTTP endpoints of ``serve`` (SPEC §9), on the standard library's threading server.

Four routes do not need a web framework, and every dependency is attack surface for a tool that
runs next to production databases.

- ``GET /metrics``: Prometheus metrics;
- ``GET /healthz``: the process is alive;
- ``GET /readyz``: the configuration is loaded and Docker answers when a target needs it;
- ``POST /run/{target}``: queue a run; only with ``api.enable_trigger`` and the bearer token.
"""

import hmac
import socket
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final
from urllib.parse import urlsplit

import structlog
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

from restorecheck.config import RestorecheckConfig
from restorecheck.serve.dispatcher import Dispatcher, Submission

_log = structlog.get_logger(__name__)

RUN_PREFIX: Final = "/run/"
_GET_PATHS: Final = frozenset({"/metrics", "/healthz", "/readyz"})
_TEXT: Final = "text/plain; charset=utf-8"
# A client that sends nothing must not hold a server thread for ever.
REQUEST_TIMEOUT: Final = 10.0


@dataclass(frozen=True)
class Endpoints:
    """What the handlers use; the configuration is a function because a reload replaces it."""

    registry: CollectorRegistry
    config: Callable[[], RestorecheckConfig]
    dispatcher: Dispatcher
    readiness: Callable[[], tuple[bool, str]]


def listen_address(listen: str) -> tuple[str, int]:
    """``0.0.0.0:9187`` or ``[::]:9187`` → host and port; the configuration validated the form."""
    host, _separator, port = listen.rpartition(":")
    return host.removeprefix("[").removesuffix("]"), int(port)


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class _Server6(_Server):
    address_family = socket.AF_INET6


def make_server(listen: str, endpoints: Endpoints) -> ThreadingHTTPServer:
    """Bind ``listen``; raises `OSError` when the address is taken or invalid."""
    host, port = listen_address(listen)

    class Handler(_Handler):
        app = endpoints

    server_class = _Server6 if ":" in host else _Server
    return server_class((host, port), Handler)


class _Handler(BaseHTTPRequestHandler):
    app: Endpoints
    timeout = REQUEST_TIMEOUT
    # Unset when the request line cannot be parsed, yet the error response is still logged.
    path = ""

    def version_string(self) -> str:
        return "restorecheck"

    def do_GET(self) -> None:
        path = self._path()
        if path == "/metrics":
            self._send(HTTPStatus.OK, generate_latest(self.app.registry), CONTENT_TYPE_LATEST)
        elif path == "/healthz":
            self._send(HTTPStatus.OK, b"ok\n")
        elif path == "/readyz":
            ready, reason = self.app.readiness()
            status = HTTPStatus.OK if ready else HTTPStatus.SERVICE_UNAVAILABLE
            self._send(status, f"{reason}\n".encode())
        elif path.startswith(RUN_PREFIX):
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"method not allowed\n", allow="POST")
        else:
            self._send(HTTPStatus.NOT_FOUND, b"not found\n")

    def do_POST(self) -> None:
        path = self._path()
        if path in _GET_PATHS:
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"method not allowed\n", allow="GET")
            return
        config = self.app.config()
        api = config.api
        # Disabled, the endpoint does not exist: nothing tells a scanner it could be enabled.
        if not path.startswith(RUN_PREFIX) or not api.enable_trigger or api.token is None:
            self._send(HTTPStatus.NOT_FOUND, b"not found\n")
            return
        expected = f"Bearer {api.token.get_secret_value()}".encode()
        given = self.headers.get("Authorization", "").encode()
        # Compared in constant time, so the response time does not reveal the token.
        if not hmac.compare_digest(given, expected):
            self._send(HTTPStatus.UNAUTHORIZED, b"unauthorized\n", authenticate=True)
            return
        # Checked after authentication, so unauthenticated clients cannot list the targets.
        name = path.removeprefix(RUN_PREFIX)
        target = next((t for t in config.targets if t.name == name), None)
        if target is None:
            self._send(HTTPStatus.NOT_FOUND, b"unknown target\n")
            return
        submission = self.app.dispatcher.submit(target, reason="api")
        if submission is Submission.QUEUED:
            self._send(HTTPStatus.ACCEPTED, b"queued\n")
        elif submission is Submission.BUSY:
            self._send(HTTPStatus.CONFLICT, b"the target is already queued or running\n")
        else:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"shutting down\n")

    def _not_allowed(self) -> None:
        allow = "POST" if self._path().startswith(RUN_PREFIX) else "GET"
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"method not allowed\n", allow=allow)

    # The base class dispatches to methods named after the HTTP method.
    do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _not_allowed  # noqa: N815

    def _path(self) -> str:
        return urlsplit(self.path).path

    def _send(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str = _TEXT,
        *,
        allow: str | None = None,
        authenticate: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if allow is not None:
            self.send_header("Allow", allow)
        if authenticate:
            self.send_header("WWW-Authenticate", 'Bearer realm="restorecheck"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:  # noqa: ARG002
        # Method, path and status only: headers carry the bearer token, a query string anything.
        _log.debug("http request", method=self.command, path=self._path(), status=str(code))

    def log_error(self, format: str, *args: object) -> None:  # noqa: A002 - name from the base class
        _log.debug("http error", message=format % args)
