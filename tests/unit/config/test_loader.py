import copy
import io
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import structlog

from restorecheck.config import (
    DockerRestore,
    ExternalRestore,
    LocalSource,
    RestorecheckConfig,
    S3Source,
    load_config,
)
from restorecheck.errors import ConfigError, ExitCode
from restorecheck.logging import LogFormat, LogLevel, configure_logging

LOCAL = {"type": "local", "path": "/backups", "pattern": "*.dump"}
S3 = {"type": "s3", "bucket": "backups", "pattern": "*.dump"}
SECRET = "hunter2-very-secret-value"


def _document(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "version": 1,
        "targets": [{"name": "db", "source": copy.deepcopy(LOCAL)}],
    }
    document.update(overrides)
    return document


def _write(tmp_path: Path, content: dict[str, Any] | str) -> Path:
    path = tmp_path / "restorecheck.yaml"
    # JSON is valid YAML, so documents can be built as dicts.
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")
    return path


def _load(tmp_path: Path, content: dict[str, Any] | str, **env: str) -> RestorecheckConfig:
    return load_config(_write(tmp_path, content), env)


def _problems(tmp_path: Path, content: dict[str, Any] | str, **env: str) -> list[str]:
    path = _write(tmp_path, content)
    with pytest.raises(ConfigError) as error:
        load_config(path, env)
    header, *lines = str(error.value).splitlines()
    assert header == f"invalid configuration {path}:"
    return [line.strip() for line in lines]


def _target(**fields: Any) -> dict[str, Any]:
    return {"name": "db", "source": copy.deepcopy(LOCAL), **fields}


# Defaults ----------------------------------------------------------------------------------------


def test_minimal_config_gets_defaults(tmp_path: Path) -> None:
    config = _load(tmp_path, _document())
    [target] = config.targets
    assert isinstance(target.source, LocalSource)
    assert target.format == "auto"
    assert target.schedule is None
    assert target.restore == DockerRestore()
    assert target.restore.postgres_image == "postgres:17-alpine"
    assert target.restore.timeout == timedelta(minutes=30)
    assert target.restore.memory_limit == 1024**3
    assert target.restore.database == "restorecheck"
    assert target.restore.tmpfs is True
    assert target.assertions.count() == 0
    assert config.notifications.on == "failure"
    assert config.metrics.listen == "0.0.0.0:9187"
    assert config.serve.max_concurrent == 1
    assert config.serve.shutdown_grace == timedelta(minutes=5)
    assert config.api.enable_trigger is False
    assert config.state is None
    assert config.report is None


def test_config_error_maps_to_exit_code_2(tmp_path: Path) -> None:
    path = _write(tmp_path, _document(version=2))
    with pytest.raises(ConfigError) as error:
        load_config(path, {})
    assert error.value.exit_code is ExitCode.CONFIG_ERROR


# Error messages ----------------------------------------------------------------------------------


