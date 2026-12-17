"""四个工具 + 工作区越界保护。

设计原则（这就是 ACI，Agent-Computer Interface）：
1. 每个输出都必须自带"下一步该干什么"的信息（行号、总行数、匹配次数）。
2. 报错必须可执行，不能只说 "failed"。
3. 所有输出都要截断，绝不允许一次把上下文打爆。
"""
import difflib
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

MAX_OUT = 3200          # 单次工具输出上限（字符）
MAX_MATCH = 60          # search 返回条数上限


def clip(text: str, limit: int = MAX_OUT) -> str:
    """保留头尾、掐掉中间：中间往往是最没信息量的重复内容。"""
    text = text if isinstance(text, str) else str(text)
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.65)]
    tail = text[-int(limit * 0.25):]
    return f"{head}\n...[已省略 {len(text) - limit} 字符]...\n{tail}"


def _syntax_error(p: Path, hint: str = "") -> str:
    """写后校验：能不能编译。返回空串表示通过。

    这是 harness 最便宜的一道闸——compile() 在进程内，微秒级，
    但能挡住"编辑成功了、文件却跑不起来"这种最致命的中间态。
    hint 要按工具给不同的话：edit_file 的常见死法是 old 只罩住半个语句，
    write_file 的常见死法是漏掉缩进层级、整块代码没包进函数。
    """
    try:
        compile(p.read_text(), str(p), "exec")
        return ""
    except SyntaxError as e:
        bad = (e.text or "").rstrip()
        return (f"  第 {e.lineno} 行：{e.msg}\n"
                f"  出错行：{bad!r}\n"
                f"  → {hint or '最常见原因：old 只匹配到行内片段，而 new 是整行以上的代码，导致新行没有缩进。'}")


FRAME_RE = re.compile(r"^([\w./\\-]+\.py):(\d+): in (\w+)", re.M)


def _frames(out: str, skip_tests: bool = True) -> list[str]:
    """抽 traceback 的调用链：错误是从哪个文件的第几行、哪个函数里出来的。

    **这是上一轮我犯的错。** `_failure_digest` 为了输出干净，把调用栈整段滤掉了，
    只留下 `assert '甲 ¥0.13' in '...甲 ¥0.12...'`。于是模型只知道"数字错了"，
    不知道"错在哪个文件"——而调用栈本来就写着 `report.py:5 in summarize` →
    `fmt.py:8 in fmt_money`。

    repo map 十次没改变行为（0/10 → 0/10，轮数中位数一样），因为它要求模型
    自己去做图推理（`report.py ← fmt`）。7B 不做图推理，它做的是字面匹配，
    而 `money.py` 的文档字符串恰好写着"金额四舍五入"——地图里 `money.py:
    round_cents(amount)` 那一行甚至替它确认了这个错误答案。

    调用栈不是图，是**一条已经走通的路**：它只需要照着最后一层去改。
    这是调试器给每个程序员的东西，藏起来不叫难，叫缺德。
    """
    seen, out_list = set(), []
    for m in FRAME_RE.finditer(out):
        path, line, fn = m.group(1), m.group(2), m.group(3)
        if skip_tests and ("tests/" in path or path.startswith("tests")):
            continue
        key = (path, fn)
        if key in seen:
            continue
        seen.add(key)
        out_list.append(f"{path}:{line} in {fn}")
    return out_list


def _skeleton(x: str) -> str:
    """去掉空白和引号后的骨架。两段文本骨架相同 = 语义上不可能有区别。

    证据来自 t6 那批 first 臂（9 局到过 fmt.py）：
      6 局改的是 fmt_pct 里**已经有 rounding=ROUND_HALF_UP** 的那一行，
      而且 old → new 只是把 `"` 换成 `'`：
        d.quantize(Decimal("1." + "0" * nd), rounding=ROUND_HALF_UP)
        d.quantize(Decimal('1.' + '0' * nd), rounding=ROUND_HALF_UP)
    这种编辑会让工具回报 "OK: 已替换 1 处"，测试当然还是红的，
    模型据此认为"改了但没用"，接着去改同一行的第二处——一轮轮烧完 7 轮。

    Python 里引号风格与空白的差别不改变行为（除了字符串内容里含引号的极端情况），
    所以骨架相同就该拒。拒的理由要写清楚：不是格式不对，是**等于没改**。
    """
    return "".join(ch for ch in x if not ch.isspace() and ch not in "\"'")


