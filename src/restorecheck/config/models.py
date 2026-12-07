"""Configuration models (SPEC §4).

Every model is immutable and rejects unknown keys, so a typo in the file is an error instead of a
silently ignored setting. ``source`` and ``restore`` are discriminated unions: a new source or
engine is one new model added to the union. Fields that hold credentials are ``SecretStr``, which
keeps them out of ``repr``, logs and error messages.
"""

from datetime import timedelta
from typing import Annotated, Final, Literal, Self, get_args
from urllib.parse import urlsplit

import psycopg
from croniter import croniter
from psycopg.conninfo import conninfo_to_dict
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    SecretStr,
    StringConstraints,
    Tag,
    field_validator,
    model_validator,
)

from restorecheck.config.units import ByteSize, Duration

_IDENTIFIER: Final = r"[A-Za-z_][A-Za-z0-9_$]*"
_CRON_FIELDS: Final = 5
_MAX_PORT: Final = 65535
# The trigger token guards an endpoint that starts restores; short tokens are easy to guess.
_MIN_TOKEN_LENGTH: Final = 16


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)

    @model_validator(mode="before")
    @classmethod
    def _empty_means_unset(cls, data: object) -> object:
        """Treat ``""`` as "not set" for optional fields, so ``${VAR:-}`` can switch one off."""
        if not isinstance(data, dict):
            return data
        return {
            key: None if value == "" and _accepts_none(cls, key) else value
            for key, value in data.items()
        }


def _accepts_none(model: type[BaseModel], name: object) -> bool:
    field = model.model_fields.get(name) if isinstance(name, str) else None
    return field is not None and type(None) in get_args(field.annotation)


# Validators --------------------------------------------------------------------------------------


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be empty")
    return value


def _secret_not_blank(value: SecretStr) -> SecretStr:
    if not value.get_secret_value().strip():
        raise ValueError("must not be empty")
    return value


def _is_http_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _http_url(value: str) -> str:
    if not _is_http_url(value):
        raise ValueError("must be an http:// or https:// URL")
    return value


def _secret_http_url(value: SecretStr) -> SecretStr:
    if not _is_http_url(value.get_secret_value()):
        raise ValueError("must be an http:// or https:// URL")
    return value


def _cron(value: str) -> str:
    fields = value.split()
    is_macro = len(fields) == 1 and fields[0].startswith("@")
    # croniter also accepts 6 and 7 fields (seconds, year); plain cron keeps schedules unambiguous.
    if not (is_macro or len(fields) == _CRON_FIELDS) or not croniter.is_valid(value):
        raise ValueError(
            "invalid cron expression: expected 5 fields (minute hour day month weekday) "
            "or a macro such as @daily"
        )
    return value


def _glob_in_directory(value: str) -> str:
    if "/" in value or "\\" in value or ".." in value:
        raise ValueError("must match file names inside the directory: no '/', '\\' or '..'")
    return value


def _listen_address(value: str) -> str:
    _host, separator, port = value.rpartition(":")
    if not separator or not port.isdigit() or not 1 <= int(port) <= _MAX_PORT:
        raise ValueError("expected host:port with a port from 1 to 65535, e.g. 0.0.0.0:9187")
    return value


def _number_as_text(value: object) -> object:
    # Telegram chat ids are numbers in YAML but text in the Bot API.
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


# Types -------------------------------------------------------------------------------------------

Text = Annotated[str, AfterValidator(_not_blank)]
Secret = Annotated[SecretStr, AfterValidator(_secret_not_blank)]
HttpUrl = Annotated[str, AfterValidator(_http_url)]
SecretHttpUrl = Annotated[SecretStr, AfterValidator(_secret_http_url)]
_TARGET_NAME: Final = r"^[a-z0-9-]+$"
_SQL_NAME: Final = rf"^{_IDENTIFIER}$"
_TABLE_NAME: Final = rf"^{_IDENTIFIER}(\.{_IDENTIFIER})?$"
_IMAGE: Final = r"^\S+$"
_BUCKET: Final = r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$"

# Readable messages for the patterns above, used instead of showing the regular expression.
PATTERN_MESSAGES: Final[dict[str, str]] = {
    _TARGET_NAME: "must contain only lowercase letters, digits and '-'",
    _SQL_NAME: "must be a plain SQL name: letters, digits, '_' and '$', not starting with a digit",
    _TABLE_NAME: "must be a table name, optionally with its schema: orders or public.orders",
    _IMAGE: "must be an image reference without spaces",
    _BUCKET: "must be an S3 bucket name: 3-63 lowercase letters, digits, '.' and '-'",
}

