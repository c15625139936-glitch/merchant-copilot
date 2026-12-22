#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云 Mall 项目自检：规范 + 进度 + 文档完整度。用法 python3 tools/check_mall.py"""
import os, re, glob, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
rows = []

def add(level, item, detail=""):
    rows.append((level, item, detail))

def read(p):
    try:
        return open(p, encoding="utf-8").read()
    except Exception:
        return ""

# 1 路由三级
routes = read("admin/config/routes.ts")
paths = re.findall(r"path:\s*'([^']+)'", routes)
comp_paths = [p for p in paths if p.count("/") >= 3]
add("PASS" if comp_paths else "FAIL", "管理端路由三级",
    "共 %d 个三级路由：%s" % (len(comp_paths), comp_paths[:3]))

# 2 页面/组件命名
bad_page = [p for p in glob.glob("admin/src/pages/**/", recursive=True)
            if os.path.basename(p.rstrip("/")) and not re.fullmatch(r"[a-z][a-zA-Z0-9-]*", os.path.basename(p.rstrip("/")))]
add("PASS" if not bad_page else "WARN", "页面目录小驼峰", str(bad_page))
SKIP = {"components", "biz"}
bad_comp = [p for p in glob.glob("admin/src/components/**/", recursive=True)
            if os.path.basename(p.rstrip("/")) not in SKIP
            and not re.fullmatch(r"[A-Z][A-Za-z0-9]*", os.path.basename(p.rstrip("/")))]
add("PASS" if not bad_comp else "WARN", "通用组件目录大驼峰", str(bad_comp))

# 3 埋点必须走封装
direct = []
for f in glob.glob("miniapp/src/**/*.*", recursive=True):
    if f.endswith(("track.ts",)):
        continue
    if "srInstance.track" in read(f) or "app.sr.track" in read(f):
        direct.append(f)
add("PASS" if not direct else "FAIL", "埋点只走 utils/track.ts", str(direct))

# 4 catch 必须 console.error
miss = []
for f in glob.glob("miniapp/src/**/*.*", recursive=True) + glob.glob("admin/src/**/*.*", recursive=True):
    src = read(f)
    for m in re.finditer(r"catch\s*\([^)]*\)\s*\{", src):
        seg = src[m.end(): m.end() + 200]
        if "console.error" not in seg and "reportError" not in seg and "report(" not in seg:
            miss.append("%s@%d" % (f, src[:m.start()].count("\n") + 1))
add("PASS" if not miss else "FAIL", "catch 内必须 console.error/上报", str(miss[:5]))

# 5 extrenJson 约束
edit = read("admin/src/pages/decoration/home-edit/useConfigEdit.ts")
ok_ext = "extrenJson" in read("admin/src/pages/decoration/home-edit/index.tsx") or "extrenJson" in edit
add("PASS" if ok_ext else "WARN", "装修新配置写 extrenJson", "未提 extrenJson 就会被后端打回")

# 6 主包预算（占位：源码体积）
size = sum(os.path.getsize(f) for f in glob.glob("miniapp/src/**/*.*", recursive=True))
add("PASS" if size < 2 * 1024 * 1024 else "FAIL", "主包源码体积", "%.0f KB / 2048 KB（真实以 build 产物 dist 计）" % (size / 1024))
if "subPackages: [" in read("miniapp/src/app.config.ts") and "TODO(关5)" in read("miniapp/src/app.config.ts"):
    add("WARN", "分包方案", "app.config.ts 里 subPackages 仍是 TODO(关5)")

# 7 进度
todo3 = sum(read(f).count("TODO(关3") for f in glob.glob("miniapp/src/**/*.*", recursive=True))
todo4 = sum(read(f).count("TODO(关4") for f in glob.glob("admin/src/**/*.*", recursive=True))
add("PASS" if todo3 == 0 else "WARN", "关 3 小程序 TODO 剩余", "%d 处" % todo3)
add("PASS" if todo4 == 0 else "WARN", "关 4 管理端 TODO 剩余", "%d 处" % todo4)

# 8 文档
for i, name in [(1, "01_订单链路.md"), (2, "02_需求拆解.md"), (3, "03_兜底矩阵.md"),
                (4, "04_装修与券扩展.md"), (5, "05_埋点与性能.md"), (6, "06_架构与交接.md")]:
    p = os.path.join(".", name)
    if not os.path.exists(p):
        add("WARN", "文档 %s" % name, "未创建")
    else:
        txt = read(p)
        add("PASS" if len(txt) > 400 else "WARN", "文档 %s" % name, "%d 字符" % len(txt))

w = max(len(r[1]) for r in rows)
for lv, item, detail in rows:
    print("%-4s %s  %s" % (lv, item.ljust(w - len(item.encode('gbk', 'ignore')) + len(item)), detail))
fails = sum(1 for r in rows if r[0] == "FAIL")
print("\nFAIL %d 项 / WARN %d 项" % (fails, sum(1 for r in rows if r[0] == "WARN")))
sys.exit(1 if fails else 0)
