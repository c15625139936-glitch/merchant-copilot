"""按臂对比。数据全部来自 results.jsonl，不再靠一次性 grep 脚本。

每一列都对应一个我能据此下结论的问题：

- 通过 / 区间：有没有真的变好（n=10 时区间仍然很宽，不要过度解读点估计）
- 轮数中位/最大：信号有没有进入决策。**轮数不动 = 它没看见**，
  这一条比通过率更早给出答案（repo map 就是这样被判死的）
- 到 fmt.py 的局数：导航有没有解决
- 在 money.py 上的局数：磁铁有没有松开
- 闸拦 / 偏离提醒：新加的干预到底有没有被触发。**触发 0 次就不可能是它起的作用**，
  这一列能直接排除"改了但没生效"的假结论
"""
from __future__ import annotations

import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results.jsonl"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return max(0.0, (c - r) / d), min(1.0, (c + r) / d)


def _want_code() -> str:
    """从命令行取 --code（"latest" 或一个指纹）。空串 = 不过滤。

    为什么要这个：一批新实验跑完，results.jsonl 里还躺着上一代指纹的旧行，
    硬闸会直接拒表（对），但也让人没法看新一批（不对）。
    显式指定指纹就把两者分开，同时把"排除了几行旧版"打出来 —— 不许静默排除。
    """
    argv = sys.argv
    for i, a in enumerate(argv):
        if a == "--code" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--code="):
            return a.split("=", 1)[1]
    return ""


def ctx_spread(rows: list[dict]) -> dict[str, set]:
    """每个臂用过的 `num_ctx`。

    上下文档位**不进 harness 指纹**（指纹只哈希 `lab/*.py` 的内容），所以
    "同一个指纹、不同 num_ctx" 的批次在表上完全看不出来。第四十三轮就是这么
    撞上的：`best` 5 局是 16384，`pathgate` 前 2 局是 8192（新开的终端没有重新
    `export LLM_NUM_CTX`，退回默认值），两臂并排比轮数、比到访，
    差的那一档全在预算上，跟干预无关。

    一条读数只在**同一 num_ctx** 下才有意义，所以这件事必须摊到表上，不能只活在
    别人的记忆里。这里只负责统计：臂内混档 → 拒表（n 假）；臂间不同 → 只警告。
    """
    per: dict[str, set] = defaultdict(set)
    for r in rows:
        per[r.get("arm") or "（早期批次）"].add(r.get("num_ctx"))
    return per


