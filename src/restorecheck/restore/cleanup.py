"""Removing leftovers of earlier runs: containers, networks and volumes labelled as managed.

A run removes what it created in ``finally``; leftovers only remain when the process was killed or
Docker failed during the removal. ``serve`` also removes the resources of restores still running
when its shutdown grace period ends, which makes their ``docker exec`` return.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from docker import DockerClient
from docker.errors import DockerException, NotFound
from requests.exceptions import RequestException

from restorecheck.errors import EngineError
from restorecheck.restore.docker_engine import MANAGED_LABEL, RUN_ID_LABEL

Filters = dict[str, str | list[str] | bool]

_FILTER: Final[Filters] = {"label": f"{MANAGED_LABEL}=true"}

Kind = Literal["container", "network", "volume"]


@dataclass(frozen=True)
class Leftover:
    kind: Kind
    name: str
    created: datetime | None


def find_leftovers(
    client: DockerClient, *, now: datetime, older_than: timedelta | None = None
) -> list[Leftover]:
    """Managed resources, oldest first within each kind; with ``older_than`` only older ones."""
    found = _find(client, _FILTER)
    if older_than is None:
        return found
    cutoff = now - older_than
    # Without a creation time a resource is kept: it might belong to a restore that is running.
    return [item for item in found if item.created is not None and item.created <= cutoff]


def remove_runs(client: DockerClient, run_ids: Iterable[str]) -> list[str]:
    """Remove everything the given runs created; returns a message per failed removal."""
    found: list[Leftover] = []
    for run_id in run_ids:
        # A list of labels must all match.
        found += _find(client, {"label": [f"{MANAGED_LABEL}=true", f"{RUN_ID_LABEL}={run_id}"]})
    # Containers first: a network or volume in use cannot be removed.
    order: dict[Kind, int] = {"container": 0, "network": 1, "volume": 2}
    return remove_leftovers(client, sorted(found, key=lambda item: order[item.kind]))


def remove_leftovers(client: DockerClient, leftovers: Iterable[Leftover]) -> list[str]:
    """Remove the given resources; returns a message for each one that could not be removed."""
    failures: list[str] = []
    for item in leftovers:
        try:
            if item.kind == "container":
                client.containers.get(item.name).remove(force=True, v=True)
            elif item.kind == "network":
                client.networks.get(item.name).remove()
            else:
                client.volumes.get(item.name).remove(force=True)
        except NotFound:
            continue
        except (DockerException, RequestException) as exc:
            failures.append(f"could not remove {item.kind} {item.name} ({type(exc).__name__})")
    return failures


def _find(client: DockerClient, filters: Filters) -> list[Leftover]:
    try:
        return [
            *(
                Leftover("container", c.name or c.id or "?", _created(c.attrs.get("Created")))
                for c in client.containers.list(all=True, filters=filters)
            ),
            *(
                Leftover("network", n.name or n.id or "?", _created(n.attrs.get("Created")))
                for n in client.networks.list(filters=filters)
            ),
            *(
                Leftover("volume", v.name or v.id or "?", _created(v.attrs.get("CreatedAt")))
                for v in client.volumes.list(filters=filters)
            ),
        ]
    except (DockerException, RequestException) as exc:
        raise EngineError(f"Docker is not reachable ({type(exc).__name__})") from exc


def _created(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        # Docker reports times like 2026-12-01T10:00:00.123456789Z.
        return datetime.fromisoformat(value)
    except ValueError:
        return None
