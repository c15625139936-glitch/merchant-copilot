"""文本统计小工具。"""


def word_count(text: str) -> int:
    return len(text.split())


def avg_word_length(text: str) -> float:
    """平均词长 = 所有字符数 / 词数。"""
    words = text.split()
    total = sum(len(w) for w in words)
    return total / len(text)


def longest_word(text: str) -> str:
    words = text.split()
    return max(words, key=len) if words else ""
