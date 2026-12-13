#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADP 对话接口（HTTP SSE）最小化探针 —— 定位 400 请求参数错误

逐个尝试 4 种请求组合，打印每种的状态码与返回前 300 字，
第一个成功的组合就是正确写法。

用法（仓库根目录）：
    ADP_APP_KEY=你的AppKey python3 eval/probe_app2_api.py
"""

import io
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

URL = "https://wss.lke.cloud.tencent.com/adp/v2/chat"


def read_key():
    """优先取环境变量 ADP_APP_KEY，其次读仓库根目录的 .adp_key（已 gitignore）。"""
    k = os.environ.get("ADP_APP_KEY", "").strip()
    if k:
        return k
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".adp_key")
    if os.path.exists(p):
        return io.open(p, encoding="utf-8").read().strip()
    return ""


def post(payload, timeout=120):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        URL,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(4000).decode("utf-8", "ignore")
            return r.status, body
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        return e.code, body
    except Exception as e:
        return -1, repr(e)


def base(key, text, visitor="100015179581"):
    return {
        "RequestId": str(uuid.uuid4()),
        "ConversationId": str(uuid.uuid4()),
        "AppKey": key,
        "Contents": [{"Type": "text", "Text": text}],
        "VisitorId": visitor,
        "UserId": visitor,
        "Incremental": True,
        "Stream": "enable",
    }


def main():
    key = read_key()
    if not key:
        sys.exit("缺少 AppKey：ADP_APP_KEY=xxx python3 ..., 或把 key 写进仓库根目录 .adp_key")
    print("AppKey 长度：%d，首字符 %s，末字符 %s"
          % (len(key), key[0], key[-1]))
    import re
    if len(key) < 16 or len(key) > 512 or not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
        print("！这串不像 AppKey（%d 位，含非法字符）。" % len(key))
        print("  正常 AppKey 是 143 位左右的字母数字串，以 Q 开头、以 d 结尾。")
        print("  常见误粘：把终端命令或体验页链接复制进来了。已中止，未消耗 PU。")
        return

    cases = []

    p1 = base(key, "你好")
    cases.append(("① 文档原样：数字 VisitorId + 短文本 + 流式", p1))

    p2 = base(key, "你好")
    p2["Stream"] = "disable"
    cases.append(("② 同上但 Stream=disable（非流式）", p2))

    p3 = base(key, "你好", visitor="eval-runner-app2")
    cases.append(("③ 带连字符的 VisitorId", p3))

    p4 = base(key, "你好")
    p4.pop("Incremental", None)
    cases.append(("④ 去掉 Incremental", p4))

    for title, payload in cases:
        print("\n" + "=" * 60)
        print(title)
        status, body = post(payload)
        print("HTTP", status)
        print(body[:300].replace("\n", " ⏎ "))
        if status == 200 and ("text.delta" in body or "message.done" in body):
            print(">>> 这个组合通了")
            print("\n完整请求体（去掉长文本后）：")
            show = dict(payload)
            show["AppKey"] = key[:2] + "***" + key[-2:]
            print(json.dumps(show, ensure_ascii=False, indent=2))
            return

    print("\n四种全失败。若都是 400，把上面任一完整返回贴回来；"
          "若出现 4505004，则是 AppKey 无效。")


if __name__ == "__main__":
    main()