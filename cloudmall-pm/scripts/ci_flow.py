#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/ci_flow.py
CI 里的"造数流程"：把两条业务链路 + 一次部分退款跑一遍，
让 03-checks.sql 里的断言有真实数据可判（空库跑断言 = 全绿但什么都没证明）。

链路：
    ① 品牌版单店：3 个帆布包（207.00，SINGLE 单子订单）
    ② 平台版合单：四件套+茶叶+马克杯（拆 3 单，含平台补贴与积分抵扣）
    ③ 部分退款：对 ① 退 50，验证佣金反向冲回（COMMISSION_REV）
    ⓪ 埋点造流：track.py synth 造 120 个"逛"的会话，吐出一个可下单的会话号（M17）
    ④ 埋点幂等：同一个 event_no 报两次，只应入一条
    ⑤ 看板：mall.py events 真跑 B10–B13（语法解析过 ≠ 能跑）
    ⑥ 负向用例：超额退款必须被前置拦下
    ⑦ 拼团成团：3 人团全员付款 → SUCCESS（R12/R13/R14 的依据）
    ⑧ 拼团超时：造一个过期团跑 sweep，验证"占位释放后人数要减回来"
    ⑨ CPS：归因 → 结算 → 再退款 → 冲回（R15–R18 的依据）
    ⑩ 对账：造账单（注入四类差异）→ 比对 → 指派动作（R19–R21 的依据）
    ⑪ 进件：缺材料被拦 → 补齐提交 → 驳回重提 → 签约开通（R22–R24 的依据）
    ⑫ 支付协议：正常/伪造/金额不符/重放四种通知各打一次（R25–R28 的依据）"

