"""How restorecheck reaches a throwaway database without publishing a port (SPEC §6).

- restorecheck runs in a container (with the Docker socket mounted): the database container joins
  the network namespace of restorecheck's own container and listens on 127.0.0.1 only, so nothing
  else can reach it.
- restorecheck runs on a Linux host with Docker Engine: the database gets a private bridge network
  for the run and is reached at its container IP, which Linux routes from the host.
- Anything else (Docker Desktop, rootless Docker): container IPs are not reachable from the host, so
  the run stops before any container is created and explains how to run restorecheck in a container.
"""

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from docker import DockerClient
from docker.errors import DockerException, NotFound

from restorecheck.errors import EngineError

# Docker bind-mounts /etc/hostname, /etc/hosts and /etc/resolv.conf of a container from
# /var/lib/docker/containers/<id>/, so the container's own id appears in its mount table.
_OWN_CONTAINER: Final = re.compile(r"/containers/([0-9a-f]{64})/(?:hostname|hosts|resolv\.conf)")
MOUNTINFO: Final = Path("/proc/self/mountinfo")
_HOW_TO: Final = (
    "run restorecheck in a container with the Docker socket mounted, e.g. "
    "docker run -v /var/run/docker.sock:/var/run/docker.sock ..."
)


@dataclass(frozen=True)
class SharedNamespace:
    """restorecheck runs in this container; the database joins its network namespace."""

    container_id: str


@dataclass(frozen=True)
class RunNetwork:
    """restorecheck runs on a Linux host; the database is reached on a private bridge network.

    ``verify`` proves with a TCP connection that the database is reachable before it is used.
    """

    verify: bool = True


Access = SharedNamespace | RunNetwork


def own_container_id(mountinfo: str) -> str | None:
    """The id of the container this process runs in, read from ``/proc/self/mountinfo``."""
    match = _OWN_CONTAINER.search(mountinfo)
    return match.group(1) if match else None


def detect_access(client: DockerClient, *, platform: str = sys.platform) -> Access:
    """Choose how this process will reach the databases it restores."""
    container_id = own_container_id(_read(MOUNTINFO))
    try:
        if container_id is not None:
            try:
                client.containers.get(container_id)
            except NotFound:
                # A mount table that looks like Docker's, but not of this daemon's containers.
                pass
            else:
                return SharedNamespace(container_id)
        if platform != "linux":
            raise EngineError(
                "restored databases are not reachable from a Windows or macOS host "
                f"(Docker Desktop does not route container IPs): {_HOW_TO}"
            )
        info = client.info()
    except DockerException as exc:
        raise EngineError(f"Docker is not reachable ({type(exc).__name__})") from exc
    if "Docker Desktop" in str(info.get("OperatingSystem", "")):
        raise EngineError(
            f"restored databases are not reachable from the host with Docker Desktop: {_HOW_TO}"
        )
    if any("rootless" in str(option) for option in info.get("SecurityOptions") or []):
        raise EngineError(
            f"restored databases are not reachable from the host with rootless Docker: {_HOW_TO}"
        )
    return RunNetwork()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
