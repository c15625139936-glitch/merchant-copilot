"""旧版格式化，只在历史脚本里用，新代码请用 fmt.py。"""


def fmt_money(x) -> str:
    return "￥" + f"{x:.2f}"