def _failure_digest(out: str, stack: bool = False) -> str:
    """把「期望 vs 实际」从 3000 字输出的末尾提到最前面。

    pytest 把 `E   assert 0.12 == 0.13` 埋在 traceback 底部，模型看到的是
    "有失败"三个字，看不到差在哪 —— 于是它去猜实现，猜错方向越走越远。
    """
    errs, fails = [], []
    NOISE = ("Omitting", "Left contains", "Right contains", "Use -v",
             "Full diff", "At index", "{", "[", "(", "'", '"', ",", "-")
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("E "):
            e = s[2:].strip()
            # pytest 会把 dict 比较拆成四五行解释（Omitting 1 identical items…），
            # 这些不是"期望 vs 实际"，全塞进去反而把真正那一行 assert 淹掉。
            if e and e not in errs and not e.startswith(NOISE):
                errs.append(e)
        elif s.startswith("FAILED"):
            name = s.split("::")[-1].split(" ")[0]
            if name not in fails:
                fails.append(name)
    if not errs and not fails:
        return ""
    head = "❗失败断言（模型只需要看这几行，别猜）：\n"
    if stack:
        fr = _frames(out)
        if fr:
            head += "  调用链（错误就是从这里一层层出来的，最里面那层通常是元凶）：\n"
            for f in fr[:4]:
                head += f"    {f}\n"
    for i, e in enumerate(errs[:4], 1):
        head += f"  {i}) {e[:200]}\n"
    if fails:
        head += "  失败用例：" + ", ".join(fails[:6]) + "\n"
    return head


EXEC_SENTINEL = "__EXEC_TRACE__"


