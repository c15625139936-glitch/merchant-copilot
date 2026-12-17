"""最小可运行的 coding agent：一个循环 + 五个工具 + 上下文预算。

刻意不用原生 function calling，改用【文本协议】：
  <tool>{"name": "...", "args": {...}}</tool>
  <final>...</final>
原因：任何本地小模型都能跑，出问题一眼能看出来。换成原生 tool calling
将是你在 P2 阶段要做的第一个消融实验。
"""
import ast
import hashlib
import json
import re
import sys
import time
from pathlib import Path

from tools import Tools, clip

# 宽容解析：`<tool >`、`</ tool >`、大小写、标签里带属性都认。
# 严格到连一个空格都不放过，只会把模型逼进"格式不对"的死循环。
TAG_RE = re.compile(r"<\s*tool\b[^>]*>([\s\S]*?)<\s*/\s*tool\s*>", re.I)
FINAL_RE = re.compile(r"<\s*final\s*>(.*?)<\s*/\s*final\s*>", re.S | re.I)
FMT_HINT = ('正确格式就这一行，别加别的字符：\n'
            '<tool>{"name": "read_file", "args": {"path": "money.py"}}</tool>')

SYSTEM = """你是一个在代码仓库里工作的编码 agent。工作区根目录：{root}

可用工具（每次回复只能调用一个，写成 <tool>{{...}}</tool>，JSON 必须是单层对象）：

1) read_file   {{"path": "money.py", "start": 1, "end": 120}}
   end 省略表示读到文件末尾。文件较长时请分段读。
   注意：输出的 `  12| ` 是**行号前缀，不是文件内容**。复制 old 时不要带上它，
   缩进以 `|` 后面的空格为准（不要自己再加）。

2) edit_file   {{"path": "money.py", "old": "<完全一致的原文片段>", "new": "<替换后的内容>"}}
   old 必须在全文件中【唯一】且【逐字符一致】（含缩进）。不唯一会报错，请多带几行上下文。
   一旦报「old 没有匹配到」，会直接把文件里那一段的原文贴给你，照抄它。

3) search      {{"pattern": "def \\w+", "glob": "*.py"}}
   返回 文件:行号:内容。用来定位符号在哪个文件。

4) run_tests   {{"path": "tests/test_money_round.py"}}
   只允许运行 pytest。用它来确认修改是否让测试变绿。

5) undo_edit   {{"path": "money.py"}}
   撤回对该文件的**上一次**成功改动，回到改动前的内容。path 必填（不填会报错）。
   一旦发现自己把原本能跑的用例改崩了，先撤回，别在坏地基上继续加。

6) write_file  {{"path": "money.py", "content": "<改好之后的完整文件内容>"}}
   把整个文件重写一遍。content 必须是完整文件，从第一行到最后一行，不能只给片段。
   **什么时候用它**：当你需要的改动不是"改一行"，而是要**增加语句**——
   比如加一个 if 判断、加一次循环、把一行拆成三行、换一种算法。
   这类改动用 edit_file 很难表达（old/new 只装得下替换，装不下"插入"）。
   edit_file 改不下去的时候，read_file 拿到全文，在全文基础上改，再用 write_file 写回。

硬性规则：
- 绝对不许修改 tests/ 目录下的任何文件。测试就是需求说明书。
- 改文件之前必须先 read_file 读它。
- 每次 edit 之后立刻 run_tests 验证。
- 目标测试全部通过后，用 <final>done</final> 结束，不要继续改动。

回复格式（只说这一件事，不要解释）：
<tool>{{"name": "read_file", "args": {{"path": "x.py"}}}}</tool>
"""


NATIVE_SYSTEM = """你是一个在代码仓库里工作的编码 agent。工作区根目录：{root}

规则：
- 绝对不许修改 tests/ 目录下的任何文件。测试就是需求说明书。
- 改文件之前先读它。
- 每次 edit 之后立刻跑测试验证。一次只改一处，改完就测。
- 目标测试全部通过后，不要再调用任何工具，直接回一句话说明完成即可。
- 如果连续两次都只改同一个表达式还没变绿，缺的多半是【新语句】
  （if 分支 / 提前返回 / 换个数据结构），不是把这个表达式改得更漂亮。
- 调用工具时只输出工具调用本身，不要加 markdown 代码围栏、不要加解释文字。
"""