def test_error_names_the_full_path(tmp_path: Path) -> None:
    document = _document(
        targets=[
            _target(name="a"),
            _target(name="b", assertions={"tables": {"orders": {"min_rows": -1}}}),
        ]
    )
    assert _problems(tmp_path, document) == [
        "targets[1].assertions.tables.orders.min_rows: must be >= 0"
    ]


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        (
            {"versoin": 1, "targets": [_target()]},
            ["version: required", "versoin: unknown key"],
        ),
        (_document(version=2), ["version: must be 1"]),
        (_document(targets=[]), ["targets: at least one target is required"]),
        (_document(targets=[_target(), _target()]), ["targets: duplicate target names: db"]),
        (
            _document(targets=[_target(name="Shop_DB")]),
            ["targets[0].name: must contain only lowercase letters, digits and '-'"],
        ),
        (
            _document(targets=[{"name": "db"}]),
            ["targets[0].source: required"],
        ),
        (
            _document(targets=[_target(source={"type": "ftp"})]),
            ["targets[0].source: missing or unknown source type: expected local or s3"],
        ),
        (
            _document(targets=[_target(source={"path": "/b", "pattern": "*"})]),
            ["targets[0].source: missing or unknown source type: expected local or s3"],
        ),
        (
            _document(targets=[_target(source={**LOCAL, "paht": "/x"})]),
            ["targets[0].source.paht: unknown key"],
        ),
        (
            _document(targets=[_target(restore={"engine": "kubernetes"})]),
            ["targets[0].restore: unknown restore engine: expected docker or external"],
        ),
        (
            _document(targets=[_target(restore={"engine": "external"})]),
            ["targets[0].restore.dsn: required"],
        ),
        (
            _document(targets=[_target(restore={"cpus": 0})]),
            ["targets[0].restore.cpus: must be > 0"],
        ),
        (
            _document(targets=[_target(restore={"timeout": "30x"})]),
            [
                "targets[0].restore.timeout: invalid duration: expected a whole number and a unit "
                "s, m, h or d, e.g. 30m"
            ],
        ),
        (
            _document(targets=[_target(restore={"memory_limit": "lots"})]),
            [
                "targets[0].restore.memory_limit: invalid size: expected a number of bytes or a "
                "number and a unit KB, MB, GB or TB, e.g. 10MB"
            ],
        ),
        (
            _document(targets=[_target(restore={"roles": ["app", "bad role"]})]),
            [
                "targets[0].restore.roles[1]: must be a plain SQL name: letters, digits, '_' and "
                "'$', not starting with a digit"
            ],
        ),
        (
            _document(targets=[_target(schedule="61 * * * *")]),
            [
                "targets[0].schedule: invalid cron expression: expected 5 fields "
                "(minute hour day month weekday) or a macro such as @daily"
            ],
        ),
        (
            _document(targets=[_target(schedule="0 4 * * * *")]),
            [
                "targets[0].schedule: invalid cron expression: expected 5 fields "
                "(minute hour day month weekday) or a macro such as @daily"
            ],
        ),
        (
            _document(targets=[_target(format="zip")]),
            ["targets[0].format: must be 'auto', 'custom', 'plain' or 'plain-gzip'"],
        ),
        (
            _document(targets=[_target(source={**LOCAL, "pattern": "../*.dump"})]),
            [
                "targets[0].source.pattern: must match file names inside the directory: "
                "no '/', '\\' or '..'"
            ],
        ),
        (
            _document(targets=[_target(source={**LOCAL, "pattern": "  "})]),
            ["targets[0].source.pattern: must not be empty"],
        ),
        (
            _document(targets=[_target(source={**S3, "bucket": "Bad_Bucket"})]),
            [
                "targets[0].source.bucket: must be an S3 bucket name: 3-63 lowercase letters, "
                "digits, '.' and '-'"
            ],
        ),
        (
            _document(targets=[_target(source={**S3, "endpoint_url": "ftp://minio"})]),
            ["targets[0].source.endpoint_url: must be an http:// or https:// URL"],
        ),
        (
            _document(targets=[_target(source={**S3, "access_key_id": "AKIA"})]),
            ["targets[0].source: access_key_id and secret_access_key must be set together"],
        ),
        (
            _document(targets=[_target(source={**S3, "session_token": "t"})]),
            ["targets[0].source: session_token needs access_key_id and secret_access_key"],
        ),
        (
            _document(targets=[_target(assertions={"tables": {"orders; drop": {"min_rows": 1}}})]),
            [
                'targets[0].assertions.tables["orders; drop"]: invalid name: must be a table '
                "name, optionally with its schema: orders or public.orders"
            ],
        ),
        (
            _document(targets=[_target(assertions={"tables": {"orders": {}}})]),
            ["targets[0].assertions.tables.orders.min_rows: required"],
        ),
        (
            _document(
                targets=[
                    _target(
                        assertions={
                            "sql": [{"name": "x", "query": "select 1"}] * 2,
                            "max_size_drop_percent": 150,
                            "min_tables": -1,
                            "freshness": [{"table": "t", "column": "c", "max_age": "0d"}],
                        }
                    )
                ]
            ),
            [
                "targets[0].assertions.max_size_drop_percent: must be <= 100",
                "targets[0].assertions.min_tables: must be >= 0",
                "targets[0].assertions.freshness[0].max_age: must be greater than zero",
                "targets[0].assertions.sql: duplicate assertion names: x",
            ],
        ),
        (
            _document(notifications={"on": "sometimes"}),
            ["notifications.on: must be 'failure', 'always' or 'change'"],
        ),
        (
            _document(metrics={"listen": "localhost"}),
            ["metrics.listen: expected host:port with a port from 1 to 65535, e.g. 0.0.0.0:9187"],
        ),
        (
            _document(metrics={"listen": "0.0.0.0:70000"}),
            ["metrics.listen: expected host:port with a port from 1 to 65535, e.g. 0.0.0.0:9187"],
        ),
        (_document(state={}), ["state.path: required"]),
        (
            _document(state="/var/lib/restorecheck/state.json"),
            ["state: Input should be a valid dictionary or instance of State"],
        ),
        (
            _document(notifications={"telegram": {"bot_token": "  ", "chat_id": "1"}}),
            ["notifications.telegram.bot_token: must not be empty"],
        ),
        (
            _document(targets=[_target(source={**S3, "endpoint_url": "http://[::1"})]),
            ["targets[0].source.endpoint_url: must be an http:// or https:// URL"],
        ),
        (_document(serve={"max_concurrent": 0}), ["serve.max_concurrent: must be >= 1"]),
        (
            _document(api={"enable_trigger": True}),
            ["api: a token of at least 16 characters is required when enable_trigger is true"],
        ),
        (
            _document(api={"enable_trigger": True, "token": "short"}),
            ["api: a token of at least 16 characters is required when enable_trigger is true"],
        ),
        (
            _document(targets=[_target(restore={"cpus": -1}), _target(name="b", sorce={})]),
            ["targets[0].restore.cpus: must be > 0", "targets[1].sorce: unknown key"],
        ),
    ],
)
def test_validation_errors(tmp_path: Path, document: dict[str, Any], expected: list[str]) -> None:
    assert _problems(tmp_path, document) == expected


