# Notifications

After each run, restorecheck sends one message per channel about the targets its policy selects, and no
message when it selects none.

```yaml
notifications:
  on: failure                     # failure | always | change
  telegram:
    bot_token: ${TELEGRAM_BOT_TOKEN}
    chat_id: ${TELEGRAM_CHAT_ID}
  slack:
    webhook_url: ${SLACK_WEBHOOK_URL}
  webhook:
    url: ${WEBHOOK_URL}
    secret: ${WEBHOOK_SECRET}       # optional: signs the body
```

## Policy

| `on` | Selected targets |
|---|---|
| `failure` (default) | targets that did not pass (`failed` or `error`) |
| `always` | every target |
| `change` | targets whose status differs from the previous run's, and a first run that did not pass; needs `state.path`, without it behaves like `failure` and logs a warning |

`serve` runs and notifies each target on its own, so a message covers one target there.

## Channels

- **Telegram**: the Bot API's `sendMessage` with HTML formatting. Create a bot with
  [@BotFather](https://t.me/BotFather), add it to the group or channel, and use the chat id (a number,
  negative for groups).
- **Slack**: an [incoming webhook](https://api.slack.com/messaging/webhooks) of the channel, with blocks.
- **Webhook**: the JSON report of the run (the same document as `--output json`), POSTed as
  `application/json`. With `secret`, the header `X-Restorecheck-Signature: sha256=<hex>` carries the
  HMAC-SHA256 of the body, so the receiver can check where it came from:

    ```python
    import hashlib, hmac


    def verify(body: bytes, header: str, secret: bytes) -> bool:
        expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, header)
    ```

## Content

Messages are short: the target, its status, the checks that did not pass (observed against expected), the
error, the backup's name and age, and the run id to find the log. They are redacted and escaped for the
channel and never contain credentials or restored data.

## Delivery

Requests time out after 10 seconds and are retried once after a timeout, a network error or a 5xx answer
(a 4xx answer is a configuration problem and is not retried). A notification that cannot be delivered is
logged without its URL and counted in `restorecheck_notification_errors_total{channel}`; it never changes
the exit code, so a broken Slack webhook cannot hide a bad backup from the cron job or the alert.
