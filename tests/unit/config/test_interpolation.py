import pytest

from restorecheck.config.interpolation import interpolate
from restorecheck.config.problems import Problem

SYNTAX_HELP = "invalid variable reference: use ${NAME} or ${NAME:-default}, or $${ for a literal ${"


def _value(text: str, environ: dict[str, str]) -> object:
    data, problems = interpolate({"key": text}, environ)
    assert problems == []
    assert isinstance(data, dict)
    return data["key"]


@pytest.mark.parametrize(
    ("text", "environ", "expected"),
    [
        ("${A}", {"A": "1"}, "1"),
        ("x-${A}-y", {"A": "1"}, "x-1-y"),
        ("${A}${B}", {"A": "1", "B": "2"}, "12"),
        ("${A:-fallback}", {}, "fallback"),
        ("${A:-fallback}", {"A": ""}, "fallback"),
        ("${A:-fallback}", {"A": "set"}, "set"),
        ("${A:-}", {}, ""),
        ("${A}", {"A": ""}, ""),
        ("${URL:-http://minio:9000}", {}, "http://minio:9000"),
        ("$${A}", {}, "${A}"),
        ("cost: $5", {}, "cost: $5"),
        ("no references", {}, "no references"),
    ],
)
def test_substitution(text: str, environ: dict[str, str], expected: str) -> None:
    assert _value(text, environ) == expected


def test_keys_and_non_strings_are_left_alone() -> None:
    document = {"${A}": "v", "n": 5, "b": True, "f": 1.5, "none": None}
    data, problems = interpolate(document, {"A": "x"})
    assert problems == []
    assert data == document


def test_every_missing_variable_is_reported_with_its_path() -> None:
    document = {
        "targets": [{"source": {"endpoint_url": "${S3_ENDPOINT}"}}],
        "notifications": {"slack": {"webhook_url": "${SLACK}"}},
    }
    _data, problems = interpolate(document, {})
    assert problems == [
        Problem(
            ("targets", 0, "source", "endpoint_url"),
            "environment variable S3_ENDPOINT is not set",
        ),
        Problem(("notifications", "slack", "webhook_url"), "environment variable SLACK is not set"),
    ]


def test_problems_never_contain_values() -> None:
    _data, problems = interpolate({"dsn": "${PASSWORD}@${MISSING}"}, {"PASSWORD": "hunter2"})
    assert [problem.message for problem in problems] == ["environment variable MISSING is not set"]
    assert all("hunter2" not in problem.message for problem in problems)


@pytest.mark.parametrize("text", ["${", "x ${A", "${}", "${1A}", "${A-x}", "${A:x}", "${ A }"])
def test_malformed_references_are_problems(text: str) -> None:
    data, problems = interpolate({"key": text}, {"A": "1"})
    assert problems == [Problem(("key",), SYNTAX_HELP)]
    assert data == {"key": text}


def test_non_string_keys_appear_in_paths() -> None:
    _data, problems = interpolate({1: "${X}", 2.5: "${Y}"}, {})
    assert [problem.location for problem in problems] == [(1,), ("2.5",)]