依赖 mall.py 的 CLI，不重复实现业务逻辑 —— CI 验的就是"这条命令链能不能跑通"。
"""
import os
import subprocess
import sys

import pymysql

HERE = os.path.dirname(os.path.abspath(__file__))
MALL = os.path.join(HERE, "mall.py")

DB = dict(host=os.getenv("CM_HOST", "127.0.0.1"), port=int(os.getenv("CM_PORT", "3306")),
          user=os.getenv("CM_USER", "root"), password=os.getenv("CM_PASS", ""),
          database=os.getenv("CM_DB", "cloudmall"), charset="utf8mb4", autocommit=True)


def run(*args, expect_fail=False):
    cmd = [sys.executable, MALL] + list(args)
    print("$ mall.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-800:])
    if r.stderr.strip():
        print(r.stderr.strip()[-800:])
    if expect_fail:
        if r.returncode == 0:
            raise SystemExit(f"这条命令本该失败却成功了：{args}")
        return
    if r.returncode != 0:
        raise SystemExit(f"命令失败：{args}")


def run_track(*args):
    cmd = [sys.executable, os.path.join(HERE, "track.py")] + list(args)
    print("$ track.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-600:])
    if r.returncode != 0:
        print(r.stderr.strip()[-600:])
        raise SystemExit(f"track.py 失败：{args}")
    return r.stdout


RECON = os.path.join(HERE, "reconcile.py")


def run_recon(*args):
    cmd = [sys.executable, RECON] + list(args)
    print("$ reconcile.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-1500:])
    if r.returncode != 0:
        print(r.stderr.strip()[-800:])
        raise SystemExit(f"reconcile.py 失败：{args}")
    return r.stdout


CPS = os.path.join(HERE, "cps.py")


def run_cps(*args):
    cmd = [sys.executable, CPS] + list(args)
    print("$ cps.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-1200:])
    if r.returncode != 0:
        print(r.stderr.strip()[-800:])
        raise SystemExit(f"cps.py 失败：{args}")
    return r.stdout


MCH = os.path.join(HERE, "mch.py")


def run_mch(*args):
    cmd = [sys.executable, MCH] + list(args)
    print("$ mch.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-1500:])
    if r.returncode != 0:
        print(r.stderr.strip()[-800:])
        raise SystemExit(f"mch.py 失败：{args}")
    return r.stdout


PAYGATE = os.path.join(HERE, "paygate.py")


def run_paygate(*args):
    cmd = [sys.executable, PAYGATE] + list(args)
    print("$ paygate.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-1500:])
    if r.returncode != 0:
        print(r.stderr.strip()[-800:])
        raise SystemExit(f"paygate.py 失败：{args}")
    return r.stdout


GROUP = os.path.join(HERE, "group.py")


def run_group(*args):
    cmd = [sys.executable, GROUP] + list(args)
    print("$ group.py " + " ".join(args))
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip()[-800:])
    if r.returncode != 0:
        print(r.stderr.strip()[-800:])
        raise SystemExit(f"group.py 失败：{args}")
    return r.stdout


def open_and_expire():
    """开一个只有团长占位、没人付款的团，并把过期时间推到过去。"""
    out = run_group("open", "--sku", "9", "--member", "2")
    ino = None
    for line in out.splitlines():
        if "instance_no" in line:
            ino = line.split("'instance_no': '")[1].split("'")[0]
            break
    if not ino:
        raise SystemExit("没能从 group.py open 的输出里解析出团号")
    c = pymysql.connect(**DB)
    with c.cursor() as cur:
        cur.execute("""UPDATE group_instance
                       SET expire_at = DATE_SUB(NOW(), INTERVAL 1 MINUTE)
                       WHERE instance_no=%s""", (ino,))
    return ino


def check_released(ino):
    """超时团跑完 sweep 之后：状态 FAILED、占位清 0。"""
    c = pymysql.connect(**DB)
    with c.cursor() as cur:
        cur.execute("""SELECT status, joined_count FROM group_instance
                       WHERE instance_no=%s""", (ino,))
        st, joined = cur.fetchone()
        cur.execute("""SELECT COUNT(*) FROM group_member
                       WHERE instance_no=%s AND status='PENDING'""", (ino,))
        pending = cur.fetchone()[0]
    print(f"  超时团 {ino}：status={st} joined_count={joined} 未付占位={pending}")
    if st != "FAILED" or joined != 0 or pending != 0:
        raise SystemExit(f"超时关团没清干净：status={st} joined={joined} pending={pending}")


def latest_pay_no():
    c = pymysql.connect(**DB)
    with c.cursor() as cur:
        cur.execute("SELECT pay_no FROM payment_order ORDER BY id DESC LIMIT 1")
        v = cur.fetchone()[0]
    c.close()
    return v


def count_event(event_no):
    c = pymysql.connect(**DB)
    with c.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM event_log WHERE event_no=%s", (event_no,))
        v = cur.fetchone()[0]
    c.close()
    return v


def orders_of(pay_no):
    c = pymysql.connect(**DB)
    with c.cursor() as cur:
        cur.execute("""SELECT order_no FROM `order`
                       WHERE payment_order_id=(SELECT id FROM payment_order WHERE pay_no=%s)
                       ORDER BY id""", (pay_no,))
        v = [r[0] for r in cur.fetchall()]
    c.close()
    return v


def main():
    # ⓪ 先造"逛"的流量。M17 起 synth 只造落地/详情/加购/结算，**不造下单和支付**：
    #    订单和支付必须由业务真的发生，否则漏斗末端的转化率就是编的。
    out = run_track("synth", "--sessions", "120", "--seed", "42", "--pick", "1")
    sid = ""
    for line in (out or "").splitlines():
        if line.strip().startswith("PICK="):
            sid = line.strip().split()[0].split("=", 1)[1]
            break
    if not sid:
        raise SystemExit("synth 没吐出可下单的会话号（PICK=），漏斗末两格会接不上")
    print(f"  → 下面用会话 {sid} 做真实下单：漏斗 ①②③ 是合成流量，④⑤ 是真实业务")

    # ① 品牌版单店（带会话：这张单会接进漏斗，而不是孤零零躺在交易表里）
    run("order", "--items", "1:3", "--member", "2", "--session", sid, "--source", "search")
    pay1 = latest_pay_no()
    run("pay", "--pay-no", pay1)
    for o in orders_of(pay1):
        run("ship", "--order-no", o, "--express", "顺丰", "--no", "SF0001")
        run("confirm", "--order-no", o)
    brand_order = orders_of(pay1)[0]

    # ② 平台版合单（三家）
    run("order", "--items", "8:1,5:2,3:1", "--member", "1", "--points", "500")
    pay2 = latest_pay_no()
    run("pay", "--pay-no", pay2)
    for o in orders_of(pay2):
        run("ship", "--order-no", o, "--express", "中通", "--no", "ZT0002")
        run("confirm", "--order-no", o)

    # ③ 部分退款：验证佣金冲回（R6b 双向守）
    run("refund", "--order-no", brand_order, "--amount", "50", "--reason", "尺码不合适")

    # ③b 退货退款：多一段 RETURNING（等买家寄回），五站白名单开始真的被走一遍。
    #     不给 --amount = 按该行实付全退，于是这单会走到 REFUNDED——
    #     R39（REFUNDED 必须全部行退满）才有东西可判，否则它永远空转。
    o_ret = orders_of(pay2)[0]
    run("refund", "--order-no", o_ret, "--type", "RETURN_REFUND", "--reason", "面料不符")

    # ③c 换货：全程不碰资金（R38 判"换货不得有退款流水"）。
    #     换货目标 SKU 必须真存在——不存在就该当场失败，而不是写一条指向空气的记录。
    o_ex = orders_of(pay2)[1]
    run("refund", "--order-no", o_ex, "--type", "EXCHANGE", "--exchange-sku", "4",
        "--reason", "颜色不喜欢，换一件")

    # ④ 埋点幂等：同一个 event_no 报两次，第二次必须被唯一索引挡掉
    #    （这条链路的意义：前端重试、刷新、双发都不该把漏斗灌成两倍）
    run_track("report", "--type", "page_view", "--session", sid,
              "--event-no", "EV-DEMO-DUP-0001", "--source", "search")
    # 光"没报错"不算幂等：得查库确认只入了一条（同号报两次 ≠ 两条）
    n = count_event("EV-DEMO-DUP-0001")
    if n != 1:
        raise SystemExit(f"埋点不幂等：同一个 event_no 报了两次，库里却有 {n} 条")
    print(f"  ✔ 同号重报两次，event_log 里仍是 {n} 条（唯一索引 + INSERT IGNORE）")
    run_track("report", "--type", "page_view", "--session", sid,
              "--event-no", "EV-DEMO-DUP-0001", "--source", "search")

    # ⑤ 出流量/漏斗看板：sqlglot 只能证明"语法能解析"，
    #    函数/视图能不能真跑只有 MySQL 说了算 → 必须在这里真跑一遍
    run("events")

    # ⑥ 负向用例：超额退款必须被前置拦下（这条是"断言守不住的部分靠代码守"）
    run("refund", "--order-no", brand_order, "--amount", "99999", "--reason", "超额测试",
        expect_fail=True)

    # ⑦ 拼团成团：3 人团（SKU 9 蜡烛，59 元）全员付款 → SUCCESS
    #    这条链路会把 R12/R13/R14 从"永远为空的断言"变成"真的在判东西"
    run_group("demo")

    # ⑧ 拼团超时：开团后一个人都没付，把过期时间改到过去，再跑 sweep
    #    验证的不是"能关团"，而是"关团时 joined_count 必须减回来"（不减 R12 立刻红）
    expired = open_and_expire()
    run_group("sweep")
    check_released(expired)

    # ⑨ CPS 分销：归因 → 结算（售后期 0 天，演示用）→ 再退 30 → 冲回差额
    #    整条时间轴一次走完：付款 < 确认收货 < 结算 < 又退款
    run_cps("demo")

    # ⑩ 对账：账单注入了四类差异，再比对 + 指派动作。
    #    断言 R21 会检查"四类是否齐全"——注入没生效的话，R19/R20 全绿也毫无意义
    run_recon("demo")

    # ⑪ 进件：全流程走一遍（含"材料不齐被拦"和"驳回重提"两条负向路径）。
    #    这条链路里每一次状态变化都会写 mch_apply_log，R23 才有东西可判
    run_mch("demo")

    # ⑫ 支付协议：四种回调各打一次，只有第一种真的入账。
    #    R26 判"没验过的没入账"，R27 判"入账金额对得上"，R28 判"没有验过却不入账的"
    run_paygate("demo")

    # ⑬ 最后再看一眼漏斗：此刻库里所有支付单都有事件了（①② 是这里造的，
    #    group/cps/paygate 的单是各自脚本通过 mall.pay_order 支付的）。
    #    这一次 events 才是"接通之后"的样子，也是 CI 日志里唯一可信的基线数字。
    run("events")

    print("\n✔ 造数完成：品牌 1 单 + 平台 1 单（拆 3）+ 退款 1 笔"
          " + 埋点 120 会话 + 看板 1 轮 + 负向用例 1 个"
          " + 拼团成团 1 个（3 人）+ 超时关团 1 个 + CPS 归因结算冲回 1 轮"
          " + 对账 1 批（四类差异各 1 笔）"
          " + 进件 1 条链路（含 1 次驳回）+ 支付回调 4 种结果各 1 条"
          " + 埋点：120 个合成会话（只逛）+ 1 条真实下单会话 + 1 次幂等重报")


if __name__ == "__main__":
    main()