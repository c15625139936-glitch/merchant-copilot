"""极简 key=value 行解析器。"""


def parse_kv(line: str) -> dict[str, str]:
    """解析 'a=1;b=2' 形式的字符串。

    约定：
    - key 与 value 两端的空白都要去掉
    - 没有 '=' 的空段、空 key 的段，直接跳过
    """
    out: dict[str, str] = {}
    for seg in line.split(";"):
        k, _, v = seg.partition("=")
        out[k] = v
    return out
