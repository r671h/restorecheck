from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from docker import DockerClient
from docker.errors import APIError, DockerException, NotFound
from typer.testing import CliRunner

from restorecheck.cli import app
from restorecheck.errors import EngineError
from restorecheck.restore.cleanup import Leftover, find_leftovers, remove_leftovers, remove_runs
from tests.unit.serve.helpers import FakeDocker, Item

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _Item:
    def __init__(self, name: str, attrs: dict[str, Any], fail: Exception | None = None) -> None:
        self.name = name
        self.id = f"id-{name}"
        self.attrs = attrs
        self.removed = False
        self._fail = fail

    def remove(self, **_options: object) -> None:
        if self._fail is not None:
            raise self._fail
        self.removed = True


class _Collection:
    def __init__(self, items: list[_Item]) -> None:
        self.items = {item.name: item for item in items}
        self.filters: list[object] = []

    def list(self, **options: Any) -> list[_Item]:
        self.filters.append(options.get("filters"))
        return list(self.items.values())

    def get(self, name: str) -> _Item:
        if name not in self.items:
            raise NotFound("gone")
        return self.items[name]


class _Client:
    def __init__(
        self, containers: list[_Item], networks: list[_Item], volumes: list[_Item]
    ) -> None:
        self.containers = _Collection(containers)
        self.networks = _Collection(networks)
        self.volumes = _Collection(volumes)
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _client() -> _Client:
    return _Client(
        containers=[
            _Item("restorecheck-shop-old", {"Created": "2026-12-01T09:00:00.123456789Z"}),
            _Item("restorecheck-shop-new", {"Created": "2026-12-01T11:50:00Z"}),
        ],
        networks=[_Item("restorecheck-shop-old", {"Created": "2026-12-01T09:00:00.5+00:00"})],
        volumes=[_Item("restorecheck-wiki-old", {"CreatedAt": "not a date"})],
    )


def test_everything_managed_is_found() -> None:
    client = _client()
    found = find_leftovers(cast("DockerClient", client), now=NOW)
    assert [(item.kind, item.name) for item in found] == [
        ("container", "restorecheck-shop-old"),
        ("container", "restorecheck-shop-new"),
        ("network", "restorecheck-shop-old"),
        ("volume", "restorecheck-wiki-old"),
    ]
    assert client.containers.filters == [{"label": "restorecheck.managed=true"}]


def test_older_than_keeps_recent_and_undated_resources() -> None:
    found = find_leftovers(cast("DockerClient", _client()), now=NOW, older_than=timedelta(hours=1))
    assert [(item.kind, item.name) for item in found] == [
        ("container", "restorecheck-shop-old"),
        ("network", "restorecheck-shop-old"),
    ]


def test_removal_reports_failures_and_ignores_vanished_resources() -> None:
    client = _client()
    client.containers.items["restorecheck-shop-new"] = _Item(
        "restorecheck-shop-new", {}, fail=APIError("device busy")
    )
    leftovers = [
        Leftover("container", "restorecheck-shop-old", None),
        Leftover("container", "restorecheck-shop-new", None),
        Leftover("container", "already-gone", None),
        Leftover("network", "restorecheck-shop-old", None),
        Leftover("volume", "restorecheck-wiki-old", None),
    ]
    failures = remove_leftovers(cast("DockerClient", client), leftovers)
    assert failures == ["could not remove container restorecheck-shop-new (APIError)"]
    assert client.containers.items["restorecheck-shop-old"].removed
    assert client.networks.items["restorecheck-shop-old"].removed
    assert client.volumes.items["restorecheck-wiki-old"].removed


def test_unreachable_docker_is_an_engine_error() -> None:
    client = _client()

    def fail(**_options: object) -> list[_Item]:
        raise DockerException("connection refused")

    client.containers.list = fail  # type: ignore[method-assign]
    with pytest.raises(EngineError, match="Docker is not reachable"):
        find_leftovers(cast("DockerClient", client), now=NOW)


# The command -------------------------------------------------------------------------------------


@pytest.fixture
def docker_client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    client = _client()
    monkeypatch.setattr("restorecheck.cli.connect", lambda _timeout: client)
    return client


def test_cleanup_removes_and_lists(docker_client: _Client) -> None:
    result = CliRunner().invoke(app, ["cleanup"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "removed container restorecheck-shop-old",
        "removed container restorecheck-shop-new",
        "removed network restorecheck-shop-old",
        "removed volume restorecheck-wiki-old",
    ]
    assert docker_client.containers.items["restorecheck-shop-old"].removed
    assert docker_client.closed


def test_cleanup_dry_run_removes_nothing(docker_client: _Client) -> None:
    result = CliRunner().invoke(app, ["cleanup", "--dry-run", "--older-than", "1h"])
    assert result.exit_code == 0
    assert result.stdout.splitlines()[0].startswith("would remove container")
    assert not any(item.removed for item in docker_client.containers.items.values())


def test_cleanup_with_nothing_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("restorecheck.cli.connect", lambda _timeout: _Client([], [], []))
    result = CliRunner().invoke(app, ["cleanup"])
    assert (result.exit_code, result.stdout) == (0, "nothing to clean up\n")


def test_cleanup_failures_exit_3(docker_client: _Client) -> None:
    docker_client.volumes.items["restorecheck-wiki-old"] = _Item(
        "restorecheck-wiki-old", {}, fail=APIError("volume is in use")
    )
    result = CliRunner().invoke(app, ["cleanup"])
    assert result.exit_code == 3
    assert result.stderr == "could not remove volume restorecheck-wiki-old (APIError)\n"


def test_cleanup_without_docker_exits_3(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(_timeout: object) -> _Client:
        raise EngineError("Docker is not reachable (DockerException)")

    monkeypatch.setattr("restorecheck.cli.connect", unreachable)
    result = CliRunner().invoke(app, ["cleanup"])
    assert result.exit_code == 3
    assert result.stderr == "Docker is not reachable (DockerException)\n"


def test_cleanup_rejects_a_bad_duration(docker_client: _Client) -> None:
    result = CliRunner().invoke(app, ["cleanup", "--older-than", "soon"])
    assert result.exit_code == 2
    assert not docker_client.closed


def test_remove_runs_removes_only_what_the_given_runs_created() -> None:
    def item(kind: str, name: str, run_id: str, managed: bool = True) -> Item:
        labels = {"restorecheck.run_id": run_id}
        if managed:
            labels["restorecheck.managed"] = "true"
        return Item(kind, name, NOW, labels)

    mine = [
        item("container", "a", "run-a"),
        item("network", "a", "run-a"),
        item("volume", "a", "run-a"),
    ]
    theirs = [item("container", "b", "run-b"), item("container", "c", "run-a", managed=False)]
    docker = FakeDocker([*mine, *theirs])
    assert remove_runs(docker(timedelta(seconds=1)), ["run-a"]) == []
    assert [entry.removed for entry in mine] == [True, True, True]
    assert [entry.removed for entry in theirs] == [False, False]
    assert docker.filters[0] == {
        "label": ["restorecheck.managed=true", "restorecheck.run_id=run-a"]
    }


def test_remove_runs_without_docker_is_an_engine_error() -> None:
    docker = FakeDocker()
    docker.containers.list = _unreachable  # type: ignore[method-assign]
    with pytest.raises(EngineError, match="Docker is not reachable"):
        remove_runs(docker(timedelta(seconds=1)), ["run-a"])


def _unreachable(**_options: object) -> list[Item]:
    raise DockerException("connection refused")
