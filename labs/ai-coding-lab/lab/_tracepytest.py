"""跑 pytest，同时记录「这次运行真正执行过哪些仓库文件」。

为什么需要它
-----------
t6_report 的 bug 是「值算错了」而不是「抛异常」：报错发生在测试文件里的
assert 上，`fmt.py` 从头到尾没抛过东西。所以 pytest 的 traceback 里
**只有测试文件自己那一帧**，拿不到 `report.py -> fmt.py` 的调用链 ——
`--stack` 对这类 bug 是空的（这是实测结论，不是实现 bug）。

但执行路径是客观存在的：`report.summarize` 确实调了 `fmt.fmt_money`。
静态地图（repo map）试过了，没用：它要求模型自己做图推理
（`report.py ← fmt`），而 7B 做的是字面匹配。

动态执行路径不一样 —— 它不是「可能相关」，是「刚刚真的跑过」。
这就是 coverage 在做的事，只是这里用 sys.settrace 自己实现，不引入新依赖
（用户磁盘只剩 18Gi，能不装就不装）。

用法
----
由 tools.run_tests 在 --exec-trace 时调起，不给人直接敲：
    python _tracepytest.py -q --no-header tests/test_report.py
输出末尾附一行，由调用方摘走并从展示给模型的文本里删掉：
    __EXEC_TRACE__{"fmt.py": 1, "report.py": 1}
"""
from __future__ import annotations

import json
import os
import sys

SENTINEL = "__EXEC_TRACE__"
ROOT = os.getcwd()
hit: dict[str, int] = {}


def _tracer(frame, event, arg):
    # 只关心「进函数」这一件事：wrong-value bug 也会有大量函数被调用，
    # 行级 trace 太慢且没额外信息（我们要的是「哪个文件跑过」，不是覆盖率）。
    if event == "call":
        fn = frame.f_code.co_filename
        if fn.startswith(ROOT):
            rel = os.path.relpath(fn, ROOT)
            if not rel.startswith("tests/") and not rel.startswith("."):
                hit[rel] = hit.get(rel, 0) + 1
    return None


def main() -> int:
    import pytest

    sys.settrace(_tracer)
    try:
        code = pytest.main(sys.argv[1:])
    finally:
        sys.settrace(None)
    print(SENTINEL + json.dumps(hit, ensure_ascii=False, sort_keys=True))
    return int(code)


if __name__ == "__main__":
    sys.exit(main())
