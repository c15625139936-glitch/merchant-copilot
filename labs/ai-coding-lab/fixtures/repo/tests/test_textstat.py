from textstat import avg_word_length, longest_word, word_count


def test_word_count():
    assert word_count("a bb ccc") == 3


def test_avg_word_length():
    # 4 个字符、2 个词 -> 平均词长 2.0
    assert avg_word_length("ab cd") == 2.0


def test_avg_word_length_long():
    # hello(5) + big(3) + world(5) = 13 个字符、3 个词 -> 约 4.333
    assert round(avg_word_length("hello big world"), 3) == 4.333


def test_longest_word():
    assert longest_word("a bbb cc") == "bbb"
    assert longest_word("") == ""