# 原生 tool calling 用的函数表。口径和文本协议的 SYSTEM 完全一致——
# 换的是通道，不是任务，这样两边跑出来的数字才可比。
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读文件，返回带行号的内容。行号前缀不是文件内容，复制时要去掉。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "相对工作区根目录的路径"},
            "start": {"type": "integer", "description": "起始行，默认 1"},
            "end": {"type": "integer", "description": "结束行，省略表示到文件末尾"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "把 old 替换成 new。old 必须在文件中唯一且逐字符一致（含缩进）。"
                       "适合改一行或改一段，不适合插入大段新逻辑。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "old": {"type": "string", "description": "要替换的原文，必须唯一"},
            "new": {"type": "string", "description": "替换后的内容"},
        }, "required": ["path", "old", "new"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "整文件重写。需要增加语句、换算法这种结构性改动时用它——"
                       "先 read_file 拿到全文，在全文基础上改，再写回。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string", "description": "改好之后的完整文件内容"},
        }, "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "search",
        "description": "用正则搜索，返回 文件:行号:内容。用来定位符号在哪个文件。",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "正则表达式"},
            "glob": {"type": "string", "description": "文件通配，默认 *.py"},
        }, "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "run_tests",
        "description": "只跑 pytest，用来确认改动有没有让测试变绿。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "测试文件或目录，默认 tests"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "undo_edit",
        "description": "撤回对该文件的上一次改动。把原本能跑的用例改崩了就先撤回。",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]}}},
]


OPEN_TAG_RE = re.compile(r"<\s*tool\b[^>]*>", re.I)


def _first_json_object(s: str) -> str:
    """从一串文本里抠出第一个完整的 JSON 对象（按大括号配平，认双引号里的转义）。

    不依赖 </tool> 闭合标签——模型经常只写了开头就结束，那是它最常见的失手。
    """
    depth, start, in_str, esc = 0, None, False, False
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                return s[start:i + 1]
    return ""


def _repair_json(raw: str) -> str:
    """把 7B 最常见的两种 JSON 手误机械修好，而不是让一轮白费。

    t5_parser_r1 就是这么死的：它想改 `seg.partition("=")` 那一行，直接把
    代码贴进 JSON，**里面的双引号没转义**——`"old": "seg.partition("=")"`。
    整条消息不是合法 JSON（Expecting ',' delimiter，位置 89），于是这一轮被
    拒，它就散了：跑去读 money.py、改 money.py、undo 两次、第 10 轮又把同一段
    坏 JSON 重发一遍。12 轮跑完，它一次都没真正改过 parser.py。

    这不是推理失败，是**协议失败**：工具调用要先满足 JSON 语法，才轮到谈
    代码理解。模型没法在 JSON 里表达"带引号的代码"，就像人被要求用不能转义的
    格式描述正则。生产 harness 都在这层做容错（原生 tool calling 干脆让 JSON
    由模板生成，模型只填字符串）。

    做法：逐字符扫，区分「键字符串」和「值字符串」——
    - 键的闭引号后面跟着 `:`；值的闭引号后面跟着 `,` `}` `]` 或结尾。
    - 值字符串内部出现的 `"`，只要后面不接这三个字符，就是在说代码里的引号，
      自动转义成 \"。
    - 字符串内部的裸换行 / 制表符，转成 \n / \t（模型常把多行代码直接换行贴进来）。
    - 收尾的尾随逗号去掉。
    只有"几乎是合法 JSON、只是字符串内容没转义"才会被救回来；结构性错误照样报错。
    """
    out: list[str] = []
    i, n = 0, len(raw)
    expect_key = True          # 刚过 { 或 , 时，下一个字符串是键
    while i < n:
        ch = raw[i]
        if ch == '"':
            j, buf = i + 1, []
            while j < n:
                c = raw[j]
                if c == "\\" and j + 1 < n:
                    buf.append(raw[j:j + 2]); j += 2; continue
                if c == '"':
                    k = j + 1
                    while k < n and raw[k] in " \t\r\n":
                        k += 1
                    closes = (raw[k] == ":") if expect_key else (k >= n or raw[k] in ",}]")
                    if closes:
                        break
                    # 结构性错误不该被"救"：`{"path": "p.py" "old": "x"}` 缺逗号，
                    # 若当成"值里的引号"吞下去，就会解析出一个 path 里带着
                    # "old": "x" 的假参数——比报错危险得多。宁可拒。
                    if not expect_key and re.match(r'\s*\w+"\s*:', raw[j + 1:j + 80]):
                        raise ValueError("两个键之间漏了逗号")
                    buf.append('\\"'); j += 1; continue
                if c == "\n":
                    buf.append("\\n"); j += 1; continue
                if c == "\t":
                    buf.append("\\t"); j += 1; continue
                if c == "\r":
                    j += 1; continue
                buf.append(c); j += 1
            out.append('"' + "".join(buf) + '"')
            i = j + 1
            if expect_key:
                expect_key = False        # 键读完了，等 ':'
            continue
        if ch == ":":
            out.append(ch); i += 1; expect_key = False; continue
        if ch == ",":
            out.append(ch); i += 1; expect_key = True; continue
        if ch == "{":
            out.append(ch); i += 1; expect_key = True; continue
        out.append(ch); i += 1
    fixed = "".join(out)
    return re.sub(r",\s*([}\]])", r"\1", fixed)   # 尾随逗号