TargetName = Annotated[str, StringConstraints(pattern=_TARGET_NAME)]
Identifier = Annotated[str, StringConstraints(pattern=_SQL_NAME, max_length=63)]
TableName = Annotated[str, StringConstraints(pattern=_TABLE_NAME)]
CronExpression = Annotated[str, AfterValidator(_cron)]
ImageReference = Annotated[str, StringConstraints(pattern=_IMAGE)]
BucketName = Annotated[str, StringConstraints(pattern=_BUCKET)]
BackupFormat = Literal["auto", "custom", "plain", "plain-gzip"]


# Sources (SPEC §5) -------------------------------------------------------------------------------


class LocalSource(_Model):
    """Backups in a local directory; the newest file matching ``pattern`` is used."""

    type: Literal["local"]
    """Source type."""
    path: Annotated[str, AfterValidator(_not_blank)]
    """Directory that holds the backups; subdirectories are not searched."""
    pattern: Annotated[str, AfterValidator(_not_blank), AfterValidator(_glob_in_directory)]
    """Glob for the backup file names, e.g. `shop-*.dump`; the newest match is verified."""
    in_place: bool = False
    """Read the backup where it is instead of copying it into the private run directory first."""


class S3Source(_Model):
    """Backups in an S3-compatible bucket: the newest object under ``prefix`` matching
    ``pattern``."""

    type: Literal["s3"]
    """Source type."""
    bucket: BucketName
    """Bucket name."""
    prefix: str = ""
    """Key prefix to search under, e.g. `shop/`."""
    pattern: Text
    """Glob for the keys relative to `prefix`, e.g. `shop-*.dump`; the newest match is verified."""
    endpoint_url: HttpUrl | None = None
    """Endpoint of an S3-compatible service (MinIO, Hetzner, Wasabi), with path-style addressing."""
    region: Text | None = None
    """Region of the bucket."""
    access_key_id: Secret | None = None
    """Access key; without it the standard AWS credential chain is used."""
    secret_access_key: Secret | None = None
    """Secret key, together with `access_key_id`."""
    session_token: Secret | None = None
    """Session token of temporary credentials."""

    @model_validator(mode="after")
    def _credentials_complete(self) -> Self:
        if (self.access_key_id is None) != (self.secret_access_key is None):
            raise ValueError("access_key_id and secret_access_key must be set together")
        if self.session_token is not None and self.access_key_id is None:
            raise ValueError("session_token needs access_key_id and secret_access_key")
        return self


def _source_type(value: object) -> str | None:
    if isinstance(value, dict):
        kind = value.get("type")
        return kind if isinstance(kind, str) else None
    return getattr(value, "type", None)


Source = Annotated[
    Annotated[LocalSource, Tag("local")] | Annotated[S3Source, Tag("s3")],
    Discriminator(
        _source_type,
        custom_error_type="invalid_source_type",
        custom_error_message="missing or unknown source type: expected local or s3",
    ),
]


# The external engine never restores into these; template1 is copied into every new database.
_TEMPLATE_DATABASES: Final = frozenset({"template0", "template1"})


# Restore engines (SPEC §6) -----------------------------------------------------------------------


class DockerRestore(_Model):
    """Restore into a throwaway container started by the tool."""

    engine: Literal["docker"] = "docker"
    """Restore engine: a throwaway container started through the Docker API."""
    postgres_image: ImageReference = "postgres:17-alpine"
    """PostgreSQL image; at least the major version of the pg_dump that wrote the backup."""
    timeout: Duration = timedelta(minutes=30)
    """Time for the whole target: download, image pull, restore and checks."""
    memory_limit: ByteSize = 1024**3
    """Memory limit of the container; the tmpfs data directory counts against it."""
    cpus: float = Field(default=1.0, gt=0)
    """CPU limit of the container."""
    database: Identifier = "restorecheck"
    """Database the backup is restored into."""
    roles: tuple[Identifier, ...] = ()
    """Roles created (NOLOGIN) before the restore, so that ownership and grants restore."""
    # Ownership is restored by default: the configured roles exist before the restore, and a
    # missing role only produces a warning.
    no_owner: bool = False
    """Skip restoring object ownership."""
    tmpfs: bool = True
    """Keep the data directory in memory; false uses a labelled volume."""


