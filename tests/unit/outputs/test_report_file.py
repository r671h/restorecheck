import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from restorecheck.checks.results import RunResult
from restorecheck.report import to_json, write_report
from tests.unit.outputs.samples import RUN, T0

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[3] / "docs" / "report.schema.json").read_text(
        encoding="utf-8"
    )
)


def _validate(document: dict[str, Any]) -> None:
    jsonschema.Draft202012Validator(
        SCHEMA, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    ).validate(document)


def test_schema_is_valid_draft_2020_12() -> None:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("run", [RUN, RunResult("r", T0, T0)], ids=["three-targets", "empty"])
def test_report_matches_its_schema(run: RunResult) -> None:
    _validate(to_json(run))


def test_schema_rejects_a_broken_report() -> None:
    document = to_json(RUN)
    document["targets"][0]["status"] = "maybe"
    with pytest.raises(jsonschema.ValidationError):
        _validate(document)


def test_report_carries_history_fields() -> None:
    shop, _billing, wiki = to_json(RUN)["targets"]
    assert shop["previous_status"] == "failed"
    assert shop["last_success_at"] == "2026-12-02T04:00:55+00:00"
    assert wiki["last_success_at"] is None


def test_report_file_is_the_json_document(tmp_path: Path) -> None:
    path = tmp_path / "reports" / "last-report.json"
    write_report(RUN, path)
    assert json.loads(path.read_text(encoding="utf-8")) == to_json(RUN)
    assert [p.name for p in path.parent.iterdir()] == ["last-report.json"]


def test_failed_write_keeps_the_previous_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "last-report.json"
    write_report(RunResult("old", T0, T0), path)
    before = path.read_bytes()

    def fail(self: Path, target: Path) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="No space left"):
        write_report(RUN, path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["last-report.json"]