def _exec_paths(out: str) -> tuple[str, str, set[str]]:
    """从 _tracepytest 的输出里摘出执行路径，并把哨兵行从正文里删掉。

    返回 (执行路径摘要, 清理后的输出)。哨兵必须删干净：模型会把
    `__EXEC_TRACE__{"fmt.py": 11}` 当成仓库里的某个文件去 read_file。
    """
    kept, hits = [], {}
    for line in out.splitlines():
        if line.startswith(EXEC_SENTINEL):
            try:
                hits = json.loads(line[len(EXEC_SENTINEL):])
            except json.JSONDecodeError:
                hits = {}
            continue
        kept.append(line)
    clean = "\n".join(kept)
    if not hits:
        return "", clean, set()
    # 按进入次数降序：跑得最多的文件最可能是元凶（测试文件已被 _tracepytest 排除）
    items = sorted(hits.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
    desc = "、".join(f"{p}×{n}" for p, n in items)
    return (f"  执行路径（这次运行真正跑过的文件，数字是进入次数；"
            f"断言里的错值就是它们算出来的）：\n    {desc}\n"), clean, set(hits)


def _failing_names(out: str) -> tuple[str, ...]:
    """提取失败用例名。pytest 在不同 -q 输出里给的位置不一样，两种都认。"""
    import re as _re
    names: list[str] = []
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("FAILED"):
            name = s.split("::")[-1].split(" ")[0].split(" - ")[0]
            if name and name not in names:
                names.append(name)
        else:
            m = _re.search(r"_{2,}\s*(test_\w+)\s*_{2,}", s)
            if m and m.group(1) not in names:
                names.append(m.group(1))
    return tuple(names)


def _classify_exit(code: int, out: str) -> str:
    """给 pytest 的失败分级。7B 分不清「测试红了」和「测试根本没跑起来」，
    这一行前缀就是替它分的。"""
    if code == 0:
        return ""
    if code == 2 or "ERROR collecting" in out:
        key = [l for l in out.splitlines()
               if l.startswith("E   ") or "Error" in l][:4]
        return ("❗【import/语法阶段就崩了】exit=2：测试连加载都没完成，"
                "这不是测试失败。先修文件本身的语法/导入，别去改业务逻辑。\n"
                + ("关键报错：\n" + "\n".join(key) + "\n" if key else ""))
    if code == 4:
        return "❗exit=4：pytest 用法错误，检查 path 参数。\n"
    return ("❗【测试跑起来了，但有失败】只看第一条 FAILURES 的断言，一次只改一处。\n"
            + _failure_digest(out))


class Tools:
    def __init__(self, root: str | Path, stack: bool = False,
                 exec_trace: bool = True, read_gate: bool = False,
                 offpath: bool = False, exec_first: bool = True,
                 noop_gate: bool = True, target_test: str = "",
                 anchor: bool = True, single_judge: bool = False,
                 aware: bool = False, path_gate: bool = False):
        self.root = Path(root).resolve()
        # 失败摘要里要不要带调用栈。默认关，保证历史基线可比；
        # --stack 打开时多给几行 traceback 帧。
        self.stack = stack
        # 失败摘要里要不要带"这次运行真正跑过哪些文件"。给 wrong-value 类 bug 用：
        # 这类 bug 没有可用的 traceback 帧，只有执行路径。
        self.exec_trace = exec_trace
        # 读过才允许改。默认开：这是 harness 的基本盘，不是消融项。
        self.read_gate = read_gate
        # 最近一次失败测试的执行路径（-exec-trace 才有），用来判断"你刚改的文件
        # 与这次失败有没有关系"。
        self._last_exec: set[str] = set()
        self._offpath_warned: set[str] = set()
        self.offpath = offpath
        # 执行路径放在断言之前还是之后。摘要一共就七八行，位置就是权重：
        # 排在断言下面的那一行会被模型当成脚注，排在前面才可能进开场白。
        self.exec_first = exec_first
        # 拒绝"只改引号/空白"的编辑：语义等于没改，测试必然还是红。
        self.noop_gate = noop_gate
        # 本任务的目标测试。用来防止"跑错了测试文件还当成自己的失败"——
        # 2026-12-16 r5：fmt.py 已改对（test_report 当时是绿的），它转头去跑
        # tests/test_money_round.py（那是另一个任务的 bug，断言同样是 0.12 vs 0.13），
        # 看到红灯就 undo 掉了正确的修复。harness 把"别的任务的 bug"包装成了
        # "你的失败 + 只有第一条 FAILURES"，模型没有理由不信。
        self.target_test = target_test
        self.offtarget_hits = 0
        # 裁判唯一化：非目标测试直接拒绝执行。锚定只把目标测试的输出附在后面，
        # 而模型会拿「别人的绿」当成功信号（best r1 t10 绿 → t14 撤销正确修复）。
        # 信息层已经用尽，这里改成不给。
        self.single_judge = single_judge
        # 拒绝执行别的测试时，要不要把"你改过的文件还有哪些测试在测它"一起报出来。
        # 理由只有一个，而且是量出来的：judge 臂 5/5 局都把 money.round_cents 改坏了
        # （tests/test_contract.py::test_round_cents_returns_two_decimal_float 红），
        # 而它永远不知道 —— 拒绝执行等于把"我弄坏了别的模块"的唯一反馈通道关掉。
        # 注意这只是**事实**，不算它修好了什么：那边的绿仍然不作数。
        self.aware = aware
        # 附带块真正吐出去几次。第三十八轮的教训：一个干预"实现了"和"采到数"是两件事，
        # 而表里没有这个数就永远分不清"没效果"和"没触发"。
        self.aware_reports = 0
        # 只许改"最近一次失败的执行路径里出现过"的文件。
        # 依据是量出来的：执行路径写着 report.py、fmt.py，它照样去改 money.py
        # （探针删掉 docstring 里那四个字，money 到访仍 4/5 —— 吸引它的是语义，
        #  不是词面）。信息层已经给过（exec 路径就在红灯第一行），它不采信；
        # 所以这一步改成"结构约束"：不在路径上的改动直接不落地。
        self.path_gate = path_gate
        self.path_block = 0
        # 所有"闸把动作挡下来、模型请求的东西根本没执行"的总次数。
        # agent 用它判断这一轮到底是"模型在原地打转"还是"harness 没收走它的动作"——
        # 这两件事在熔断眼里长得一模一样（工作区都没变），但含义相反：
        # 前者该停药，后者是 harness 自己造成的，拿它当证据等于杀人。
        self.refusals = 0
        self.judge_refused = 0
        # 对照开关：关掉就退回旧行为（跑错文件也当成"你的失败"）。
        # 下一批 best vs noanchor 只差这一个变量。
        self.anchor = anchor
        self._seen: set[str] = set()
        self._fail_streak: dict[str, tuple[tuple[str, ...], int]] = {}
        self._failing: dict[str, tuple[str, ...]] = {}
        self._hist: list[dict] = []   # 每次成功改动的快照，供 undo_edit 回滚
        self.last_digest: str = ""

    # --- 内部：把用户给的相对路径锁死在 workspace 内 ---
    def _p(self, path: str) -> Path:
        p = (self.root / path).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"路径越界：{path} 不在工作区内")
        return p

    # --- 工具 1：分页读文件 ---
    def _offpath(self, path: str) -> str:
        """你刚改的文件，不在这次失败的执行路径里。

        t6 的病灶就在这里：10 局里 9 局都在 `money.py` 上，r4 一局碰它 8 次、
        `fmt.py` 0 次。prompt 写着"金额四舍五入"，`money.py` 的文件名 + 文档字符串
        跟它三重对齐，执行路径那行摘要在它眼里是脚注。

        所以换一种说法：不告诉它该去哪，只告诉它**刚去的这地方跟这次失败无关**。
        这是负向信号，不泄露答案（执行路径本来就贴在摘要里），且只在真的跑偏时出现
        一次——劝告重复三次就变成噪声。
        """
        if not self.offpath or not self.exec_trace or not self._last_exec:
            return ""
        key = path.strip().lstrip("./")
        if key in self._last_exec or key in self._offpath_warned:
            return ""
        self._offpath_warned.add(key)
        return (f"\n❗ 注意：{path} 不在这次失败的执行路径里"
                f"（跑过的是 {', '.join(sorted(self._last_exec)[:4])}）。\n"
                f"  它没参与算出那个错值，所以改它不会让那个断言变绿——"
                f"改完照样红是正常的，别在这个文件上继续试第二处。\n")

    def _read_gate(self, path: str, tool: str) -> str:
        """改一个文件之前必须先用 read_file 看过它。

        证据来自 t6_report r2：第 8 轮它直接 edit_file fmt.py，`old` 写的是
        `def format_currency(amount:...` —— fmt.py 里根本没有这个函数，那名字是它
        凭空编的。近邻提示把真实内容贴回去，它能重试成功，但"先编后改"这个动作
        本身没被拦住；接着 16 行 → 21 行 → 38 行，它一路**新增函数**，而不是
        改那一行 `quantize`。

        拦它的成本是一轮 read_file；不拦它的成本是"old 编造 → 重试 → 再编造"
        的十几轮。这条闸在真实 harness 里也是标配（读过才允许写）。
        """
        key = path.strip().lstrip("./")
        if key in self._seen:
            return ""
        cand = [str(x.relative_to(self.root)) for x in self.root.rglob(Path(path).name)]
        cand = [c for c in cand if c != key]      # 自己不用推荐自己
        hint = f"\n  你可能想找：{cand[:5]}" if cand else ""
        return self._refuse(f"ERROR: 你还没看过 {path} 现在长什么样，不许直接 {tool}。\n"
                f"  上一次不看就改的后果是 old 里写着文件里根本不存在的函数名，浪费两轮。\n"
                f"   → 先 read_file {path}（它是几句话的事），看清真实内容再动手。{hint}")

    def read_file(self, path: str, start: int = 1, end: int | None = None) -> str:
        p = self._p(path)
        if p.is_dir():
            return f"ERROR: {path} 是目录，用 list_files 看目录内容"
        if not p.exists():
            cand = [str(x.relative_to(self.root)) for x in self.root.rglob(Path(path).name)]
            hint = f"\n你可能想找：{cand[:5]}" if cand else ""
            return f"ERROR: 文件不存在 {path}{hint}"
        lines = p.read_text(errors="replace").splitlines() or [""]
        n = len(lines)
        start = max(1, int(start))
        end = n if end is None else min(int(end), n)
        if start > n:
            return f"ERROR: start={start} 超出总行数 {n}"
        body = "\n".join(f"{i:>4}| {lines[i - 1]}" for i in range(start, end + 1))
        self._seen.add(path.strip().lstrip("./"))
        return clip(f"{path}  第 {start}-{end} 行 / 共 {n} 行\n{body}")

    # --- 工具 2：唯一匹配替换（比整文件重写稳一个量级） ---
    def _refuse(self, msg: str) -> str:
        """闸拦下一次改动：计数，然后把话原样返回给模型。"""
        self.refusals += 1
        return msg

    def _path_gate(self, path: str, tool: str) -> str:
        """不在执行路径上的文件不许改。只在"已经有过一次失败"之后生效。

        还没跑过测试时 `_last_exec` 是空的 —— 那时候不拦，否则它连第一次
        改动都做不了，闸就从"纠偏"变成"死锁"。
        """
        if not (self.path_gate and self._last_exec):
            return ""
        name = Path(str(path)).name
        if name in self._last_exec or str(path).strip() in self._last_exec:
            return ""
        self.path_block += 1
        return self._refuse(f"✗ 没有执行 {tool} {path}：这个文件不在最近一次失败的执行路径里。\n"
                f"  那条失败只跑过：{'、'.join(sorted(self._last_exec))}\n"
                "  断言里的错值是上面这些文件算出来的；它们之外的代码改了也不会让这条失败变色，\n"
                "  只会让你失去唯一能判断「改对没改对」的信号。\n"
                f"  → 先 read_file {' 或 '.join(sorted(self._last_exec)[:2])} 看真实内容；\n"
                "     想知道现在的执行路径，run_tests 一次就会重新算。\n")

    def edit_file(self, path: str, old: str, new: str) -> str:
        p = self._p(path)
        if not p.exists():
            return f"ERROR: 文件不存在 {path}"
        if self.read_gate:
            block = self._read_gate(path, "edit_file")
            if block:
                return block
        block = self._path_gate(path, "edit_file")
        if block:
            return block
        src = p.read_text()
        if old == new:
            return self._refuse("ERROR: old 和 new 完全一样，这是空操作——文件不会有任何变化，"
                    "测试结果也不会变。别在原地改一个看起来变了的东西："
                    f"先 read_file {path} 看现在真实的内容，再改真正该改的那一行。")
        if self.noop_gate and old != new and _skeleton(old) == _skeleton(new):
            return self._refuse("ERROR: 这次改动只动了引号或空白，**行为不会有任何变化**，"
                    "所以测试一定还是红——我没让它落地。\n"
                    "  你替换的是这一行：\n"
                    f"    {old.strip()[:140]}\n"
                    "  它现在的写法是对的（或者至少不是这次失败的原因）。\n"
                    "  → 先看摘要里那条断言的【期望值】和【实际值】差在哪，"
                    "再去文件里找**产生那个实际值**的那一行。"
                    "同一段代码换个引号不算修好。\n")
        hits = src.count(old)
        if hits == 0:
            # 兜底：忽略缩进再找一次。
            # 模型照着带行号前缀的观测抄原文，抄出双倍缩进是常态
            # （t5_parser 那次 24 轮全废，就是 old 用了 8 空格、文件里是 4 空格）。
            # 类 Aider 的「flexible whitespace」：位置唯一就按文件里的缩进套用。
            fixed, n = self._fuzzy(src, old, new)
            if n == 1 and fixed is not None:
                p.write_text(fixed)
                err = _syntax_error(p)
                if err:
                    p.write_text(src)
                    return (f"ERROR: 忽略缩进能对上，但替换后语法错误，已回滚。\n{err}")
                self._hist.append({"path": path, "before": src, "how": "fuzzy"})
                return ("OK: 精确匹配没找到，按【忽略缩进】唯一对上，"
                        "已套用文件里原有的缩进完成替换。"
                        f"文件现在共 {len(p.read_text().splitlines())} 行。\n"
                        "（提醒：old 的缩进和文件不一致。复制时别带观测里的行号前缀。）")
            if n > 1:
                return (f"ERROR: 忽略缩进后 old 能对上 {n} 处，必须唯一。"
                        "请多带两三行上下文，让它只出现一次。")
            return ("ERROR: old 没有匹配到（连忽略缩进都对不上）。\n"
                    + self._nearby(src, old))
        if hits > 1:
            return (f"ERROR: old 匹配到 {hits} 处，必须唯一。"
                    "请把上下文多带几行，让这段文本在全文件里只出现一次。")
        p.write_text(src.replace(old, new, 1))
        err = _syntax_error(p)
        if err:
            # 回滚：宁可"没改"，也不能留一个跑不起来的文件。
            # 一个语法坏掉的文件会让后续所有 run_tests 都变成 ERROR collecting，
            # 模型读不懂这个信号，就会在原地打转几十轮。
            p.write_text(src)
            return (f"ERROR: 这次替换会让 {p.name} 出现语法错误，已自动回滚（文件等于没改）。\n"
                    f"{err}\n"
                    f"请先 read_file {path} 看真实内容，"
                    f"再用【带缩进的整行】做 old 重新替换。")
        self._hist.append({"path": path, "before": src, "how": "exact"})
        return (f"OK: 已替换 {path} 中 1 处。文件现在共 "
                f"{len(p.read_text().splitlines())} 行。" + self._offpath(path))

    # --- 工具 6：整文件重写（唯一还没验证过的变量） ---
    def write_file(self, path: str, content: str) -> str:
        """整文件重写。存在的唯一理由是那条一直没被验证的假设：

        六次干预改的都是"模型看到什么"，全部无效。剩下最可能的瓶颈是
        **表达通道**——它得用 old/new 差量描述一个结构性改动（"加一条
        if not k: continue" / "把 * people 换成余数分配"）。差量格式天生
        不擅长表达"插入语句"，于是它只能在表达式里越加越多条件。
        给一整块可以重写的文本，如果失败形态变了，瓶颈就在通道；如果
        形态照旧是"给表达式加条件"，那 t2b/t5 就此结案。"""
        p = self._p(path)
        if p.exists() and self.read_gate:
            block = self._read_gate(path, "write_file（整文件重写，没看过就写等于盲写）")
            if block:
                return block
        block = self._path_gate(path, "write_file")
        if block:
            return block
        if not p.exists():
            return (f"ERROR: 文件不存在 {path}。write_file 只能重写已有文件，"
                    "不能新建——这个沙箱里不该出现新文件。")
        src = p.read_text()
        if content.strip() == src.strip():
            return self._refuse("ERROR: 你写的内容和文件现在完全一样，空操作，测试不会变。"
                    f"先 read_file {path} 看清现状，或者用 edit_file 只改那一行。")
        old_n = len(src.splitlines())
        p.write_text(content)
        err = _syntax_error(
            p, "整文件重写的常见死法：某一块代码没包进 def 里、缩进层级错位、"
               "字符串引号没闭合。")
        if err:
            p.write_text(src)
            return (f"ERROR: 重写后的 {p.name} 有语法错误，已回滚（文件等于没改）。\n"
                    f"{err}\n"
                    f"先用 read_file {path} 拿到真实内容，在它基础上改，"
                    "不要凭记忆重写。")
        self._hist.append({"path": path, "before": src, "how": "write"})
        new_n = len(p.read_text().splitlines())
        warn = ""
        if old_n >= 8 and new_n < old_n * 0.6:
            warn = (f"\n⚠ 原文件 {old_n} 行，你写成了 {new_n} 行。如果只是要改一处，"
                    "你很可能把文件里别的内容删掉了——立刻 run_tests，一旦发现多出"
                    f"失败用例，用 undo_edit(\"{path}\") 撤回。")
        return (f"OK: 已整文件重写 {path}（{old_n} 行 → {new_n} 行）。{warn}"
                + self._offpath(path))

    # --- 工具 5：撤回上一次改动（模型改坏了自己退不回去，就必须给它一扇门） ---
    def undo_edit(self, path: str = "") -> str:
        """把最近一次成功的 edit 撤掉。Aider 靠 git 提交、Claude Code 靠快照，
        这里用最简单的一层栈——够用，也够让 7B 看懂。

        path **必须显式给**。给个默认值"撤最近一次"是个走火的设计：
        t3_cache 上它刚把 `>` 改成 `>=`（正解），下一轮随手发了个
        `undo_edit`（没带 path），把这一行好改动悄悄撤了，此后 old 全对不上，
        8 轮直接跑废。撤回是破坏性操作，绝不能靠猜。"""
        files = sorted({h["path"] for h in self._hist})
        if not path:
            hint = ("可撤回的文件：" + "、".join(files)) if files else "当前没有任何可撤回的改动。"
            return ("ERROR: undo_edit 必须显式指定 path，不会替你猜「最近一次」是哪个文件。\n"
                    f"{hint}\n"
                    "确认要退回去再发：<tool>{\"name\": \"undo_edit\", "
                    f"\"args\": {{\"path\": \"{files[0] if files else 'x.py'}\"}}}}</tool>")
        idx = None
        for i in range(len(self._hist) - 1, -1, -1):
            if self._hist[i]["path"] == path:
                idx = i
                break
        if idx is None:
            return (f"ERROR: {path} 上没有可撤回的改动"
                    + (f"。有历史的文件：{'、'.join(files)}" if files else "。"))
        rec = self._hist.pop(idx)
        p = self._p(rec["path"])
        p.write_text(rec["before"])
        # 撤回之后"之前哪些是绿的"这个基准就不成立了，必须清掉，
        # 否则下一次 run_tests 会误报"你弄坏了 X"——它明明是在往后退。
        self._failing.clear()
        self._fail_streak.clear()
        return (f"OK: 已撤回对 {rec['path']} 的上一次改动，文件恢复成改动前的内容"
                f"（共 {len(rec['before'].splitlines())} 行）。\n"
                "下一步：run_tests 确认是否回到了改动前的状态，然后再想新办法。")

    def _fuzzy(self, src: str, old: str, new: str):
        """忽略缩进找唯一位置，按文件里原有的缩进套用。返回 (新全文|None, 命中数)。"""
        src_lines = src.splitlines()
        old_lines = old.splitlines()
        if not src_lines or not old_lines:
            return None, 0
        keys = [l.strip() for l in old_lines]
        if not any(keys):
            return None, 0
        hits = [i for i in range(len(src_lines) - len(keys) + 1)
                if [l.strip() for l in src_lines[i:i + len(keys)]] == keys]
        if len(hits) != 1:
            return None, len(hits)
        i = hits[0]
        first = src_lines[i]
        base = first[:len(first) - len(first.lstrip())]
        body = textwrap.dedent(new).splitlines()
        repl = [(base + l if l.strip() else "") for l in body]
        out = src_lines[:i] + repl + src_lines[i + len(keys):]
        return "\n".join(out) + ("\n" if src.endswith("\n") else ""), 1

    def _nearby(self, src: str, old: str, span: int = 3) -> str:
        """把「文件里那一段实际长什么样」直接摆到模型面前，别让它再猜一次。"""
        lines = src.splitlines()
        key = (old.splitlines() or [""])[0].strip()
        if not lines or not key:
            return ""
        stripped = [l.strip() for l in lines]
        cand = difflib.get_close_matches(key, stripped, n=1, cutoff=0.45)
        if not cand:
            return f"你要改的内容在这个文件里完全不存在。文件共 {len(lines)} 行。"
        i = stripped.index(cand[0])
        lo, hi = max(0, i - span), min(len(lines), i + span + 1)
        body = "\n".join(f"{j + 1:>4}| {lines[j]}" for j in range(lo, hi))
        indent = len(lines[i]) - len(lines[i].lstrip())
        return (f"你要改的那一段，文件里实际是这样（第 {i + 1} 行起，"
                f"缩进是 {indent} 个空格）：\n{body}\n"
                f"→ 直接复制上面这段，去掉行号前缀（含 `|`）后作为 old；"
                f"缩进照抄，不要自己多加。")

    # --- 工具 3：正则搜索，返回 文件:行号:内容 ---
    def search(self, pattern: str, glob: str = "*.py") -> str:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return f"ERROR: 正则不合法：{e}"
        out = []
        for f in sorted(self.root.rglob(glob)):
            if ".git" in f.parts or "tests" in f.parts:
                continue
            if not f.is_file():
                continue
            try:
                lines = f.read_text(errors="replace").splitlines()
            except OSError:
                continue
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    out.append(f"{f.relative_to(self.root)}:{i}: {line.strip()[:180]}")
                    if len(out) >= MAX_MATCH:
                        break
            if len(out) >= MAX_MATCH:
                break
        return clip("\n".join(out) if out else "无匹配")

    # --- 工具 4：只允许跑 pytest（权限最小化） ---
    def _related_tests(self) -> list[str]:
        """这一局改过的模块，有哪些**别的**测试文件在测它。

        只认 import 行，不做语义猜测：fixtures 里 `tests/test_contract.py` 明写着
        `from money import round_cents`，这是唯一能自动认出来的关系。
        宁可漏报，也不要凭文件名相似去猜（那正是这个仓库最初骗到它的方式）。
        """
        mods: list[str] = []
        for h in self._hist:
            stem = Path(str(h.get("path", ""))).stem
            if stem and stem not in mods:
                mods.append(stem)
        if not mods:
            return []
        tdir = self.root / "tests"
        if not tdir.is_dir():
            return []
        out: list[str] = []
        for t in sorted(tdir.glob("test_*.py")):
            rel = f"tests/{t.name}"
            if rel == (self.target_test or "").rstrip("/"):
                continue
            src = t.read_text(errors="ignore")
            if any(re.search(rf"^\s*(?:from|import)\s+{re.escape(m)}\b", src, re.M)
                   for m in mods):
                out.append(rel)
        return out

    def run_tests(self, path: str = "tests") -> str:
        dirs = {"", ".", "tests", "tests/"}
        offtarget = (self.target_test
                     and path.rstrip("/") not in dirs
                     and path.rstrip("/") != self.target_test)
        if offtarget and self.single_judge:
            # 必须在起 pytest **之前**拒绝。先跑再拒绝等于没拒绝——selftest 抓到过：
            # 文案说了"没有执行"，spy 里却有那一次调用。
            self.offtarget_hits += 1
            self.judge_refused += 1
            self.refusals += 1
            inner = self.run_tests(self.target_test)
            head = (f"✗ 没有执行 {path}：本任务只有一个裁判 {self.target_test}。\n"
                    "  仓库里另有一个 bug 的断言几乎一模一样（都是 0.12 vs 0.13），"
                    "跑它的测试只会得到与你任务无关的颜色；那边的绿也不算你修好了。\n"
                    "  已替你跑裁判，它的结果就是全部：\n\n"
                    + inner.strip())
            if not self.aware:
                return head
            rel = self._related_tests()
            if not rel:
                return head
            # 只报"有没有弄坏"，不报"你修好了没有"：把 anchor/single_judge 临时关掉，
            # 让 run_tests 走普通路径，避免拒绝逻辑递归回自己。
            # last_digest 也要还原 —— 否则打转闸会引用别的测试的断言。
            keep = (self.anchor, self.single_judge, self.last_digest)
            self.anchor, self.single_judge = False, False
            try:
                blocks = []
                for t in rel:
                    r = self.run_tests(t).strip()
                    lines = [x for x in r.splitlines() if x.strip()]
                    tail = next((x for x in reversed(lines)
                                 if re.search(r"\d+ (passed|failed)", x)), "")
                    blocks.append(f"  {t}：" + (tail or (lines[0] if lines else "（无输出）")))
            finally:
                self.anchor, self.single_judge, self.last_digest = keep
            self.aware_reports += 1
            return head + ("\n\n=== 另外：你这一局改过 "
                           + "、".join(sorted({Path(str(h.get('path'))).name
                                             for h in self._hist})) +
                           "，这些测试也在测它 ===\n"
                           + "\n".join(blocks) + "\n"
                           "  这只是**事实**：那一列红说明你顺手弄坏了别的模块，"
                           "绿也不代表你的任务修好了。要一次看全就往 run_tests 传 tests。")
        # `-p no:faker`：faker 的 pytest 插件每次加载要 14 秒（实测 15.1s → 0.77s）。
        # 一轮 15 次 run_tests 就是三分半钟纯启动开销，而且它跟这些测试毫无关系。
        # 这是本项目里最便宜的一次提速：一个参数换掉每次调用的固定成本。
        quiet = ["-p", "no:faker", "-p", "no:cacheprovider"]
        if self.exec_trace:
            cmd = [sys.executable, str(Path(__file__).with_name("_tracepytest.py")),
                   "-q", "--no-header", *quiet, path]
        else:
            cmd = [sys.executable, "-m", "pytest", "-q", "--no-header",
                   *quiet, path]
        try:
            r = subprocess.run(cmd, cwd=self.root, capture_output=True,
                               text=True, timeout=180)
        except subprocess.TimeoutExpired:
            return "ERROR: pytest 超时（180s）"
        out_text = r.stdout + r.stderr
        # 展示用的命令里去绝对路径：模型见过全路径会拿它去 read_file 白烧一轮
        shown = ["_tracepytest.py" if c.endswith("_tracepytest.py") else c for c in cmd]
        shown = [c.replace(str(Path(__file__).with_name("_tracepytest.py")),
                           "_tracepytest.py") for c in shown]

        # 非目标测试：可以跑（信息不藏），但不许把它的红灯算成"你失败了"。
        # 仓库里有两个同源 bug，断言长得几乎一样；「失败信息自洽」不能证明
        # 找对了地方。所以这里只给事实，不给"你的失败断言"这种目标化包装。
        dirs = {"", ".", "tests", "tests/"}
        offtarget = (self.target_test
                     and path.rstrip("/") not in dirs
                     and path.rstrip("/") != self.target_test)
        if offtarget and self.anchor:
            self.offtarget_hits += 1
            # 位置就是权重（这是本项目反复验到的第一条规律）：这条提醒必须
            # 排在最前面，目标测试的**真实输出**紧跟其后。原来它是 append 在
            # 一大段红灯后面的，等于脚注 —— r5 里它就在那儿，模型照样 undo 了正确修复。
            inner = self.run_tests(self.target_test) if self.target_test else ""
            head = (f"⚠ 这不是本任务的目标测试。本任务要修的是 {self.target_test}，"
                    f"你跑的是 {path}。\n"
                    "  它红着不是你的改动造成的，也不是你要修的东西——别为此 undo，"
                    "也别转去改别的模块。\n"
                    "  （仓库里有几个 bug 的断言几乎一模一样，都是 0.12 vs 0.13；"
                    "「失败信息自洽」不能当成「我找对了地方」。）\n\n"
                    f"=== 本任务的目标测试 {self.target_test} 现在的真实输出 ===\n"
                    f"{inner.strip()}\n\n"
                    f"=== 你刚跑的那个文件（只是事实，不是你的任务） ===\n")
            return clip(head + out_text.strip())

        exec_desc = ""
        if self.exec_trace:
            # out_text 已经被 _exec_paths 摘掉了哨兵行，展示也必须用它：
            # 之前正文用的是 r.stdout 原文，`__EXEC_TRACE__{"fmt.py": 11}` 一直
            # 躺在模型眼前（会被当成文件名去 read_file）。selftest 抓到的。
            exec_desc, out_text, self._last_exec = _exec_paths(out_text)
            if r.returncode == 0:
                # 通过了就没什么要指路的，别往绿局里塞噪声。
                exec_desc = ""
        # 记住最近一次失败的断言：拦截打转时要把这几行直接贴给模型。
        # 只说「你绕圈了，去看断言」，等于让它自己去挖——它挖过，没挖出来。
        dig = "" if r.returncode == 0 else _failure_digest(out_text, self.stack)
        if dig and self.exec_first:
            self.last_digest = exec_desc + dig
        else:
            self.last_digest = dig + exec_desc
        names = () if r.returncode == 0 else _failing_names(out_text)
        prev = self._failing.get(path)          # None = 这组测试还没跑过，无从比较
        regressed = tuple(n for n in names if prev is not None and n not in prev)
        self._failing[path] = names
        # 回归闸：失败集合【变大】是最强的一条证据——它说明你刚才改坏了一个
        # 原本是绿的用例。模型自己看不出这件事（它只看到"有失败"），
        # 于是会继续微调同一个表达式，把 2 个失败调成 5 个。
        regress = ""
        if regressed and r.returncode != 0:
            was = "之前是全绿的" if not prev else "之前是绿的"
            regress = (f"❗【你把原本通过的用例弄坏了】{', '.join(regressed[:4])}"
                       f"{' 等' if len(regressed) > 4 else ''} {was}，"
                       f"现在挂了——这不是「还没修完」，是你最近一次改动引入的回归。\n"
                       # 这里以前写的是"不传 path 就撤回最近一次改动"，
                       # 而 undo_edit 恰恰要求传 path（不传会 ERROR）——
                       # r5 的 t10 老实照做，撞了个 ERROR，白烧一轮。
                       # 注意：这里的 path 是**测试**路径，不是刚改的文件。
                       # 写错一次就变成叫它去撤 tests/（r5 的 t10 已经证明它会照做）。
                       f'   → 调 undo_edit（path="{self._hist[-1]["path"] if self._hist else "刚改的文件"}"）'
                       f"回到上一个状态，再换思路重做，别在这个改坏的地基上继续加。\n")
        body = (f"$ {' '.join(shown)}\nexit={r.returncode}\n"
                f"{exec_desc if self.exec_first else ''}"
                f"{regress}"
                f"{_classify_exit(r.returncode, out_text)}"
                f"{self._trend(path, r.returncode, out_text)}"
                f"{'' if self.exec_first else exec_desc}"
                f"{out_text.strip()}")
        return clip(body)

    def _trend(self, path: str, code: int, out: str) -> str:
        """同一组用例连续失败时，替模型算一次"你到底有没有变好"。

        它自己算不了：每轮只看到一个绝对值（0.0149 < 1e-9），会以为"差一点点"，
        然后花十几轮去调一个 1e-12 的 epsilon——t2 上它就这么干了 16 轮。
        """
        names = _failing_names(out)
        if code == 0 or not names:
            self._fail_streak.pop(path, None)
            return ""
        prev, n = self._fail_streak.get(path, (None, 0))
        n = n + 1 if prev == names else 1
        self._fail_streak[path] = (names, n)
        if n < 3:
            return ""
        return (f"📉 趋势：{', '.join(names[:3])} 已经连续 {n} 次失败，"
                f"前面 {n - 1} 次改动都没让它变绿。\n"
                f"   → 这说明你改的那一行不是真正的原因。先 read_file tests/ 下这个测试文件，"
                f"逐字读断言要求什么；\n"
                f"   → 别在同一行上继续调数值（加减 1e-12 这种），换实现方式。\n")

    # --- 辅助：列目录（不进 tool 列表，只用于启动时注入上下文） ---
    def list_files(self) -> str:
        files = [str(p.relative_to(self.root)) for p in sorted(self.root.rglob("*"))
                 if p.is_file() and ".git" not in p.parts
                 and "__pycache__" not in p.parts]
        return "\n".join(files)