class ExternalRestore(_Model):
    """Restore into a database provided by the user, e.g. a sidecar in the same pod."""

    engine: Literal["external"]
    """Restore engine: a PostgreSQL provided by the user, such as a sidecar in the same pod."""
    dsn: Secret
    """Connection string or URI of the database to restore into; it must name the database."""
    timeout: Duration = timedelta(minutes=30)
    """Time for the whole target: download, restore and checks."""
    roles: tuple[Identifier, ...] = ()
    """Roles created (NOLOGIN) on the server before the restore."""
    no_owner: bool = False
    """Skip restoring object ownership."""
    allow_non_empty: bool = False
    """Restore into a database that already holds objects."""
    recreate_database: bool = False
    """Drop and create the database before the run and drop it afterwards."""

    @model_validator(mode="after")
    def _safe_database(self) -> Self:
        # Messages never quote the DSN: it carries the password.
        try:
            database = conninfo_to_dict(self.dsn.get_secret_value()).get("dbname")
        except psycopg.ProgrammingError:
            raise ValueError("dsn is not a valid PostgreSQL connection string or URI") from None
        if not database:
            raise ValueError("dsn must name the database to restore into")
        if database in _TEMPLATE_DATABASES:
            raise ValueError(f"dsn names {database}: template databases are never restored into")
        if self.recreate_database and database == "postgres":
            raise ValueError("recreate_database never drops the postgres database")
        return self


def _restore_engine(value: object) -> str | None:
    if isinstance(value, dict):
        engine = value.get("engine", "docker")
        return engine if isinstance(engine, str) else None
    return getattr(value, "engine", None)


Restore = Annotated[
    Annotated[DockerRestore, Tag("docker")] | Annotated[ExternalRestore, Tag("external")],
    Discriminator(
        _restore_engine,
        custom_error_type="invalid_engine",
        custom_error_message="unknown restore engine: expected docker or external",
    ),
]


# Assertions (SPEC §7) ----------------------------------------------------------------------------


class TableAssertion(_Model):
    min_rows: int = Field(ge=0)
    """Minimum number of rows."""
    estimate: bool = False
    """Use the planner's estimate after ANALYZE instead of an exact count(*), for big tables."""


class FreshnessAssertion(_Model):
    table: TableName
    """Table, optionally with its schema."""
    column: Identifier
    """Timestamp or date column whose newest value is checked."""
    max_age: Duration
    """Maximum age of the newest value, e.g. `48h`."""


class SqlAssertion(_Model):
    name: Text
    """Name in reports and metrics; unique per target."""
    query: Text
    """Query returning one value: true or a number above 0 passes."""


class Assertions(_Model):
    max_backup_age: Duration | None = None
    """Maximum age of the newest backup, e.g. `26h`."""
    min_backup_size: ByteSize | None = None
    """Minimum size of the backup, e.g. `10MB`."""
    max_size_drop_percent: float | None = Field(default=None, ge=0, le=100)
    """Maximum shrinkage, in percent, against the last successful backup; needs `state`."""
    min_tables: int | None = Field(default=None, ge=0)
    """Minimum number of user tables."""
    tables: dict[TableName, TableAssertion] = Field(default_factory=dict)
    """Minimum row counts per table."""
    freshness: tuple[FreshnessAssertion, ...] = ()
    """Columns whose newest value must be recent."""
    sql: tuple[SqlAssertion, ...] = ()
    """Custom checks as SQL queries."""
    # Limit for every query a check runs against the restored database.
    statement_timeout: Duration = timedelta(minutes=5)
    """Time limit of every query a check runs."""

    @field_validator("sql")
    @classmethod
    def _unique_sql_names(cls, value: tuple[SqlAssertion, ...]) -> tuple[SqlAssertion, ...]:
        # SQL assertion names become metric labels, so they must identify one assertion.
        names = [assertion.name for assertion in value]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"duplicate assertion names: {', '.join(duplicates)}")
        return value

    def count(self) -> int:
        """Number of configured assertions, not counting the implicit ones."""
        single = (
            self.max_backup_age,
            self.min_backup_size,
            self.max_size_drop_percent,
            self.min_tables,
        )
        return (
            sum(value is not None for value in single)
            + len(self.tables)
            + len(self.freshness)
            + len(self.sql)
        )


# Targets -----------------------------------------------------------------------------------------


class Target(_Model):
    name: TargetName
    """Name in reports, metrics and notifications: lowercase letters, digits and '-'."""
    schedule: CronExpression | None = None
    """Cron expression for `serve`, in the time zone of TZ; `run` ignores it."""
    source: Source
    """Where the backups are."""
    format: BackupFormat = "auto"
    """Backup format; `auto` detects it from the file's first bytes."""
    restore: Restore = Field(default_factory=DockerRestore)
    """How the backup is restored."""
    assertions: Assertions = Field(default_factory=Assertions)
    """Checks on the backup and on the restored database."""


