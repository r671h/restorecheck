from pathlib import Path
from typing import cast

import pytest
from docker import DockerClient
from docker.errors import DockerException

from restorecheck.errors import EngineError
from restorecheck.restore import access
from restorecheck.restore.access import RunNetwork, SharedNamespace, detect_access, own_container_id
from tests.unit.restore.fakes import FakeClient

CONTAINER_ID = "962f7a54a8de1f7104d1458288e1653d483a2980cf95bb7d787700d0309ec61e"
MOUNTINFO = (
    "620 590 0:52 / / rw,relatime master:1 - overlay overlay rw\n"
    f"633 620 8:32 /docker/containers/{CONTAINER_ID}/resolv.conf /etc/resolv.conf rw"
    " - ext4 /dev/sdc rw\n"
    f"634 620 8:32 /docker/containers/{CONTAINER_ID}/hostname /etc/hostname rw"
    " - ext4 /dev/sdc rw\n"
)


def test_own_container_id_from_mountinfo() -> None:
    assert own_container_id(MOUNTINFO) == CONTAINER_ID
    assert own_container_id("620 590 0:52 / / rw - ext4 /dev/sda1 rw\n") is None


@pytest.fixture
def mountinfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "mountinfo"
    path.write_text("620 590 0:52 / / rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
    monkeypatch.setattr(access, "MOUNTINFO", path)
    return path


def _detect(client: FakeClient, platform: str) -> object:
    return detect_access(cast("DockerClient", client), platform=platform)


def test_inside_a_container_the_namespace_is_shared(mountinfo: Path) -> None:
    mountinfo.write_text(MOUNTINFO, encoding="utf-8")
    client = FakeClient()
    client.known_containers[CONTAINER_ID] = object()
    assert _detect(client, "linux") == SharedNamespace(CONTAINER_ID)


def test_unknown_container_id_falls_back_to_the_host_rules(mountinfo: Path) -> None:
    mountinfo.write_text(MOUNTINFO, encoding="utf-8")
    assert _detect(FakeClient(), "linux") == RunNetwork()


def test_linux_host_uses_a_run_network(mountinfo: Path) -> None:
    assert _detect(FakeClient(), "linux") == RunNetwork()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_windows_and_macos_hosts_cannot_reach_the_database(mountinfo: Path, platform: str) -> None:
    with pytest.raises(EngineError, match="run restorecheck in a container"):
        _detect(FakeClient(), platform)


@pytest.mark.parametrize(
    ("info", "reason"),
    [
        ({"OperatingSystem": "Docker Desktop", "SecurityOptions": []}, "Docker Desktop"),
        (
            {"OperatingSystem": "Ubuntu", "SecurityOptions": ["name=seccomp", "name=rootless"]},
            "rootless",
        ),
    ],
)
def test_unroutable_linux_setups_are_refused(
    mountinfo: Path, info: dict[str, object], reason: str
) -> None:
    client = FakeClient()
    client.info_result = info
    with pytest.raises(EngineError, match=reason):
        _detect(client, "linux")


def test_unreachable_docker(mountinfo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient()

    def fail() -> dict[str, object]:
        raise DockerException("connection refused")

    monkeypatch.setattr(client, "info", fail)
    with pytest.raises(EngineError, match=r"Docker is not reachable \(DockerException\)"):
        _detect(client, "linux")


def test_missing_mountinfo_means_not_in_a_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access, "MOUNTINFO", tmp_path / "absent")
    assert _detect(FakeClient(), "linux") == RunNetwork()
