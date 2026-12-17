from stable import is_blank, slugify, truncate


def test_slugify():
    assert slugify("Hello World!") == "hello-world"


def test_slugify_empty():
    assert slugify("!!!") == "untitled"


def test_is_blank():
    assert is_blank("")
    assert is_blank("   ")
    assert not is_blank("x")


def test_truncate():
    assert truncate("abcdef", 3) == "ab…"
    assert truncate("ab", 5) == "ab"
