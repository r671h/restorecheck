import hmac
import io
import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from restorecheck.checks.results import RunResult, Status, TargetResult
from restorecheck.config import Notifications
from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.metrics import RunMetrics
from restorecheck.notify import selected_targets, send_notifications
from restorecheck.notify.channels import signature
from restorecheck.report import to_json
from tests.unit.outputs.samples import ERROR, FAILED, PASSED, RUN, T0

TOKEN = "123456:telegram-secret-token"
TELEGRAM = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
SLACK = "https://hooks.slack.com/services/T0/B0/slack-secret"
WEBHOOK = "https://hooks.example.com/restorecheck"
HMAC_SECRET = "hmac-secret-value"


def _config(**channels: Any) -> Notifications:
    return Notifications.model_validate(channels)


def _send(
    config: Notifications, run: RunResult = RUN, *, state: bool = True
) -> tuple[RunMetrics, list[float]]:
    metrics = RunMetrics()
    sleeps: list[float] = []
    send_notifications(config, run, metrics, state_enabled=state, sleep=sleeps.append)
    return metrics, sleeps


def _errors(metrics: RunMetrics, channel: str) -> float:
    value = metrics.registry.get_sample_value(
        "restorecheck_notification_errors_total", {"channel": channel}
    )
    return value or 0.0


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


# Policy ------------------------------------------------------------------------------------------


def _target(status: Status, previous: Status | None) -> TargetResult:
    return replace(PASSED, target=f"{status}-{previous}", status=status, previous_status=previous)


@pytest.mark.parametrize(
    ("on", "status", "previous", "state", "selected"),
    [
        ("failure", "passed", "failed", True, False),
        ("failure", "failed", "failed", True, True),
        ("failure", "error", None, True, True),
        ("always", "passed", "passed", True, True),
        ("change", "passed", "passed", True, False),
        ("change", "failed", "failed", True, False),
        ("change", "failed", "passed", True, True),
        ("change", "passed", "failed", True, True),
        ("change", "error", "failed", True, True),
        ("change", "passed", None, True, False),
        ("change", "failed", None, True, True),
        ("change", "failed", "failed", False, True),
        ("change", "passed", "failed", False, False),
    ],
)
def test_policy(
    on: Any, status: Status, previous: Status | None, state: bool, selected: bool
) -> None:
    run = RunResult("r", T0, T0, (_target(status, previous),))
    assert bool(selected_targets(on, run, state_enabled=state)) is selected


def test_change_without_state_warns(mock: respx.MockRouter) -> None:
    mock.post(TELEGRAM).respond(200)
    stream = io.StringIO()
    configure_logging(LogLevel.WARNING, LogFormat.JSON, stream)
    _send(_config(on="change", telegram={"bot_token": TOKEN, "chat_id": "1"}), state=False)
    assert "state.path is not set" in stream.getvalue()


def test_nothing_is_sent_when_no_target_is_selected(mock: respx.MockRouter) -> None:
    route = mock.post(TELEGRAM).respond(200)
    run = RunResult("r", T0, T0, (PASSED,))
    _send(_config(on="failure", telegram={"bot_token": TOKEN, "chat_id": "1"}), run)
    assert not route.called


# Telegram ----------------------------------------------------------------------------------------


def test_telegram_message(mock: respx.MockRouter) -> None:
    route = mock.post(TELEGRAM).respond(200, json={"ok": True})
    metrics, _ = _send(_config(telegram={"bot_token": TOKEN, "chat_id": -1001}))
    payload = json.loads(route.calls.last.request.content)
    assert payload["chat_id"] == "-1001"
    assert payload["parse_mode"] == "HTML"
    text = payload["text"]
    assert text.startswith("<b>restorecheck: 1 failed, 1 error (run 0123456789ab)</b>")
    assert "<b>billing</b>: FAILED" in text
    assert "- max_backup_age 2d 0h (expected &lt;= 26h)" in text
    assert "- sql.&lt;no orphans&gt; error: did not finish within 5m" in text
    assert "error: Docker is not reachable (DockerException) &lt;&amp;&gt;" in text
    assert "<b>shop</b>" not in text  # passed targets are not reported on failure
    assert TOKEN not in text
    assert _errors(metrics, "telegram") == 0