def report(rows: list[dict], arms: list[str] | None = None) -> None:
    """把结果行打成归因表。抽出来是为了让 rescan.py 能复用同一套口径 ——

    表格口径只许有一处。上一次给它加"空改"这列时若两边各写一遍，
    很快就会出现"同一个数在两个脚本里不一样"，然后没人再信这张表。
    """

    want = _want_code()
    if want:
        if want == "latest":
            # 取 results.jsonl 的**最后一行**：那一行是刚写完的。
            # 不能用 rows[-1]——去重时位置留在原处，最后一行不一定是最新的。
            latest = ""
            try:
                tail = [x for x in RESULTS.read_text().splitlines() if x.strip()]
                latest = json.loads(tail[-1]).get("code") or "（无指纹·旧版）"
            except (OSError, IndexError, ValueError):
                latest = ""
            want = latest
            if not want:
                print("✗ --code latest 取不到指纹（results.jsonl 空或最后一行坏了），不出表")
                raise SystemExit(2)
        keep = [r for r in rows if (r.get("code") or "（无指纹·旧版）") == want]
        dropped = len(rows) - len(keep)
        print(f"只比指纹 {want}：保留 {len(keep)} 行，"
              f"排除 {dropped} 行别的版本（{sorted({(r.get('code') or '（无指纹·旧版）') for r in rows} - {want})}）")
        rows = keep

    # 先看有没有混版本：同一个（任务, 臂）里出现两个 harness 指纹，
    # 说明这一臂被中断过、前后是两版代码。这样的 n 是假的，宁可不出表。
    fps: dict[tuple, set] = defaultdict(set)
    for r in rows:
        # 没有指纹的行是"加指纹之前"的批次，也算一个版本：
        # 用户那台机器上 best 臂正是 9 行旧版 + 1 行新版，不加这一条就漏过去了。
        fps[(r.get("task", "?"), r.get("arm") or "（早期批次）")].add(
            r.get("code") or "（无指纹·旧版）")
    mixed = {k: v for k, v in fps.items() if len(v) > 1}
    if mixed and "--allow-mixed" not in sys.argv:
        print("✗ 这些臂里混了两个以上 harness 版本，n 不可信，不出表：")
        for (t, a), v in mixed.items():
            print(f"    {t} / {a}：{', '.join(sorted(v))}")
        print("\n  多半是某一臂跑到一半被打断（磁盘满 / Ctrl-C / 断网）。")
        print("  处理：把那一臂重跑满 n；确实要强行看，加 --allow-mixed。")
        print("  只想看刚跑完的这一代：加 `--code latest`（会打印排除了几行旧版）。")
        # 必须真的让进程非 0 退出：report() 的返回值没人看，
        # 而"出了警告但退出码 0"会被 arms.py 当成正常结束。
        raise SystemExit(2)

    # 上下文档位：臂内混档 → n 假，拒表；臂间不同 → 警告（同批不可比）。
    ctx = ctx_spread(rows)
    bad_ctx = {k: v for k, v in ctx.items() if len(v) > 1}
    if bad_ctx:
        print("✗ 这些臂里用了两个以上 num_ctx，n 不可信，不出表：")
        for a, v in bad_ctx.items():
            print(f"    {a}：{sorted(str(x) for x in v)}")
        print("\n  多半是臂跑到一半换了终端 / 没重新 export LLM_NUM_CTX。")
        print("  处理：把那一臂在同一 num_ctx 下重跑满 n（旧行搬到别处，别删）。")
        raise SystemExit(2)
    # 被睡眠/限速污染的行：单轮 >60 秒。时间类判据全部作废，通过率仍可读。
    sus = [r for r in rows if r.get("suspect")]
    if sus:
        by_arm = defaultdict(int)
        for r in sus:
            by_arm[r.get("arm") or "（早期批次）"] += 1
        print(f"⚠ {len(sus)} 行单轮耗时 >60 秒（"
              + "、".join(f"{a} {n}" for a, n in by_arm.items())
              + "）：**耗时类判据作废**（电池限速 / 合盖睡眠会伪造 secs），通过率仍可读")
    pw = defaultdict(set)
    for r in rows:
        pw[r.get("arm") or "（早期批次）"].add(r.get("power") or "?")
    print("电源：" + "  ".join(f"{a}={sorted(v)}" for a, v in pw.items()))

    label = {a: next(iter(v)) for a, v in ctx.items()}
    print("上下文 num_ctx：" + "  ".join(f"{a}={label[a]}" for a in label))
    if len({str(x) for x in label.values()}) > 1:
        print("⚠ 臂之间 num_ctx 不同：这张表**不能横向比**。轮数、到访、压缩次数"
              "都受预算支配，差的那一档归因不到干预上。")

    by = defaultdict(list)
    for r in rows:
        by[(r.get("task", "?"), r.get("arm") or "（早期批次）")].append(r)

    order = {a: i for i, a in enumerate(arms or [])}
    keys = sorted(by, key=lambda k: (k[0], order.get(k[1], 99), k[1]))

    print(f"{'任务':<14}{'臂':<10}{'n':>3}{'通过':>6}{'区间':>13}"
          f"{'轮数中位/最大':>14}{'fmt.py':>8}{'money':>7}{'闸拦':>6}{'路拦':>6}{'│空改':>6}"
          f"{'跑错':>6}{'裁判拒':>7}{'告知':>6}{'p2p坏':>7}{'提醒':>6}")
    print("-" * 102)
    for k in keys:
        g = by[k]
        n = len(g)
        ok = sum(1 for r in g if r["passed"])
        lo, hi = wilson(ok, n)
        turns = [r.get("turns", 0) for r in g]
        med = st.median(turns) if turns else 0
        mx = max(turns) if turns else 0
        # 到过 fmt.py 的局数（不是次数）：只要那一局碰过一次就算到了
        nf = sum(1 for r in g
                 if any(x.endswith(":fmt.py") for x in (r.get("touch") or {})))
        nmon = sum(1 for r in g
                   if any(x.endswith(":money.py") for x in (r.get("touch") or {})))
        gate = sum(r.get("gate_block", 0) for r in g)
        # 执行路径闸拦了几次。"不在路径上的改动不落地"是不是真的落地被拦，
        # 只有这一列能证明；0 = 闸没生效，后面的读数全部无效。
        pblk = sum(r.get("path_block", 0) for r in g)
        noop = sum((r.get("gate_detail") or {}).get("noop", 0) for r in g)
        offp = sum(r.get("offpath_hit", 0) for r in g)
        # 裁判唯一化拒绝了几次。这一列必须能看见：
        # 判据第一条就是"judge_refused ≥1"，表里没有它，等于让人盲跑。
        jref = sum(r.get("judge_refused", 0) for r in g)
        # "你弄坏了别的模块"这条事实报出去几次。为 0 = 通道没接上，
        # 那么 p2p 不变就只是"它还是不知道"，不是"知道了也没用"。
        awr = sum(r.get("aware_reports", 0) for r in g)
        # 收尾时把基线绿测试弄坏了几局。判据"p2p 失败率"直接看这一列，
        # 否则只能回到 results.jsonl 手抠，表就白打了。
        pbad = sum(1 for r in g if r.get("pass_to_pass") is False)
        # 跑错测试文件：它跑的是别的任务的测试（两端断言长得几乎一样），
        # 于是红灯被当成"我的修改失败"。r5 的整条死链就起于此。
        #
        # 口径：只算**真的跑了**的。judge 臂里被拒掉的调用根本没进 pytest，
        # 记在"裁判拒"列；两边都记会让同一件事被数两次，而且 12 会看着像 12 次污染。
        # （offtarget 的口径 = 路径不在全量目录且 ≠ 目标测试，与拒绝判据同一个谓词，
        #   所以相减是精确的，不是估算。）
        offr = max(0, sum(r.get("offtarget", 0) for r in g) - jref)
        print(f"{k[0]:<14}{k[1]:<10}{n:>3}{ok:>6}{f'{lo:.0%}-{hi:.0%}':>13}"
              f"{f'{med:g} / {mx}':>14}{nf:>6}/{n}{nmon:>5}/{n}"
              f"{gate:>6}{pblk:>6}{noop:>6}{offr:>6}{jref:>7}{awr:>6}{pbad:>5}/{n}{offp:>6}")

    # 电源混用时要单独说一句：轮数可以比，秒/轮不能比。
    pset = {r.get("power") for k in keys for r in by[k]}
    if len(pset) > 1:
        print(f"\n⚠ 这批里混了电源状态 {sorted(pset)}：轮数仍可比，秒/轮不可比。")

    print("\n读法（按这个顺序看，别从通过率开始）：")
    print("  1. 闸拦 / 提醒 / 裁判拒 为 0 → 这条干预根本没被触发，它不可能有效果，先修触发条件。")
    print("     （路拦=改动被\"不在执行路径上\"挡了几次；0 就是这道闸没生效）")
    print("     （跑错=真的跑了别的任务的测试；被裁判拒掉的调用不进这一列，进裁判拒列）")
    print("     （告知=拒绝时把「你改过的文件还有哪些测试在测它」报出去几次；0 就是通道没接上）")
    print("     （p2p坏=收尾时把基线绿测试弄坏了几局。判「它有没有顺手弄坏别人」就看这一列）")
    print("     （空改=语义空改动闸，读后=读后改闸；动手前确认那个 0 不是计数器看不见它）")
    print("  2. 轮数中位没有变化 → 信号没进入决策。这与通过率无关，先看这一列。")
    print("  3. 通过率差异要压在 95% 区间上看；n=10 时 10% 和 20% 是同义词。")


