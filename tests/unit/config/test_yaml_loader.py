import pytest

from restorecheck.config.yaml_loader import parse_yaml
from restorecheck.errors import ConfigError


@pytest.mark.parametrize("word", ["on", "off", "yes", "no", "On", "NO", "y", "n", "Yes"])
def test_yaml_1_1_boolean_words_stay_strings(word: str) -> None:
    assert parse_yaml(f"{word}: {word}\n", "c.yaml") == {word: word}


def test_spec_notifications_key_is_a_string() -> None:
    assert parse_yaml("notifications:\n  on: failure\n", "c.yaml") == {
        "notifications": {"on": "failure"}
    }


def test_true_and_false_are_booleans() -> None:
    assert parse_yaml("a: true\nb: False\nc: TRUE\n", "c.yaml") == {
        "a": True,
        "b": False,
        "c": True,
    }


def test_numbers_and_null_are_unchanged() -> None:
    assert parse_yaml("a: 1\nb: 1.5\nc: '1'\nd: null\n", "c.yaml") == {
        "a": 1,
        "b": 1.5,
        "c": "1",
        "d": None,
    }


def test_duplicate_keys_are_rejected_with_their_position() -> None:
    with pytest.raises(ConfigError, match=r"^c\.yaml:3:1: .*found duplicate key 'a'$"):
        parse_yaml("a: 1\nb: 2\na: 3\n", "c.yaml")


def test_nested_duplicate_keys_are_rejected() -> None:
    with pytest.raises(ConfigError, match="found duplicate key 'x'"):
        parse_yaml("outer:\n  x: 1\n  x: 2\n", "c.yaml")


def test_merge_keys_still_work() -> None:
    text = "base: &base {x: 1, y: 2}\nchild:\n  <<: *base\n  y: 3\n"
    assert parse_yaml(text, "c.yaml") == {"base": {"x": 1, "y": 2}, "child": {"x": 1, "y": 3}}


def test_syntax_error_names_the_position_without_quoting_content() -> None:
    text = "a: 1\nb: [unclosed\npassword: hunter2\n"
    with pytest.raises(ConfigError, match=r"^c\.yaml:\d+:\d+: ") as error:
        parse_yaml(text, "c.yaml")
    assert "hunter2" not in str(error.value)


def test_unhashable_keys_are_reported() -> None:
    with pytest.raises(ConfigError, match="unhashable key"):
        parse_yaml("? [a, b]\n: 1\n", "c.yaml")


def test_unreadable_characters_are_reported_without_detail() -> None:
    with pytest.raises(ConfigError, match=r"^c\.yaml: invalid YAML$"):
        parse_yaml("a: \x00\n", "c.yaml")


def test_empty_document_is_none() -> None:
    assert parse_yaml("", "c.yaml") is None