class TargetDefaults(_Model):
    """Values merged into every target (the target wins).

    ``source`` and ``restore`` are usually partial here, so they are validated as part of each
    target after merging.
    """

    schedule: CronExpression | None = None
    """Schedule of every target that sets none."""
    source: dict[str, object] | None = None
    """Source settings merged into every target."""
    format: BackupFormat | None = None
    """Backup format of every target that sets none."""
    restore: dict[str, object] | None = None
    """Restore settings merged into every target."""
    assertions: Assertions | None = None
    """Checks merged into every target."""


# Outputs (SPEC §8) -------------------------------------------------------------------------------


class TelegramNotification(_Model):
    bot_token: Secret
    """Token of the Telegram bot."""
    chat_id: Annotated[Text, BeforeValidator(_number_as_text)]
    """Chat, group or channel id the bot posts to."""


class SlackNotification(_Model):
    webhook_url: SecretHttpUrl
    """Incoming webhook URL of the Slack channel."""


class WebhookNotification(_Model):
    url: SecretHttpUrl
    """URL the JSON report is POSTed to."""
    secret: Secret | None = None
    """Key of the X-Restorecheck-Signature header, an HMAC-SHA256 of the body."""


class Notifications(_Model):
    on: Literal["failure", "always", "change"] = "failure"
    """When to notify: targets that did not pass, every target, or targets whose status changed."""
    telegram: TelegramNotification | None = None
    """Telegram channel."""
    slack: SlackNotification | None = None
    """Slack channel."""
    webhook: WebhookNotification | None = None
    """Generic webhook."""


class Metrics(_Model):
    # serve usually runs in a container, where Prometheus reaches it from outside.
    listen: Annotated[str, AfterValidator(_listen_address)] = "0.0.0.0:9187"
    """Address of /metrics, /healthz and /readyz in `serve`."""
    textfile: Text | None = None
    """node_exporter textfile written after every run."""
    pushgateway: SecretHttpUrl | None = None
    """Pushgateway URL pushed to after every run; credentials in the URL become a Basic header."""


class State(_Model):
    path: Text
    """State file: last results per target, for size drops, change notifications, last success."""


class Report(_Model):
    json_path: Text
    """JSON report written after every run."""


# Daemon mode (SPEC §9) ---------------------------------------------------------------------------


class Serve(_Model):
    max_concurrent: int = Field(default=1, ge=1)
    """Restores that `serve` runs at the same time."""
    shutdown_grace: Duration = timedelta(minutes=5)
    """How long SIGTERM waits for running restores."""


class Api(_Model):
    enable_trigger: bool = False
    """Enable POST /run/{target} in `serve`."""
    token: Secret | None = None
    """Bearer token of the trigger, at least 16 characters."""

    @model_validator(mode="after")
    def _token_when_enabled(self) -> Self:
        token = self.token.get_secret_value() if self.token is not None else ""
        if self.enable_trigger and len(token) < _MIN_TOKEN_LENGTH:
            raise ValueError(
                "a token of at least 16 characters is required when enable_trigger is true"
            )
        return self


# Root --------------------------------------------------------------------------------------------


class RestorecheckConfig(_Model):
    """The whole configuration file."""

    model_config = ConfigDict(title="restorecheck configuration")

    version: Literal[1]
    """Format version of the file."""
    defaults: TargetDefaults = Field(default_factory=TargetDefaults)
    """Settings merged into every target."""
    # The minimum is checked in the validator below: pydantic's own min_length counts only the
    # targets that validated, which reports "no targets" when every target has an error.
    targets: tuple[Target, ...] = Field(json_schema_extra={"minItems": 1})
    """Databases whose backups are verified."""
    notifications: Notifications = Field(default_factory=Notifications)
    """Where results are sent."""
    metrics: Metrics = Field(default_factory=Metrics)
    """Prometheus metrics."""
    state: State | None = None
    """State file."""
    report: Report | None = None
    """JSON report file."""
    serve: Serve = Field(default_factory=Serve)
    """Daemon mode."""
    api: Api = Field(default_factory=Api)
    """HTTP trigger of `serve`."""

    @field_validator("targets")
    @classmethod
    def _check_targets(cls, value: tuple[Target, ...]) -> tuple[Target, ...]:
        if not value:
            raise ValueError("at least one target is required")
        names = [target.name for target in value]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"duplicate target names: {', '.join(duplicates)}")
        return value
