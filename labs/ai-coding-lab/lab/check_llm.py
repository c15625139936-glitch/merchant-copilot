"""模型体检：30 秒判断"能不能跑评测"，不要用 5 分钟的 agent 循环去试错。

检查三件事：
  1) 端点活着吗、模型在不在
  2) 模型会不会说我们的文本协议（<tool>{...}</tool>）
  3) 上下文够不够（够不够装下一个文件 + 几轮观察）

用法：
  python lab/check_llm.py
  LLM_MODEL=qwen2.5-coder:7b python lab/check_llm.py
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

BASE = os.getenv("LLM_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
MODEL = os.getenv("LLM_MODEL", "qwen2.5-coder:7b-instruct")
TOOL_RE = re.compile(r"<tool>\s*(\{.*?\})\s*</tool>", re.S)

PROBE = """你可以调用一个工具，格式必须是：
<tool>{"name": "read_file", "args": {"path": "money.py"}}</tool>

任务：读取 money.py 这个文件。请只输出那一行工具调用，不要解释。"""


def api(path, payload=None, timeout=60):
    url = f"{BASE}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.getenv('LLM_API_KEY', 'ollama')}"},
        method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        # 关键：把响应体读出来。400/404 的真实原因几乎都在 body 里，
        # 只打印状态码等于什么都没说。
        body = e.read().decode("utf-8", "replace").strip()
        raise RuntimeError(f"HTTP {e.code} — {body[:600]}") from None


def main():
    print(f"端点：{BASE}\n模型：{MODEL}\n" + "-" * 52)

    # 1) 端点与模型清单
    try:
        models = [m["id"] for m in api("/models")["data"]]
    except urllib.error.URLError as e:
        print(f"✗ 连不上端点：{e}\n  → Ollama 没启动？试：brew services restart ollama")
        return 1
    except RuntimeError as e:
        print(f"✗ 取模型列表失败：{e}")
        return 1
    print("✓ 端点活着")
    print("  可用模型：" + ", ".join(models) if models else "  （一个都没有）")
    if MODEL not in models:
        print(f"✗ 目标模型 {MODEL!r} 不在列表里")
        print("  → 换一个：LLM_MODEL=<上面某个id> python lab/check_llm.py")
        return 1
    print("✓ 目标模型就绪")

    # 2) 协议遵循能力（这是本地小模型最容易崩的地方）
    try:
        out = api("/chat/completions", {
            "model": MODEL,
            "messages": [{"role": "user", "content": PROBE}],
            "temperature": 0, "max_tokens": 200,
        }, timeout=180)["choices"][0]["message"]["content"] or ""
    except RuntimeError as e:
        print(f"✗ 推理失败：{e}")
        print("  → 400 且 body 里有 unsupported / does not support 之类字样，")
        print("    说明这个模型不是 chat 模型（embedding / rerank / 纯生成都不是 chat）。")
        print("  → 查能力：ollama show <模型名>    capabilities 里要有 \"completion\"")
        return 1
    except urllib.error.URLError as e:
        print(f"✗ 推理失败：{e}")
        return 1

    shown = out.strip().replace("\n", " ")[:160]
    m = TOOL_RE.search(out)
    if not m:
        print(f"✗ 不会说协议，原始输出：{shown}")
        print("  → 换更强的 coder 模型；或把它当成 P2 的第一个消融实验（改协议）")
        return 1
    try:
        spec = json.loads(m.group(1))
    except json.JSONDecodeError:
        print(f"✗ 有 <tool> 标签但 JSON 不合法：{shown}")
        return 1
    if spec.get("name") != "read_file":
        print(f"✗ 工具名不对：{spec.get('name')!r}")
        return 1
    print(f"✓ 会说协议：{json.dumps(spec, ensure_ascii=False)}")

    # 3) 上下文档位（不能只看"能跑"，要看够不够装）
    n_ctx = os.getenv("LLM_NUM_CTX")
    if n_ctx:
        print(f"✓ 上下文档位：{n_ctx}")
    else:
        print("!! 上下文档位：未声明 —— 模型用的是 Ollama 的默认值（2048/4096），"
              "而实测峰值 token 中位 5876、最高 14692。")
        print("   也就是说从中间某轮开始，prompt 最前面（system + 任务目标）可能已被静默截断。")
        print("   修法（二选一，选完重跑 check_llm 应看到具体数字）：")
        print("     a) 派生一个带 num_ctx 的模型：")
        print("        printf 'FROM qwen2.5-coder:7b-instruct\\nPARAMETER num_ctx 16384\\n' > Modelfile")
        print("        ollama create qwen2.5-coder:7b-lab -f Modelfile")
        print("        export LLM_MODEL=qwen2.5-coder:7b-lab LLM_NUM_CTX=16384")
        print("     b) 新版 Ollama 可用环境变量：export OLLAMA_CONTEXT_LENGTH=16384（重启服务后生效）")
    print("-" * 52)
    print("体检通过，可以跑：python lab/evalrun.py --task t1_textstat --verbose")
    return 0


if __name__ == "__main__":
    sys.exit(main())