def test_valid_optional_settings(tmp_path: Path) -> None:
    document = _document(
        targets=[
            _target(
                schedule="@daily",
                source={**S3, "prefix": "shop/", "region": "eu-central-1"},
                format="plain-gzip",
                restore={"engine": "external", "dsn": "postgresql://u:p@db/x"},
                assertions={
                    "tables": {"public.orders": {"min_rows": 1, "estimate": True}},
                    "min_backup_size": "10MB",
                },
            )
        ],
        notifications={"on": "change", "telegram": {"bot_token": "t", "chat_id": -100123}},
        api={"enable_trigger": True, "token": "x" * 16},
        state={"path": "/var/lib/restorecheck/state.json"},
    )
    config = _load(tmp_path, document)
    [target] = config.targets
    assert isinstance(target.source, S3Source)
    assert isinstance(target.restore, ExternalRestore)
    assert target.assertions.tables["public.orders"].estimate is True
    assert target.assertions.min_backup_size == 10 * 1024**2
    assert config.notifications.telegram is not None
    assert config.notifications.telegram.chat_id == "-100123"


def test_empty_value_means_not_set(tmp_path: Path) -> None:
    source = {**S3, "endpoint_url": "${S3_ENDPOINT:-}", "region": "${REGION}"}
    config = _load(tmp_path, _document(targets=[_target(source=source)]), REGION="")
    [target] = config.targets
    assert isinstance(target.source, S3Source)
    assert target.source.endpoint_url is None
    assert target.source.region is None


def test_interpolated_values_are_converted(tmp_path: Path) -> None:
    document = _document(targets=[_target(assertions={"min_tables": "${MIN}"})])
    config = _load(tmp_path, document, MIN="10")
    assert config.targets[0].assertions.min_tables == 10


def test_missing_variables_are_reported_before_validation(tmp_path: Path) -> None:
    document = _document(
        targets=[_target(source={**S3, "endpoint_url": "${S3_ENDPOINT}"})],
        notifications={"slack": {"webhook_url": "${SLACK_WEBHOOK_URL}"}},
    )
    assert _problems(tmp_path, document) == [
        "targets[0].source.endpoint_url: environment variable S3_ENDPOINT is not set",
        "notifications.slack.webhook_url: environment variable SLACK_WEBHOOK_URL is not set",
    ]


# Defaults merging --------------------------------------------------------------------------------


def test_defaults_are_merged_deeply_and_the_target_wins(tmp_path: Path) -> None:
    document = _document(
        defaults={
            "format": "custom",
            "restore": {"postgres_image": "postgres:16-alpine", "timeout": "10m", "roles": ["a"]},
            "assertions": {"min_tables": 5, "tables": {"orders": {"min_rows": 1}}},
        },
        targets=[
            _target(
                name="a",
                restore={"timeout": "20m", "roles": ["b", "c"]},
                assertions={"tables": {"customers": {"min_rows": 2}}},
            ),
            _target(name="b", format="plain"),
        ],
    )
    a, b = _load(tmp_path, document).targets
    assert isinstance(a.restore, DockerRestore)
    assert a.restore.postgres_image == "postgres:16-alpine"
    assert a.restore.timeout == timedelta(minutes=20)
    assert a.restore.roles == ("b", "c")  # lists are replaced, not concatenated
    assert a.assertions.min_tables == 5
    assert set(a.assertions.tables) == {"orders", "customers"}
    assert a.format == "custom"
    assert b.format == "plain"
    assert b.restore.timeout == timedelta(minutes=10)


def test_default_source_settings_are_shared(tmp_path: Path) -> None:
    document = _document(
        defaults={"source": {"type": "s3", "bucket": "backups", "region": "eu-central-1"}},
        targets=[
            _target(name="shop", source={"prefix": "shop/", "pattern": "shop-*.dump"}),
            _target(name="wiki", source=copy.deepcopy(LOCAL)),
        ],
    )
    shop, wiki = _load(tmp_path, document).targets
    assert isinstance(shop.source, S3Source)
    assert (shop.source.bucket, shop.source.prefix, shop.source.region) == (
        "backups",
        "shop/",
        "eu-central-1",
    )
    # A different source type replaces the default block instead of mixing two kinds of source.
    assert isinstance(wiki.source, LocalSource)