def extract_tool(out: str):
    """返回 (spec, 附带说明)。说明里必须写清「我到底收到了什么」——
    否则模型不知道自己跟规则的差在哪，只会原样重发。"""
    m = OPEN_TAG_RE.search(out)
    if not m:
        return None, ("（我没有找到 <tool> 标签。）"
                      f"我收到的原文（前 240 字）：\n{out.strip()[:240]!r}")
    raw = _first_json_object(out[m.end():])
    if not raw:
        return None, ("（<tool> 后面没有完整的 {} 对象。）"
                      f"我收到的：{out[m.end():][:200]!r}")
    note = "" if re.search(r"<\s*/\s*tool\s*>", out, re.I) else \
        "（顺带提醒：你没写 </tool> 闭合标签，这次我按第一个完整 JSON 对象解析了；下次请写全。）"
    try:
        spec = json.loads(raw)
    except json.JSONDecodeError as e:
        try:
            spec = ast.literal_eval(raw)      # 容忍单引号 / True / None 这类写法
        except Exception:
            try:
                spec = json.loads(_repair_json(raw))
                note += ("（这一轮我帮你修了 JSON：字符串里的双引号没转义，"
                         "或者换行没写成反斜杠 n。这次放行，但下次请记得转义。）")
            except Exception:
                return None, (f"（不是合法 JSON：{e.msg}，位置 {e.pos}。"
                              f"位置 {e.pos} 附近是：{raw[max(0, e.pos - 40):e.pos + 40]!r}）\n"
                              "最常见原因：把代码贴进字符串时，里面的双引号没转义。"
                              f"我收到的：{raw[:240]!r}")
    if not isinstance(spec, dict):
        return None, f"（里面必须是 JSON 对象，我收到的是 {type(spec).__name__}。）"
    return spec, note


# 字符→token 的换算（qwen 系中文约 1.1–1.6 字符/token）。取 1.6 是保守值：
# 宁可把预算算小一点，也不要让"以为还有余量"变成 Ollama 前端的静默截断。
CHARS_PER_TOKEN = 1.6


def token_budget_chars(num_ctx: int, share: float = 0.6) -> int:
    """把 num_ctx（token）换成 compact 用的字符预算。

    以前这里是个写死的 24000 字符，和 num_ctx 之间没有任何换算关系——
    2026-12-17 的读数：70 局的峰值字符中位 9402，**压缩一次都没触发过**，
    而峰值 token 中位 5876、最高 14692，早就越过了模型的档位。
    也就是说"上下文管理"这个模块在这 70 局里是死代码。
    """
    return max(2000, int(num_ctx * share * CHARS_PER_TOKEN))


