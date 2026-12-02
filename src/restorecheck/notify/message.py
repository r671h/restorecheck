"""What a notification says, in plain text, Telegram HTML and Slack mrkdwn.

Messages are short: target, status, the checks that did not pass (observed against expected), the
error, the backup's name and age, and the run id. Check messages are masked where they come from
the database; nothing else in a result can hold credentials or restored rows.
"""

import html
from collections.abc import Callable, Sequence
from typing import Final

from restorecheck import humanize
from restorecheck.checks.results import RunResult, TargetResult
from restorecheck.logging import redact_text

# Telegram allows 4096 characters per message, a Slack section 3000.
TELEGRAM_LIMIT: Final = 4000
SLACK_LIMIT: Final = 2900


def title(run: RunResult, targets: Sequence[TargetResult]) -> str:
    counts: dict[str, int] = {}
    for target in targets:
        counts[target.status] = counts.get(target.status, 0) + 1
    summary = ", ".join(f"{count} {status}" for status, count in counts.items())
    return f"restorecheck: {summary} (run {run.run_id[:12]})"


def target_lines(target: TargetResult, emphasis: Callable[[str], str]) -> list[str]:
    """Lines for one target; ``emphasis`` formats its name for the channel."""
    lines = [f"{emphasis(target.target)}: {target.status.upper()}"]
    if target.backup is not None:
        age = humanize.age(target.started_at - target.backup.modified_at)
        lines.append(f"backup {target.backup.name}, {age} old")
    for check in target.assertions:
        if check.passed:
            continue
        detail = f"{check.observed} (expected {check.expected})" if check.observed else check.status
        note = f": {check.message}" if check.message else ""
        lines.append(f"- {check.name} {detail}{note}")
    if target.error:
        lines.append(f"error: {target.error}")
    # Results are built without secrets; redacting again keeps it so if a message ever slips.
    return [redact_text(line) for line in lines]


def plain(run: RunResult, targets: Sequence[TargetResult]) -> str:
    blocks = ["\n".join(target_lines(target, lambda name: name)) for target in targets]
    return "\n\n".join([title(run, targets), *blocks])


def telegram_html(run: RunResult, targets: Sequence[TargetResult]) -> str:
    """Telegram's HTML mode: every piece of text is escaped, only <b> is markup."""

    def lines(target: TargetResult) -> str:
        escaped = [html.escape(line) for line in target_lines(target, lambda name: name)]
        escaped[0] = f"<b>{html.escape(target.target)}</b>: {html.escape(target.status.upper())}"
        return "\n".join(escaped)

    text = "\n\n".join([f"<b>{html.escape(title(run, targets))}</b>", *map(lines, targets)])
    return _shorten(text, TELEGRAM_LIMIT)


def slack_escape(text: str) -> str:
    """Slack mrkdwn treats &, < and > as control characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_blocks(run: RunResult, targets: Sequence[TargetResult]) -> list[dict[str, object]]:
    blocks: list[dict[str, object]] = [
        {"type": "header", "text": {"type": "plain_text", "text": title(run, targets)[:150]}}
    ]
    for target in targets:
        lines = target_lines(target, lambda name: f"*{name}*")
        body = "\n".join(slack_escape(line) for line in lines)
        blocks.append(
            {"type": "section", "text": {"type": "mrkdwn", "text": _shorten(body, SLACK_LIMIT)}}
        )
    return blocks


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