def main() -> int:
    # 带值的选项必须跳过后面的值，否则 `--code <指纹>` 的指纹会被当成任务名，
    # 于是 rows 被过滤空、表看起来"什么都没跑"。
    takes_value = {"--arms", "--code", "--run-base", "--dir"}
    tasks: list[str] = []
    _argv = sys.argv[1:]
    _i = 0
    while _i < len(_argv):
        a = _argv[_i]
        if a in takes_value:
            _i += 2
            continue
        if a.startswith("-"):
            _i += 1
            continue
        tasks.append(a)
        _i += 1
    arms = None
    if "--arms" in sys.argv:
        arms = sys.argv[sys.argv.index("--arms") + 1].split(",")
        tasks = [t for t in tasks if t not in arms]   # arms 是 list，原写法永远不相等
    if not RESULTS.exists():
        print("results.jsonl 还不存在")
        return 1

    rows = [json.loads(x) for x in RESULTS.read_text().splitlines() if x.strip()]
    # 去重：同一个（任务, 臂, 轮次）只认最后一条。
    # 同名臂跑第二遍时，第一遍的行会留在 results.jsonl 里，直接分组会让 n 翻倍、
    # 通过率被重复计权（第一批就撞上了：每臂 n=20，而实际只跑了 10 次）。
    dedup: dict[tuple, dict] = {}
    for r in rows:
        dedup[(r.get("task"), r.get("arm") or "", r.get("run"))] = r
    rows = list(dedup.values())
    if tasks:
        rows = [r for r in rows if r.get("task") in tasks]
    if arms:
        rows = [r for r in rows if (r.get("arm") or "default") in arms]

    report(rows, arms)
    return 0


if __name__ == "__main__":
    sys.exit(main())
