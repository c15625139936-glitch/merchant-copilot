#!/usr/bin/env python3
"""核对知识库文档与黄金集 must_cite 的覆盖关系。

用法：python3 eval/check_kb_coverage.py
规则：黄金集里每条的 must_cite 必须有同名文档；知识库里每份文档至少被一条用到。
"""
import csv, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KB = ROOT / "kb"
GS = ROOT / "eval" / "golden_set.csv"

def main():
    docs = {p.stem for p in KB.glob("*.md") if p.name != "README.md"}
    rows = [r for r in csv.DictReader(GS.open(encoding="utf-8")) if r["id"].startswith("E0")
            and 1 <= int(r["id"][1:]) <= 20]

    missing, used = [], set()
    for r in rows:
        for name in [x.strip() for x in r["must_cite"].split("；") if x.strip()]:
            used.add(name)
            if name not in docs:
                missing.append(f"{r['id']} 需要《{name}》，知识库中没有")

    unused = sorted(docs - used)
    print(f"知识库文档 {len(docs)} 份，黄金集 qa 条目 {len(rows)} 条")
    print(f"缺失文档：{len(missing)}")
    for m in missing: print("  ✗", m)
    print(f"未被引用文档：{len(unused)}")
    for u in unused: print("  ·", u)
    ok = not missing and not unused
    print("\n结果：" + ("覆盖完整，可以导入评测" if ok else "存在缺口，导入后会有题拿不到出处"))
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
