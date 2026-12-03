"""The shipped example is the SPEC example, and it loads."""

from datetime import timedelta
from pathlib import Path

import pytest

from restorecheck.config import DockerRestore, LocalSource, S3Source, load_config
from restorecheck.errors import ConfigError

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "examples" / "restorecheck.yaml"
SPEC = ROOT / "docs" / "SPEC.md"
ENV = {
    "S3_ENDPOINT": "http://minio:9000",
    "TELEGRAM_BOT_TOKEN": "123456:telegram-token",
    "TELEGRAM_CHAT_ID": "-1001234567890",
    "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T0/B0/x",
    "WEBHOOK_URL": "https://example.com/restorecheck",
    "PUSHGATEWAY_URL": "http://pushgateway:9091",
}


def _spec_example() -> str:
    section = SPEC.read_text(encoding="utf-8").split("## 4. Configuration", 1)[1]
    return section.split("```yaml\n", 1)[1].split("```", 1)[0]


def test_example_is_the_spec_example() -> None:
    assert EXAMPLE.read_text(encoding="utf-8") == _spec_example()


def test_example_loads() -> None:
    config = load_config(EXAMPLE, ENV)
    shop, wiki = config.targets

    assert shop.name == "shop-db"
    assert shop.schedule == "0 4 * * *"
    assert isinstance(shop.source, S3Source)
    assert shop.source.endpoint_url == "http://minio:9000"
    assert isinstance(shop.restore, DockerRestore)
    assert shop.restore.postgres_image == "postgres:16-alpine"  # the target wins
    assert shop.restore.timeout == timedelta(minutes=30)  # from defaults
    assert shop.restore.memory_limit == 1024**3  # "1g" from defaults
    assert shop.restore.roles == ("shop_app", "shop_readonly")
    assert shop.assertions.max_backup_age == timedelta(hours=26)
    assert shop.assertions.min_backup_size == 10 * 1024**2
    assert shop.assertions.count() == 8

    assert wiki.name == "wiki-db"
    assert isinstance(wiki.source, LocalSource)
    assert isinstance(wiki.restore, DockerRestore)
    assert wiki.restore.postgres_image == "postgres:17-alpine"
    assert wiki.assertions.min_tables == 5

    assert config.notifications.on == "failure"
    assert config.notifications.telegram is not None
    assert config.notifications.telegram.chat_id == "-1001234567890"
    assert config.metrics.listen == "0.0.0.0:9187"
    assert config.state is not None
    assert config.state.path == "/var/lib/restorecheck/state.json"
    assert config.serve.max_concurrent == 1
    assert config.serve.shutdown_grace == timedelta(minutes=5)
    assert not config.api.enable_trigger


def test_example_names_every_variable_it_needs() -> None:
    with pytest.raises(ConfigError) as error:
        load_config(EXAMPLE, {})
    message = str(error.value)
    for name in ENV:
        assert f"environment variable {name} is not set" in message