def compact(messages: list[dict], budget: int = 24000) -> list[dict]:
    """上下文预算管理：先掐旧工具输出，再丢最老轮次。
    顺序很重要——直接丢轮次会丢任务目标，先掐冗余观察才是对的。
    """
    def size(ms):
        return sum(len(m.get("content") or "") for m in ms)

    if size(messages) <= budget:
        return messages

    head, body = messages[:1], messages[1:]
    half = max(1, len(body) // 2)
    trimmed = []
    for i, m in enumerate(body):
        c = m.get("content") or ""
        if i < half and len(c) > 500:
            m = {**m, "content": c[:500] + "\n...[旧观察已截断]"}
        trimmed.append(m)

    # 原生 tool calling 的 tool 消息必须紧跟着它对应的 assistant.tool_calls，
    # 单独丢掉一条会让接口直接 400。所以按"一整组"丢：从哪里开始丢，
    # 就把它后面的 tool 消息一起带走。
    def drop_head(ms):
        if not ms:
            return
        ms.pop(0)
        while ms and ms[0].get("role") == "tool":
            ms.pop(0)

    while size(head + trimmed) > budget and len(trimmed) > 6:
        drop_head(trimmed)
    return head + trimmed


def next_progress(states: set, sig, refused: bool, blocks: int,
                  progress: int, blocked: int, turn: int,
                  threshold: int = 6):
    """熔断的一步推进。返回 (blocks, progress, blocked, 终止原因或空串)。

    第三轮实测把「无新状态」拆成了两件完全不同的事：

    - **模型在原地打转**：撤回、重读同一份文件、反复改同一行 → 该停药。
    - **harness 把它的动作收走了**：`path_gate` / `read_gate` / 裁判拒绝 →
      工作区当然不动，但这不是它打转，是它想做的事没被允许。

    这两件事在旧口径里长得一模一样，于是 `pathgate` 臂 r201 被自己的熔断枪毙：
    t1 读 money、t2 改 money 被拦、t3 读 report、t4 读 fmt、t5 被拦、t6 重读 fmt →
    连续 6 轮"无新状态"，判定"这一局已经死了"提前结束。
    而它当时正走到正确文件门口。**用自己造的僵局当死亡证据，是这套读数里最贵的一个错。**

    所以状态指纹扩成「工作区 + 已读过的文件集合」：读到新文件是**真的新信息**
    （探索期本来就该只有读）；被闸拒绝的轮不计入 `blocks`，只累计 `blocked`，
    撞到 `threshold` 才结束（文案不同，便于区分两件事）。
    """
    if sig not in states:
        states.add(sig)
        return 0, turn, 0, ""
    if refused:
        blocked += 1
        if blocked >= threshold:
            return (blocks, progress, blocked,
                    f"STUCK_ON_GATE（连续 {blocked} 轮动作全部被闸拒绝，"
                    f"最后一次有新进展在第 {progress} 轮；"
                    "工作区一次都没被改过 —— 这是闸造成的僵局，不是模型打转）")
        return blocks, progress, blocked, ""
    return blocks + 1, progress, 0, ""


class Agent:
    def __init__(self, root, model="qwen2.5-coder:7b-instruct",
                 base_url="http://127.0.0.1:11434/v1", api_key="ollama",
                 max_turns=24, budget=None, num_ctx=8192, verbose=True, target_test=None,
                 anchor=True,
                 native=False, repo_map=False, stack=False,
                 exec_trace=True, read_gate=False,
                 offpath=False, exec_first=True, noop_gate=True,
                 single_judge=False, aware=False, path_gate=False):
        from openai import OpenAI  # 延迟导入，方便离线 mock 测试
        self.root = Path(root).resolve()
        self.tools = Tools(self.root, stack=stack, exec_trace=exec_trace,
                     read_gate=read_gate, offpath=offpath,
                     exec_first=exec_first, noop_gate=noop_gate,
                     target_test=target_test, anchor=anchor,
                     single_judge=single_judge, aware=aware,
                     path_gate=path_gate)
        self.model = model
        # 超时是必须的：openai 客户端默认 600 秒/次、重试 2 次，Ollama 一旦卡住
        # 单个回合就能吃掉 30 分钟，24 轮 = 12 小时。这批实验最贵的东西是用户的
        # 等待时间，不是 token。
        self.client = OpenAI(base_url=base_url, api_key=api_key,
                             timeout=180.0, max_retries=1)
        self.max_turns = max_turns
        self.num_ctx = num_ctx
        # 不传 budget 就按 num_ctx 推导；显式传了才用别人的数（老批次的复现需要它）
        self.budget = budget if budget else token_budget_chars(num_ctx)
        # 本任务的目标测试文件。用来判断"什么时候算干完了"——
        # 不说清这件事，模型在测试变绿之后会继续找活干：t4_dates 上好端端
        # 4 轮能完成的任务，它跑去读 money.py、改 money.py，跑了 12 轮。
        self.target_test = target_test
        self.verbose = verbose
        # 换通道，不换任务：native=True 时用 OpenAI tools 协议，
        # 由模型模板生成 JSON 骨架，模型只填字符串。
        self.native = native
        # repo map：把仓库结构（顶层定义 + import 边）塞进 system prompt。
        # 治的是 t6 实测出来的那个病——读到 `from report import summarize`
        # 之后不会去看 report.py。这是唯一一个"模型看不见结构"造成的失败，
        # 所以也只需要这一个变量。
        self.repo_map = repo_map
        self.trace = []

    # ---- 唯一需要替换就能换模型的地方 ----
    def chat(self, messages):
        r = self.client.chat.completions.create(
            model=self.model, messages=messages,
            temperature=0.2, max_tokens=1600,
        )
        return r.choices[0].message.content or ""

    def chat_native(self, messages):
        """原生 tool calling。返回 (assistant 消息 dict, 给 trace 看的文本)。

        这条通道要验证的假设：手写文本协议本身是不是这个 7B 的上限。
        证据是 t5_parser_r1——它想改 `seg.partition("=")`，把代码贴进 JSON 时
        漏了转义，一整轮被拒，之后彻底跑偏（12 轮没碰过目标文件）。那不是推理
        失败，是"把意图手工编码成 JSON"这个动作失败了。原生通道里这个动作不存在。

        为了让现有的 trace 打印脚本继续能用，这里把 tool_calls 还原成
        <tool>{...}</tool> 的文本形式塞进 trace；真实发给接口的是结构化字段。
        """
        r = self.client.chat.completions.create(
            model=self.model, messages=messages, tools=TOOL_SCHEMAS,
            tool_choice="auto", temperature=0.2, max_tokens=1600,
        )
        msg = r.choices[0].message
        am = {"role": "assistant", "content": msg.content or ""}
        tcs = getattr(msg, "tool_calls", None) or []
        if tcs:
            am["tool_calls"] = [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name,
                              "arguments": tc.function.arguments or "{}"}}
                for tc in tcs]
        out = msg.content or ""
        if tcs:
            shown = []
            for tc in am["tool_calls"]:
                try:
                    a = json.loads(tc["function"]["arguments"])
                except Exception:
                    a = {"_raw": tc["function"]["arguments"]}
                shown.append("<tool>" + json.dumps(
                    {"name": tc["function"]["name"], "args": a},
                    ensure_ascii=False) + "</tool>")
            out = (out + "\n" + "\n".join(shown)).strip()
        return am, out

    def _maybe_compact(self, messages: list[dict], turn: int) -> list[dict]:
        """超预算就压缩，并在轨迹里留一条事件。

        抽成方法是为了**能被自检直接调用**——以前它是循环里的一段内联代码，
        70 局里压缩一次都没触发也没人发现，因为没有任何一处读数会因为它而死。
        """
        before = sum(len(m.get("content") or "") for m in messages)
        if before <= self.budget:
            return messages
        out = compact(messages, self.budget)
        after = sum(len(m.get("content") or "") for m in out)
        self.trace.append({
            "turn": turn, "type": "compact",
            "text": (f"上下文压缩：{before} → {after} 字符"
                     f"（预算 {self.budget} 字符 = num_ctx {self.num_ctx} ×0.6 ×{CHARS_PER_TOKEN}）"),
            "before": before, "after": after})
        return out

    def _state(self) -> str:
        """整份工作区的指纹。熔断只看它——不看模型调了哪个工具。

        教训：按"调了什么工具"计数，模型就换一个工具绕过去。
        先是 read_file（拦一次→读一次），再是 undo_edit（撤回=改动型，把计数清零），
        同一局能被复活无数遍。按"世界有没有变成新状态"计数，任何工具都绕不过去：
        撤回是回到**走过的**状态，不算进步。
        """
        h = hashlib.sha1()
        for p in sorted(self.root.rglob("*.py")):
            if ".git" in p.parts or "__pycache__" in p.parts:
                continue
            h.update(str(p.relative_to(self.root)).encode())
            h.update(p.read_bytes())
        return h.hexdigest()

    def dispatch(self, spec):
        name, args = spec.get("name"), spec.get("args") or {}
        fn = getattr(self.tools, name, None)
        if fn is None or name == "list_files":
            return (f"ERROR: 未知工具 {name!r}。可用："
                    "read_file / edit_file / write_file / search / run_tests / undo_edit")
        if not isinstance(args, dict):
            return "ERROR: args 必须是对象"
        try:
            return fn(**args)
        except TypeError as e:
            return f"ERROR: {name} 参数不对：{e}"
        except Exception as e:
            return f"ERROR: {type(e).__name__}: {e}"

    def run(self, task):
        manifest = clip(self.tools.list_files(), 1200)
        # 两条通道各用各的说明：文本协议教它写 <tool>...</tool>，
        # 原生通道不该出现任何标签语法。这里之前漏了 base，一直在用 SYSTEM，
        # 等于给原生模式也塞了一套 <tool> 规则——通道没接上，说明也没对上。
        base = NATIVE_SYSTEM if self.native else SYSTEM
        sys_msg = base.format(root=self.root) + f"\n仓库文件清单：\n{manifest}"
        if self.repo_map:
            from repomap import build as build_map
            sys_msg += ("\n\n仓库结构（自动生成；箭头是 import 关系，"
                        "顺着它就能找到某个函数到底在哪个文件）：\n"
                        + build_map(self.root))
        # 开局就把目标测试的失败情况摆到它面前。
        #
        # t6_report 五次全废，一轮都没读过 tests/test_report.py——prompt 里写
        # "金额四舍五入错了"，仓库里正好有个文件叫 money.py、文档字符串就是
        # "金额四舍五入与账单拆分"，它的先验直接把它拖过去了。不能指望它自己
        # 想起"先看需求说明书"：真实 harness 都把 failing test 塞进开场白
        # （SWE-bench 的 problem statement 就带着 failing test），模型只负责
        # 从"错在哪里"走到"错在哪个文件"。
        #
        # 只放断言原文，不放文件名——定位这一步必须留给它自己走，
        # 否则测的就不是导航能力了。
        opening = task
        if self.target_test:
            self.tools.run_tests(self.target_test)
            dg = (self.tools.last_digest or "").rstrip()
            if dg:
                if dg.startswith("❗失败断言"):
                    dg = dg.split("\n", 1)[1] if "\n" in dg else dg
                opening = (f"{task}\n\n"
                           f"（已替你跑了 {self.target_test}，现在的失败如下：）\n"
                           f"{clip(dg.strip(), 1200)}")
        messages = [{"role": "system", "content": sys_msg},
                    {"role": "user", "content": opening}]
        self.trace = []
        last_sig = None
        bad_out = ""
        seen_calls: dict[str, int] = {}
        reads: dict[str, int] = {}
        reads_seen: set[str] = set()      # 已经看过的文件：读到新文件也是一种新状态
        states = {(self._state(), frozenset())}   # 走过的所有状态（工作区 + 已读集合）
        blocks = 0          # 连续多少轮模型自己没产生新状态（被闸拒绝的不算，见 next_progress）
        blocked = 0         # 连续多少轮动作被闸拒绝
        progress = 0        # 最近一次产生新状态的轮次
        wrong_runs = 0      # 跑错测试文件的次数（替它代跑目标测试，限定次数）
        refused_before = 0   # 上一轮结束时工具累计拒绝次数（用差值判"这一轮被收走了"）
        t0 = time.time()
        pending = 0.0       # 上一轮模型思考耗时，写进这一轮的 trace

        for turn in range(1, self.max_turns + 1):
            t_chat = time.time()
            am = None
            if self.native:
                am, out = self.chat_native(messages)
            else:
                out = self.chat(messages)
            dt = time.time() - t_chat
            self.trace.append({"turn": turn, "type": "assistant", "text": out,
                               "dt": round(dt, 2), "obs_dt": round(pending, 2)})
            if self.verbose:
                print(f"\n--- turn {turn} ({dt:.1f}s) ---\n{out[:600]}")

            # 两条通道在这里收口：都产出 (spec, note, tool_call_id)，
            # 后面所有的闸、收工判断、观测文案一个字都不用改。
            tcid = None
            if self.native:
                tcs = am.get("tool_calls") or []
                if not tcs:
                    # 原生模式下"不再调用工具"就是收工信号，不需要 <final> 标签
                    return {"ok": True, "turns": turn,
                            "final": (out or "").strip() or "done（模型没有再调用工具）"}
                multi = ""
                if len(tcs) > 1:
                    am["tool_calls"] = tcs[:1]          # 只回一个，否则接口配不上对
                    multi = (f"\n（你这一轮发了 {len(tcs)} 个工具调用，我只执行了第一个。"
                             "一次只发一个，看到结果再决定下一步。）")
                    tcs = tcs[:1]
                fn = tcs[0].get("function") or {}
                tcid = tcs[0].get("id")
                try:
                    spec = {"name": fn.get("name"),
                            "args": json.loads(fn.get("arguments") or "{}")}
                    note = multi
                except Exception as e:
                    spec, note = None, f"（工具参数不是合法 JSON：{e}）{multi}"
            else:
                m_final = FINAL_RE.search(out)
                if m_final:
                    return {"ok": True, "turns": turn,
                            "final": m_final.group(1).strip()}
                spec, note = extract_tool(out)

            if spec is None:
                # 关键：报错必须把"我到底收到了什么"还给模型。
                # 只说"格式不对"，模型永远不知道自己和规则的差在哪，
                # 会一直原样重发——t2 上它就这样连发了 17 遍。
                if out.strip() and out.strip() == bad_out:
                    obs = ("ERROR: 你这一轮发的文本和上一轮一字不差，它仍然不合格式，"
                           "重发不会改变结果。停止重发，只输出下面这一行：\n" + FMT_HINT)
                else:
                    obs = f"ERROR: 格式不对。{note}\n{FMT_HINT}"
                bad_out = out.strip()
            else:
                bad_out = ""
                sig = json.dumps(spec, sort_keys=True, ensure_ascii=False)
                target = (spec.get("args") or {}).get("path", "目标文件")
                name = spec.get("name")
                # 打转闸：① 上一轮完全一样；② 对文件做过的同一个 edit 又来一次。
                # ② 专门抓 A→B→A→B 振荡——它在两个写法之间来回换，每次都不同，
                # 所以只查"连续相同"抓不到，必须记住走过哪些状态。
                #
                # 硬约束：只有**改动型**调用才拦。
                # 只读工具（read_file / search / run_tests）是模型脱困的唯一通道，
                # 拦它就是把自己给的"下一步"堵死：t5_parser#1 里它照着提示去
                # read_file tests/，结果被"和上一轮完全一样"连拦 15 次，
                # last_sig 冻在那一轮再也不动，剩下 16 轮全是死循环。
                if name in ("edit_file", "write_file") and (sig == last_sig or sig in seen_calls):
                    why = ("它和你上一轮发出的完全一样"
                           if sig == last_sig else
                           f"它和你在第 {seen_calls[sig]} 轮发出的 {name} 完全一样")
                    parts = [f"ERROR: 这个调用被拦下、没有执行——{why}。",
                             "你在一处来回摆，继续微调同一行不会让测试变绿。"]
                    if self.tools.last_digest:
                        dg = self.tools.last_digest.rstrip()
                        if dg.startswith("❗失败断言"):
                            dg = dg.split("\n", 1)[1] if "\n" in dg else ""
                        if dg.strip():
                            parts.append("你正在失败的断言（原样贴给你，别再猜）：\n" + dg)
                    parts.append("下一步三选一：\n"
                                 f"  ① read_file {target} 或 tests/ 下对应测试，"
                                 "逐字看期望值 vs 实际值；\n"
                                 "  ② 换实现结构：如果你连续两次都只改同一个表达式，"
                                 "缺的多半是【新语句】（if 分支 / 提前退出 / 换个数据结构），"
                                 "不是把这个表达式改得更好看；\n"
                                 f"  ③ undo_edit（path=\"{target}\"）撤回上一次改动，"
                                 "回到上一个还能编译的状态再重做。")
                    obs = "\n".join(parts)
                else:
                    seen_calls[sig] = turn
                    last_sig = sig
                    t_obs = time.time()
                    obs = self.dispatch(spec)
                    # 撤回把文件退回了上一个状态，"这个调用你试过"就不再成立。
                    # r5 实况：t5 撤销了正确的 fmt.py 修复，t14 又想把同一行改回来，
                    # 被"和你在第 3 轮发出的完全一样"拦下，还劝它换个实现结构——
                    # 拦掉的恰恰是唯一正确的动作。撤回之后要重新给一次机会。
                    if obs.startswith("OK: 已撤回"):
                        seen_calls.clear()
                        last_sig = None
                    pending = time.time() - t_obs
                    if note:
                        obs = f"{obs}\n{note}"
                    # 明确了目标测试之后，就能替它判断"干完了没有"。
                    # 不判断的后果：测试绿了它不知道收工，接着去改别的模块
                    # （t4_dates 就这么去改 money.py，差点撞坏 pass_to_pass）。
                    if name == "run_tests" and self.target_test:
                        tried = (spec.get("args") or {}).get("path", "tests").rstrip("/")
                        if tried == self.target_test and "exit=0" in obs:
                            obs += (f"\n\n✅ 目标测试 {self.target_test} 已经全绿，"
                                    "本任务完成。不要再去改别的文件，"
                                    + ("现在停止调用工具，直接回一句话收工。"
                                       if self.native else
                                       "现在就输出 <final>done</final> 收工。"))
                        # 跑错测试文件的提醒已经下沉到 tools.run_tests 里了，
                        # 而且放在返回内容的**最前面**（原来是 append 在这里，
                        # 排在一大段红灯之后，r5 里它就在那儿但没起作用）。
                        # 这里不再重复一遍，避免同一句话出现两次、反而稀释掉。
                        elif tried.endswith(".py") and tried != self.target_test:
                            pass
                    if name == "read_file" and not str(obs).lstrip().startswith("ERROR"):
                        # 读到新文件 = 新信息。旧口径只看写盘，于是"在读"一律算原地打转，
                        # 探索期必被熔断（pathgate r201 就是这么死的）。
                        reads_seen.add(str((spec.get("args") or {}).get("path") or "").strip())
                    if name in ("read_file", "search"):
                        reads[sig] = reads.get(sig, 0) + 1
                        if reads[sig] >= 3:
                            obs = (f"{obs}\n\n⚠ 同一份内容你已经读了 {reads[sig]} 次，"
                                   "文件没变过。再读一遍不会带来新信息——"
                                   "现在需要的是改动，或者换一个思路。")

            self.trace.append({"turn": turn, "type": "observation", "text": obs})
            if self.verbose:
                print(f"--- obs ---\n{str(obs)[:400]}")

            if self.native:
                # 原生协议：assistant 消息带 tool_calls，紧接着一条 tool 消息，
                # 两者用 tool_call_id 配对。缺一条接口直接 400，所以这层不能出错。
                messages.append(am)
                messages.append({"role": "tool", "tool_call_id": tcid,
                                 "content": str(obs)})
            else:
                messages.append({"role": "assistant", "content": out})
                messages.append({"role": "user",
                                 "content": f"<observation>\n{obs}\n</observation>"})
            messages = self._maybe_compact(messages, turn)

            # 熔断：连续若干轮工作区没有出现【新】状态，说明这一局已经死了。
            # 干等 max_turns 只是把 400 秒烧成 580 秒，不产生任何信息。
            # 用状态而不是调用次数：撤回、重读、换一个工具都绕不过它。
            # 这一轮动作有没有被闸收走：工具里的总拒绝数有没有涨。
            refused = getattr(self.tools, "refusals", 0) > refused_before
            refused_before = getattr(self.tools, "refusals", 0)
            sig_state = (self._state(), frozenset(reads_seen))
            blocks, progress, blocked, stop = next_progress(
                states, sig_state, refused, blocks, progress, blocked, turn)
            if stop:
                return {"ok": False, "turns": turn, "final": stop}
            if blocks >= 6:
                return {"ok": False, "turns": turn,
                        "final": (f"CIRCUIT_BREAK（连续 {blocks} 轮工作区没有出现新状态，"
                                  f"最后一次有新进展在第 {progress} 轮；"
                                  f"已提前结束，省下 {self.max_turns - turn} 轮无效等待）")}

        return {"ok": False, "turns": self.max_turns, "final": self.diagnosis()}

    def diagnosis(self) -> str:
        """撞上限时给一句归因，否则 40 分钟只换来一个 FAIL，没法复盘。"""
        bad = []
        for p in sorted(self.root.rglob("*.py")):
            if ".git" in p.parts or "__pycache__" in p.parts:
                continue
            try:
                compile(p.read_text(), str(p), "exec")
            except SyntaxError as e:
                bad.append(f"{p.relative_to(self.root)}:{e.lineno} {e.msg}")
        if bad:
            return "MAX_TURNS（工作区仍有语法错误：" + "；".join(bad) + "）"
        return "MAX_TURNS（文件都能编译，是逻辑没改对，不是语法问题）"