def test_a_different_engine_replaces_the_default_restore_block(tmp_path: Path) -> None:
    document = _document(
        defaults={"restore": {"postgres_image": "postgres:16-alpine", "cpus": 2}},
        targets=[_target(restore={"engine": "external", "dsn": "postgresql://db/x"})],
    )
    [target] = _load(tmp_path, document).targets
    assert isinstance(target.restore, ExternalRestore)


def test_errors_from_defaults_are_reported_once_at_their_source(tmp_path: Path) -> None:
    document = _document(
        defaults={"restore": {"cpus": -1, "memroy_limit": "1g"}, "naem": "x"},
        targets=[_target(name="a"), _target(name="b"), _target(name="c", restore={"cpus": 2})],
    )
    assert _problems(tmp_path, document) == [
        "defaults.naem: unknown key",
        "defaults.restore.cpus: must be > 0",
        "defaults.restore.memroy_limit: unknown key",
    ]


def test_name_is_not_allowed_in_defaults(tmp_path: Path) -> None:
    document = _document(defaults={"name": "x"}, targets=[{"source": copy.deepcopy(LOCAL)}])
    assert _problems(tmp_path, document) == [
        "defaults.name: unknown key",
        "targets[0].name: required",
    ]


# Secrets -----------------------------------------------------------------------------------------


def _document_with_secrets() -> dict[str, Any]:
    return _document(
        targets=[
            _target(
                source={**S3, "access_key_id": SECRET, "secret_access_key": SECRET},
            ),
            _target(
                name="ext", restore={"engine": "external", "dsn": f"postgresql://u:{SECRET}@x/db"}
            ),
        ],
        notifications={
            "telegram": {"bot_token": SECRET, "chat_id": "1"},
            "slack": {"webhook_url": f"https://hooks.example/{SECRET}"},
            "webhook": {"url": f"https://example.com/{SECRET}", "secret": SECRET},
        },
        metrics={"pushgateway": f"https://user:{SECRET}@pushgateway:9091"},
        api={"enable_trigger": True, "token": SECRET},
    )


def test_secrets_stay_out_of_repr_and_str(tmp_path: Path) -> None:
    config = _load(tmp_path, _document_with_secrets())
    assert SECRET not in repr(config)
    assert SECRET not in str(config)
    assert SECRET not in json.dumps(config.model_dump(mode="json"))


def test_secrets_stay_out_of_logs(tmp_path: Path) -> None:
    config = _load(tmp_path, _document_with_secrets())
    stream = io.StringIO()
    configure_logging(LogLevel.INFO, LogFormat.JSON, stream)
    structlog.get_logger().info("loaded", config=config.model_dump(), raw=config)
    assert SECRET not in stream.getvalue()


def test_secrets_stay_out_of_errors(tmp_path: Path) -> None:
    document = _document_with_secrets()
    document["notifications"]["slack"]["webhook_url"] = f"not-a-url-{SECRET}"
    document["targets"][0]["source"]["access_key_id"] = 12345  # wrong type next to a secret
    document["api"]["token"] = SECRET[:5]
    path = _write(tmp_path, document)
    with pytest.raises(ConfigError) as error:
        load_config(path, {})
    message = str(error.value)
    assert SECRET not in message
    assert SECRET[:5] not in message
    assert "notifications.slack.webhook_url: must be an http:// or https:// URL" in message
    # Raised without chaining: the pydantic error would carry the input values.
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True


# Files -------------------------------------------------------------------------------------------


def test_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "nope.yaml"
    with pytest.raises(ConfigError, match=r"^configuration file not found: .*nope\.yaml$"):
        load_config(path, {})


def test_directory_instead_of_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"^cannot read configuration file "):
        load_config(tmp_path, {})


def test_empty_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"the file is empty$"):
        _load(tmp_path, "# only a comment\n")


def test_top_level_must_be_a_mapping(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"expected a mapping of keys at the top level$"):
        _load(tmp_path, "- a\n- b\n")


def test_file_must_be_utf8(tmp_path: Path) -> None:
    path = tmp_path / "restorecheck.yaml"
    path.write_bytes(b"version: 1\nname: \xff\xfe\n")
    with pytest.raises(ConfigError, match=r"not a UTF-8 text file$"):
        load_config(path, {})


def test_yaml_written_by_hand(tmp_path: Path) -> None:
    text = """
version: 1
targets:
  - name: db
    source:
      type: local
      path: /backups
      pattern: "*.dump"
notifications:
  on: always
"""
    assert _load(tmp_path, text).notifications.on == "always"
