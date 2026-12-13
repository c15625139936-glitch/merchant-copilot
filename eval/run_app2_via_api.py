#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用 2（TEST-差评洞察流水线）· 经 ADP 对话接口（HTTP SSE）取回复

背景：平台体验页与评测通道返回的 Contents 恒为空（见 docs/08 第九节），
工作流本身执行成功，所以改用 API 直连，拿工作流原始输出。

接口：POST https://wss.lke.cloud.tencent.com/adp/v2/chat
      AppKey 放在请求体里，不需要鉴权 header（见官方文档 1759/129202）。

用法（仓库根目录）：

    ADP_APP_KEY=你的AppKey python3 eval/run_app2_via_api.py

可选环境变量：

    ADP_IN    评测集路径，默认 eval/adp_eval_app2.csv
    ADP_OUT   输出路径，默认 eval/app2_api_raw.csv
    ADP_DRY   设为 1 时只打印第一个请求体，不发请求
"""

import csv
import io
import json
import os
import sys
import time
import urllib.request
import uuid

URL = "https://wss.lke.cloud.tencent.com/adp/v2/chat"

# 访客与用户标识：固定值即可，避免每轮新建身份影响 PU 计量
USER_ID = "eval-runner-app2"


def new_id():
    """RequestId / ConversationId 要求 32-64 位、^[a-zA-Z0-9_-]{32,64}$。"""
    return str(uuid.uuid4())


def read_key():
    """优先取环境变量 ADP_APP_KEY，其次读仓库根目录的 .adp_key（已 gitignore）。"""
    k = os.environ.get("ADP_APP_KEY", "").strip()
    if k:
        return k
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".adp_key")
    if os.path.exists(p):
        v = io.open(p, encoding="utf-8").read().strip()
        import re
        if len(v) < 16 or not re.fullmatch(r"[A-Za-z0-9_\-]+", v):
            print("！.adp_key 内容不像 AppKey（%d 位，开头「%s」）。" % (len(v), v[:12]))
            print("  大概又把别的命令或链接存进去了。请重新写入：")
            print("  pbpaste > ~/merchant-copilot/.adp_key   # 先点网页上 key 右侧的「复制」")
            return ""
        return v
    return ""


def build_payload(app_key, text, conv_id, req_id):
    return {
        "RequestId": req_id,
        "ConversationId": conv_id,
        "AppKey": app_key,
        "VisitorId": USER_ID,
        "UserId": USER_ID,
        "Contents": [{"Type": "text", "Text": text}],
        "Incremental": True,
        "Stream": "enable",
    }


def read_sse(resp):
    """解析 SSE：累计 text.delta，message.done 里的完整文本优先。

    返回 (text, error_msg)。
    """
    deltas = []
    final = None
    err = None
    for raw in resp:
        line = raw.decode("utf-8", "ignore").strip()
        if not line or line.startswith("event:") or not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body in ("", "[DONE]"):
            continue
        try:
            obj = json.loads(body)
        except Exception:
            continue

        typ = obj.get("Type", "")

        if typ == "text.delta":
            t = obj.get("Text")
            if isinstance(t, str):
                deltas.append(t)

        elif typ == "text.replace":
            # 平台修正已输出内容时发这个事件，整体替换
            t = obj.get("Text")
            if isinstance(t, str):
                deltas = [t]

        elif typ == "message.done":
            contents = (obj.get("Message") or {}).get("Contents") or []
            texts = [c.get("Text", "") for c in contents if c.get("Type") == "text"]
            if any(texts):
                final = "".join(texts)

        elif typ in ("error", "response.failed"):
            err = json.dumps(obj, ensure_ascii=False)[:400]

    if err and not final and not deltas:
        return "", err
    return (final if final is not None else "".join(deltas)), err


def call_once(app_key, text, timeout=180):
    conv_id = new_id()
    req_id = new_id()
    payload = build_payload(app_key, text, conv_id, req_id)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        URL,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return read_sse(resp)


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)

    app_key = read_key()
    in_path = os.environ.get("ADP_IN") or "eval/adp_eval_app2.csv"
    out_path = os.environ.get("ADP_OUT") or "eval/app2_api_raw.csv"
    dry = os.environ.get("ADP_DRY") == "1"

    rows = list(csv.DictReader(io.open(in_path, encoding="utf-8-sig")))
    if not rows:
        sys.exit("评测集为空：%s" % in_path)

    if dry:
        print("URL:", URL)
        p = build_payload(app_key or "<AppKey>", rows[0]["query"], new_id(), new_id())
        p["Contents"][0]["Text"] = p["Contents"][0]["Text"][:120] + "…"
        print(json.dumps(p, ensure_ascii=False, indent=2))
        return

    if not app_key:
        sys.exit("缺少 AppKey：ADP_APP_KEY=xxx python3 ..., 或把 key 写进仓库根目录 .adp_key")

    out = io.open(out_path, "w", encoding="utf-8-sig", newline="")
    w = csv.writer(out)
    w.writerow(["query", "response"])

    ok = 0
    for i, r in enumerate(rows, 1):
        q = r["query"]
        t0 = time.time()
        try:
            text, err = call_once(app_key, q)
            status = "ok" if text else ("empty" if not err else "err")
        except Exception as e:
            text, err, status = "", str(e), "fail"
        cost = time.time() - t0
        print("[%d/%d] %-5s %5.1fs  回复 %d 字%s"
              % (i, len(rows), status, cost, len(text), ("  " + err[:120]) if err else ""))
        w.writerow([q, text])
        out.flush()
        if text:
            ok += 1

    out.close()
    print("─" * 40)
    print("有回复 %d / %d 条，已写入 %s" % (ok, len(rows), out_path))
    if ok == 0:
        print("提示：回复全空说明接口这层也没拿到输出，需回头核对 AppKey 归属或应用发布状态。")


if __name__ == "__main__":
    main()