"""The monitoring bundle refers only to metrics restorecheck exports, and keeps its conventions."""

import json
import re
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
import yaml
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families

from restorecheck.serve.daemon import Daemon
from restorecheck.state import StateStore
from tests.unit.outputs.samples import ERROR, FAILED, PASSED, RUN
from tests.unit.serve.helpers import FakeClock, FakeDocker, FakeWakeup, make_config

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "monitoring" / "prometheus" / "alerts.yml"
DASHBOARD = ROOT / "monitoring" / "grafana" / "restorecheck.json"
METRIC_NAME = re.compile(r"\brestorecheck_[a-z_]+")
# JSON and YAML documents are untyped; the tests check their shape themselves.
Document = dict[str, Any]


def _exported() -> set[str]:
    """Every series name serve exports once each kind of result has been recorded."""
    clock = FakeClock()
    daemon = Daemon(
        config=make_config({"name": "shop"}),
        config_path=Path("restorecheck.yaml"),
        environ={},
        tz=ZoneInfo("UTC"),
        clock=clock,
        state=StateStore.disabled(),
        wakeup=FakeWakeup(clock),
        docker=FakeDocker(),
        execute=lambda target, run_id: RUN,
    )
    for result in (PASSED, FAILED, ERROR):
        daemon.metrics.record(result)
    daemon.metrics.notification_failed("slack")
    text = generate_latest(daemon.metrics.registry).decode()
    return {
        sample.name for family in text_string_to_metric_families(text) for sample in family.samples
    }


def _rules() -> list[Document]:
    document = cast("Document", yaml.safe_load(RULES.read_text(encoding="utf-8")))
    return [rule for group in document["groups"] for rule in group["rules"]]


def _dashboard() -> Document:
    return cast("Document", json.loads(DASHBOARD.read_text(encoding="utf-8")))


@pytest.mark.parametrize("path", [RULES, DASHBOARD], ids=["rules", "dashboard"])
def test_only_exported_metrics_are_used(path: Path) -> None:
    used = set(METRIC_NAME.findall(path.read_text(encoding="utf-8")))
    assert used, "no restorecheck metric found"
    assert used - _exported() == set()


def test_the_alerts_of_the_spec_exist() -> None:
    names = {rule["alert"] for rule in _rules()}
    assert names == {
        "RestoreCheckFailed",
        "RestoreCheckError",
        "BackupTooOld",
        "NoSuccessfulRestoreIn48h",
        "RestoreCheckNotRunning",
    }


def test_every_alert_has_a_severity_and_a_runbook() -> None:
    for rule in _rules():
        assert rule["labels"]["severity"] in {"critical", "warning"}, rule["alert"]
        assert set(rule["annotations"]) == {"summary", "description", "runbook"}, rule["alert"]


def test_the_dashboard_is_portable() -> None:
    dashboard = _dashboard()
    # Links and provisioning refer to the uid; it must not change.
    assert dashboard["uid"] == "restorecheck"
    panels = dashboard["panels"]
    assert len({panel["id"] for panel in panels}) == len(panels)
    for panel in panels:
        # The data source is a variable, so the dashboard imports into any Grafana.
        assert panel["datasource"]["uid"] == "${datasource}", panel["title"]
        for query in panel["targets"]:
            assert query["datasource"]["uid"] == "${datasource}", panel["title"]
    variables = {variable["name"] for variable in dashboard["templating"]["list"]}
    assert variables == {"datasource", "target"}


def test_every_query_selects_the_chosen_targets() -> None:
    for panel in _dashboard()["panels"]:
        for query in panel["targets"]:
            expr = query["expr"]
            # The notification counter has no target label.
            if "notification_errors" not in expr:
                assert 'target=~"$target"' in expr, panel["title"]


@pytest.mark.parametrize(
    ("bundle", "copy"),
    [
        (RULES, ROOT / "charts" / "restorecheck" / "files" / "alerts.yml"),
        (DASHBOARD, ROOT / "charts" / "restorecheck" / "files" / "restorecheck.json"),
    ],
    ids=["rules", "dashboard"],
)
def test_the_chart_ships_the_monitoring_bundle_unchanged(bundle: Path, copy: Path) -> None:
    # Helm reads files inside the chart only, so the chart keeps copies; cp the bundle over them.
    assert copy.read_bytes() == bundle.read_bytes()
