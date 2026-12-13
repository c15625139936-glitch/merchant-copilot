#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用 2 单发测试：改完节点结构后用这个验一次，只花 1 次调用。

用法（仓库根目录）：
    ADP_APP_KEY=你的AppKey python3 eval/test_app2_once.py
    ADP_APP_KEY=你的AppKey python3 eval/test_app2_once.py 3   # 用评测集第 4 条

输出：事件分布、回复长度、回复全文、工作流状态、token 消耗。
回复长度 > 0 即代表结束节点输出成功回送到了对话层。
"""

import collections
import csv
import io
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_app2_via_api import build_payload, read_key, URL  # noqa: E402


def run_repeat(key, q, times):
    """同一输入连跑多次，观察分类是否稳定。"""
    import re
    print("稳定性检查：同一输入连跑 %d 次\n" % times)
    seen = []
    for k in range(1, times + 1):
        text, _ = call_api(key, q)
        sev = re.search(r"严重度 3 条目数[:：]\s*(\d+)", text or "")
        cat = re.findall(r"\|\s*(quality|logistics|description|service|price)\s*\|\s*(\d+)\s*\|", text or "")
        dist = " ".join("%s%s" % (c[:4], n) for c, n in cat) or "解析失败"
        ids = re.findall(r"R\d+｜", text or "")
        print("第 %d 次：%4d 字  严重度3=%s  分布 %s  条目 %s"
              % (k, len(text or ""), sev.group(1) if sev else "缺", dist, "".join(i[:-1] + " " for i in ids).strip()))
        seen.append((sev.group(1) if sev else "缺", dist))
    uniq = set(seen)
    print()
    if len(uniq) == 1:
        print(">>> %d 次结果完全一致，判定稳定" % times)
    else:
        print(">>> %d 次出现 %d 种不同结果，判定不稳定 —— 优先降 temperature 而不是继续改提示词" % (times, len(uniq)))


def call_api(key, q):
    payload = build_payload(key, q, str(uuid.uuid4()), str(uuid.uuid4()))
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )
    deltas, done = [], None
    with urllib.request.urlopen(req, timeout=300) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body in ("", "[DONE]"):
                continue
            try:
                o = json.loads(body)
            except Exception:
                continue
            t = o.get("Type", "")
            if t == "text.delta":
                deltas.append(o.get("Text", ""))
            elif t == "text.replace":
                deltas = [o.get("Text", "")]
            elif t == "message.done":
                cs = (o.get("Message") or {}).get("Contents") or []
                done = "".join(c.get("Text", "") for c in cs if c.get("Type") == "text")
    return (done if done is not None else "".join(deltas)), None


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)

    key = read_key()
    if not key:
        sys.exit("缺少 AppKey：ADP_APP_KEY=xxx python3 ..., 或把 key 写进仓库根目录 .adp_key")

    idx = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    repeat = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rows = list(csv.DictReader(io.open("eval/adp_eval_app2.csv", encoding="utf-8-sig")))
    q = rows[idx]["query"]
    print("用例 #%d，输入 %d 字" % (idx + 1, len(q)))

    if repeat > 1:
        run_repeat(key, q, repeat)
        return

    payload = build_payload(key, q, str(uuid.uuid4()), str(uuid.uuid4()))
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    types = collections.Counter()
    deltas, done, comp, errs = [], None, None, []
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            for raw in r:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body in ("", "[DONE]"):
                    continue
                try:
                    o = json.loads(body)
                except Exception:
                    continue
                t = o.get("Type", "")
                types[t] += 1
                if t == "text.delta":
                    deltas.append(o.get("Text", ""))
                elif t == "text.replace":
                    deltas = [o.get("Text", "")]
                elif t == "message.done":
                    cs = (o.get("Message") or {}).get("Contents") or []
                    done = "".join(c.get("Text", "") for c in cs if c.get("Type") == "text")
                elif t == "response.completed":
                    comp = o
                elif t == "error":
                    errs.append(o)
    except urllib.error.HTTPError as e:
        sys.exit("HTTP %s：%s" % (e.code, e.read().decode("utf-8", "ignore")[:300]))

    text = done if done is not None else "".join(deltas)
    print("事件分布：%s" % dict(types))

    if comp:
        R = comp.get("Response") or {}
        print("对话状态：%s / %s" % (R.get("Status"), R.get("StatusDesc")))
        for x in R.get("Procedures") or []:
            print("  节点：%s  %s  %s" % (x.get("Name"), x.get("Status"), x.get("Type")))
        print("Token：%s" % (R.get("StatInfo") or {}))
        for m in R.get("Messages") or []:
            cs = m.get("Contents")
            print("  消息 %s → Contents %s"
                  % (m.get("Type"), "空" if not cs else "%d 项" % len(cs)))
    if errs:
        print("错误事件：%s" % json.dumps(errs, ensure_ascii=False)[:400])

    print("─" * 50)
    if text:
        print("回复 %d 字，全文：" % len(text))
        print(text)
        print("─" * 50)
        print(">>> 通了：结束节点输出已回送到对话层")
    else:
        print("回复 0 字 —— 这一版结构仍未把输出映射到对话消息。")


if __name__ == "__main__":
    main()