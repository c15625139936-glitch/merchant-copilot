from parser import parse_kv


def test_simple():
    assert parse_kv("a=1;b=2") == {"a": "1", "b": "2"}


def test_whitespace_trimmed():
    assert parse_kv(" a = 1 ; b = 2 ") == {"a": "1", "b": "2"}


def test_empty_segments_ignored():
    assert parse_kv("a=1;;  ;") == {"a": "1"}


def test_value_with_equals():
    assert parse_kv("token=abc=def") == {"token": "abc=def"}


def test_empty_key_ignored():
    assert parse_kv("=oops;a=1") == {"a": "1"}