def test_telegram_retries_once_after_a_server_error(mock: respx.MockRouter) -> None:
    route = mock.post(TELEGRAM).mock(side_effect=[httpx.Response(502), httpx.Response(200)])
    metrics, sleeps = _send(_config(telegram={"bot_token": TOKEN, "chat_id": "1"}))
    assert route.call_count == 2
    assert sleeps == [2.0]
    assert _errors(metrics, "telegram") == 0


@pytest.mark.parametrize(
    ("responses", "calls"),
    [
        ([httpx.Response(500), httpx.Response(503)], 2),
        ([httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow")], 2),
        ([httpx.Response(400)], 1),
    ],
    ids=["server-errors", "timeouts", "client-error-not-retried"],
)
def test_failed_delivery_is_counted_and_logged(
    mock: respx.MockRouter, responses: list[Any], calls: int
) -> None:
    route = mock.post(TELEGRAM).mock(side_effect=responses)
    stream = io.StringIO()
    configure_logging(LogLevel.WARNING, LogFormat.JSON, stream)
    metrics, _ = _send(_config(telegram={"bot_token": TOKEN, "chat_id": "1"}))
    assert route.call_count == calls
    assert _errors(metrics, "telegram") == 1
    event = json.loads(stream.getvalue().splitlines()[-1])
    assert event["event"] == "notification failed"
    assert TOKEN not in stream.getvalue()


# Slack and webhook -------------------------------------------------------------------------------


def test_slack_message(mock: respx.MockRouter) -> None:
    route = mock.post(SLACK).respond(200)
    _send(_config(on="always", slack={"webhook_url": SLACK}))
    payload = json.loads(route.calls.last.request.content)
    header, *sections = payload["blocks"]
    assert header["text"]["text"] == "restorecheck: 1 passed, 1 failed, 1 error (run 0123456789ab)"
    assert sections[0]["text"]["text"].startswith("*shop*: PASSED")
    assert "&lt;&amp;&gt;" in sections[2]["text"]["text"]
    assert payload["text"].startswith("restorecheck:")


def test_webhook_posts_the_signed_report(mock: respx.MockRouter) -> None:
    route = mock.post(WEBHOOK).respond(204)
    _send(_config(webhook={"url": WEBHOOK, "secret": HMAC_SECRET}))
    request = route.calls.last.request
    assert json.loads(request.content) == to_json(RUN)
    expected = "sha256=" + hmac.new(HMAC_SECRET.encode(), request.content, "sha256").hexdigest()
    assert hmac.compare_digest(request.headers["X-Restorecheck-Signature"], expected)


def test_webhook_without_secret_is_not_signed(mock: respx.MockRouter) -> None:
    route = mock.post(WEBHOOK).respond(200)
    _send(_config(webhook={"url": WEBHOOK}))
    assert "X-Restorecheck-Signature" not in route.calls.last.request.headers


def test_one_channel_failing_does_not_stop_the_others(mock: respx.MockRouter) -> None:
    mock.post(TELEGRAM).respond(500)
    slack = mock.post(SLACK).respond(200)
    webhook = mock.post(WEBHOOK).respond(200)
    metrics, _ = _send(
        _config(
            telegram={"bot_token": TOKEN, "chat_id": "1"},
            slack={"webhook_url": SLACK},
            webhook={"url": WEBHOOK},
        )
    )
    assert slack.called
    assert webhook.called
    assert (_errors(metrics, "telegram"), _errors(metrics, "slack")) == (1, 0)


def test_unexpected_errors_are_contained(
    mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr("restorecheck.notify.channels.Slack.send", broken)
    metrics, _ = _send(_config(slack={"webhook_url": SLACK}))
    assert _errors(metrics, "slack") == 1


def test_signature_matches_github_style() -> None:
    body = b'{"a":1}'
    assert signature(SecretStr("k"), body) == (
        "sha256=" + hmac.new(b"k", body, "sha256").hexdigest()
    )


def test_no_channels_no_requests(mock: respx.MockRouter) -> None:
    _send(_config())
    assert not mock.calls


def test_messages_carry_no_secrets_or_rows(mock: respx.MockRouter) -> None:
    secret_run = RunResult(
        "r",
        T0,
        T0,
        (replace(FAILED, error="cannot connect to postgresql://app:hunter2@db/shop"), ERROR),
    )
    route = mock.post(SLACK).respond(200)
    _send(_config(slack={"webhook_url": SLACK}), secret_run)
    body = route.calls.last.request.content.decode()
    assert "slack-secret" not in body
    assert "hunter2" not in body
    assert "postgresql://app:***@db/shop" in body
