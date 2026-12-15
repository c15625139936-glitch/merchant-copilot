"""把仓库结构压成一段可读摘要，塞进 system prompt。

Aider 的 repo map 用 tree-sitter 抽语法树、再用 PageRank 按相关性裁剪；这里只有
七八个文件、几十行，用 ast 抽顶层定义 + import 边就够。**重要的不是"实现得像不像
Aider"，而是"它能不能因此少走一跳"。**

为什么需要它（t6_report 十次全废的实测）：

    7  read_file  tests/test_report.py
       -> 第 1 行：from report import summarize
    8  edit_file  money.py          ← 读到了这条线索，还是回去改 money.py

十次运行里 report.py 出现 0 次、fmt.py 出现 0 次、search 用过 0 次。
它不是"没找到"，是**从没去找**——读到 import 之后不知道该跟过去。

repo map 就是替它把这一步连上：把 `report.py` 有三个函数、`report.py imports fmt`
直接摆到它眼前。
"""
import ast
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", "tests", "sandbox", ".pytest_cache"}


def _sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """签名只用参数名 + 默认值，不展开注解——注解对定位没帮助，还占长度。"""
    a = fn.args
    parts = [x.arg for x in a.posonlyargs + a.args]
    if a.vararg:
        parts.append("*" + a.vararg.arg)
        parts += [x.arg for x in a.kwonlyargs]
    elif a.kwonlyargs:
        parts.append("*")
        parts += [x.arg for x in a.kwonlyargs]
    for x, d in zip(a.args[len(a.args) - len(a.defaults):], a.defaults):
        try:
            parts[parts.index(x.arg)] = f"{x.arg}={ast.unparse(d)}"
        except (ValueError, IndexError):
            pass
    return f"{fn.name}({', '.join(parts)})"


def build(root: str | Path, max_chars: int = 1600) -> str:
    root = Path(root)
    blocks: list[str] = []
    for p in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        rel = p.relative_to(root).as_posix()
        try:
            tree = ast.parse(p.read_text(errors="replace"))
        except SyntaxError:
            blocks.append(f"{rel}（当前有语法错误，编译不过）")
            continue
        imports, defs = [], []
        for node in tree.body:
            if isinstance(node, ast.Import):
                imports += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                imports.append(node.module or "")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.append("  def " + _sig(node))
            elif isinstance(node, ast.ClassDef):
                methods = [n.name for n in node.body
                           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                defs.append(f"  class {node.name}" + (f"({', '.join(methods)})" if methods else ""))
        head = rel
        if imports:
            head += "  ← " + ", ".join(sorted(set(i for i in imports if i)))
        blocks.append(head + ("\n" + "\n".join(defs) if defs else ""))

    # 测试文件单独列，提醒它这些是需求说明书、不许改
    tests = sorted(p.relative_to(root).as_posix() for p in root.rglob("tests/test_*.py")
                   if "tests" in p.parts)
    body = "\n".join(blocks)
    if tests:
        body += "\n\ntests/（需求说明书，一个字符都不能改）：" + "、".join(t.split("/")[-1] for t in tests)
    return body[:max_chars]
