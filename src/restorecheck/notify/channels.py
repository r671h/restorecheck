"""Telegram, Slack and generic webhook notifications over HTTP.

Every request has a timeout and is retried once after a timeout, a network error or a 5xx answer;
a 4xx answer is not retried, as it will not change. Errors name the channel and what went wrong,
never the URL: Telegram tokens and webhook URLs are secrets.
"""

import hashlib
import hmac
import json
from collections.abc import Callable, Sequence
from typing import Final, Protocol

import httpx
from pydantic import SecretStr

from restorecheck import __version__
from restorecheck.checks.results import RunResult, TargetResult
from restorecheck.config.models import (
    SlackNotification,
    TelegramNotification,
    WebhookNotification,
)
from restorecheck.notify.message import plain, slack_blocks, telegram_html
from restorecheck.report import to_json

TIMEOUT: Final = 10.0
RETRY_DELAY: Final = 2.0
SIGNATURE_HEADER: Final = "X-Restorecheck-Signature"
TELEGRAM_API: Final = "https://api.telegram.org"
_SERVER_ERROR: Final = 500
_CLIENT_ERROR: Final = 400
_JSON: Final = {"Content-Type": "application/json"}


class NotificationError(Exception):
    """A notification could not be delivered."""


class Notifier(Protocol):
    channel: str

    def send(self, client: httpx.Client, run: RunResult, targets: Sequence[TargetResult]) -> None:
        """Deliver one message about ``targets``; raises `NotificationError`."""
        ...


def new_client() -> httpx.Client:
    return httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=False,
        headers={"User-Agent": f"restorecheck/{__version__}"},
    )


def signature(secret: SecretStr, body: bytes) -> str:
    """``sha256=<hex>`` of the exact body bytes, like GitHub's webhook signatures."""
    digest = hmac.new(secret.get_secret_value().encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _json(document: object) -> bytes:
    return json.dumps(document).encode()


class _HttpChannel:
    channel = "http"

    def __init__(self, sleep: Callable[[float], None]) -> None:
        self._sleep = sleep

    def _post(
        self, client: httpx.Client, url: SecretStr, content: bytes, headers: dict[str, str]
    ) -> None:
        """POST with one retry; raises `NotificationError` describing the last failure."""
        problem = ""
        for attempt in (1, 2):
            try:
                response = client.post(url.get_secret_value(), content=content, headers=headers)
            except httpx.TransportError as exc:
                # The exception text can contain the URL; its class says what failed.
                problem = type(exc).__name__
            else:
                if response.status_code < _CLIENT_ERROR:
                    return
                problem = f"HTTP {response.status_code}"
                if response.status_code < _SERVER_ERROR:
                    break
            if attempt == 1:
                self._sleep(RETRY_DELAY)
        raise NotificationError(f"{self.channel}: {problem}")


class Telegram(_HttpChannel):
    channel = "telegram"

    def __init__(self, config: TelegramNotification, sleep: Callable[[float], None]) -> None:
        super().__init__(sleep)
        self._config = config

    def send(self, client: httpx.Client, run: RunResult, targets: Sequence[TargetResult]) -> None:
        token = self._config.bot_token.get_secret_value()
        payload = {
            "chat_id": self._config.chat_id,
            "text": telegram_html(run, targets),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        url = SecretStr(f"{TELEGRAM_API}/bot{token}/sendMessage")
        self._post(client, url, _json(payload), _JSON)


class Slack(_HttpChannel):
    channel = "slack"

    def __init__(self, config: SlackNotification, sleep: Callable[[float], None]) -> None:
        super().__init__(sleep)
        self._config = config

    def send(self, client: httpx.Client, run: RunResult, targets: Sequence[TargetResult]) -> None:
        payload = {"text": plain(run, targets), "blocks": slack_blocks(run, targets)}
        self._post(client, self._config.webhook_url, _json(payload), _JSON)


class Webhook(_HttpChannel):
    """POSTs the whole JSON report; signed with HMAC-SHA256 when a secret is configured."""

    channel = "webhook"

    def __init__(self, config: WebhookNotification, sleep: Callable[[float], None]) -> None:
        super().__init__(sleep)
        self._config = config

    # The report covers every target; the selection only decides whether a message is sent.
    def send(
        self,
        client: httpx.Client,
        run: RunResult,
        targets: Sequence[TargetResult],  # noqa: ARG002
    ) -> None:
        body = _json(to_json(run))
        headers = dict(_JSON)
        if self._config.secret is not None:
            headers[SIGNATURE_HEADER] = signature(self._config.secret, body)
        self._post(client, self._config.url, body, headers)
