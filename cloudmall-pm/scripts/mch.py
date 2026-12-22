#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/mch.py
M16 上半场：商户进件状态机（DRAFT → SUBMITTED → REVIEWING → SIGNED → OPENED，可 REJECTED / FROZEN）。

为什么这一半能做得这么"实"：
    进件真正拿不到的是**资质原件**（营业执照、法人身份证、结算账户）。
    但产品工作量的 80% 是状态机、材料清单、驳回原因、有效期——这些 0 成本就能做真。

八条迁移，就是这张状态机的全部（R23 会把任何一条不在这张表上的迁移判成违规）：
    DRAFT→SUBMITTED      提交（必需材料齐）
    SUBMITTED→REVIEWING  渠道受理
    REVIEWING→REJECTED   驳回（材料/信息/类目/风控）
    REJECTED→SUBMITTED   改完再提交
    REVIEWING→SIGNED     审核通过 + 电子签约
    SIGNED→OPENED        渠道开通（回二级商户号）
    OPENED→FROZEN        风控/违规冻结
    FROZEN→OPENED        解冻

用法：
    python3 scripts/mch.py init   --merchant 4
    python3 scripts/mch.py upload --apply MA... --doc BUSINESS_LICENSE
    python3 scripts/mch.py submit --apply MA...
    python3 scripts/mch.py review --apply MA... [--reject MATERIAL --reason "营业执照模糊"]
    python3 scripts/mch.py sign   --apply MA...
    python3 scripts/mch.py open   --apply MA... --channel-mch 1900000004
    python3 scripts/mch.py freeze --apply MA... --reason "类目越界"
    python3 scripts/mch.py status --apply MA...
    python3 scripts/mch.py demo            # 一条完整的进件链路（含一次驳回重提）
"""
import argparse
import os
import random
import string
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import mall      # noqa: E402

# 状态机白名单：R23 用同一张表去判日志
TRANSITIONS = {
    ("NONE", "DRAFT"),          # 建单不是"迁移"，但也要留痕（谁建的、什么时候）
    ("DRAFT", "SUBMITTED"), ("SUBMITTED", "REVIEWING"), ("REVIEWING", "REJECTED"),
    ("REJECTED", "SUBMITTED"), ("REVIEWING", "SIGNED"), ("SIGNED", "OPENED"),
    ("OPENED", "FROZEN"), ("FROZEN", "OPENED"),
}

REQUIRED = ("BUSINESS_LICENSE", "LEGAL_ID_FRONT", "LEGAL_ID_BACK", "SETTLE_ACCOUNT")
OPTIONAL = ("CATEGORY_QUAL", "BRAND_AUTH", "STORE_PHOTO")


def conn():
    return mall.conn()


def _no(prefix):
    return prefix + datetime.now().strftime("%y%m%d%H%M%S") + "".join(random.choices(string.digits, k=3))


def _get(cur, apply_no):
    cur.execute("""SELECT id, apply_no, merchant_id, subject_type, status,
                          reject_code, reject_reason
                   FROM mch_apply WHERE apply_no=%s""", (apply_no,))
    return cur.fetchone()


def _log(cur, apply_no, f, t, operator, reason=None):
    if (f, t) not in TRANSITIONS:
        raise SystemExit(f"非法迁移 {f} → {t}（不在状态机白名单里）")
    cur.execute("""INSERT INTO mch_apply_log (apply_no, from_status, to_status, operator, reason)
                   VALUES (%s,%s,%s,%s,%s)""", (apply_no, f, t, operator, reason))


def init_apply(merchant_id, subject_type="ENTERPRISE"):
    """建申请 + 生成材料清单（required 的材料全部先标 MISSING，这是"缺什么"的唯一事实源）。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT name FROM merchant WHERE id=%s", (merchant_id,))
        m = cur.fetchone()
        if not m:
            raise SystemExit(f"商家 {merchant_id} 不存在")
        cur.execute("""SELECT apply_no FROM mch_apply
                       WHERE merchant_id=%s AND status NOT IN ('OPENED','FROZEN')
                       ORDER BY id DESC LIMIT 1""", (merchant_id,))
        row = cur.fetchone()
        if row:
            c.rollback()
            print(f"· 商家 {merchant_id} 已有进行中的申请 {row[0]}，复用")
            return row[0]

        apply_no = _no("MA")
        cur.execute("""INSERT INTO mch_apply (apply_no, merchant_id, subject_type, status)
                       VALUES (%s,%s,%s,'DRAFT')""", (apply_no, merchant_id, subject_type))
        for doc in REQUIRED:
            cur.execute("""INSERT INTO mch_material (apply_no, doc_type, required, status)
                           VALUES (%s,%s,1,'MISSING')""", (apply_no, doc))
        for doc in OPTIONAL:
            cur.execute("""INSERT INTO mch_material (apply_no, doc_type, required, status)
                           VALUES (%s,%s,0,'MISSING')""", (apply_no, doc))
        _log(cur, apply_no, "NONE", "DRAFT", f"merchant:{merchant_id}", "创建进件申请")
        c.commit()
    finally:
        c.close()
    print(f"✔ 申请 {apply_no}：商家 {m[0]}，主体 {subject_type}，"
          f"必需材料 {len(REQUIRED)} 项待上传")
    return apply_no


def upload(apply_no, doc_type, expire_at=None):
    c = conn()
    try:
        cur = c.cursor()
        if not _get(cur, apply_no):
            raise SystemExit(f"申请 {apply_no} 不存在")
        # 注意：这里不能用 rowcount 判"材料类型是否存在"。
        # pymysql 默认没有开 CLIENT.FOUND_ROWS，rowcount 返回的是 **affected rows（真正变了的行）**：
        # 重复上传同一份材料时值没变，rowcount 就是 0 —— 会被误判成"清单里没有这个材料"。
        # （CI 第一轮就是这么红的：驳回后重传营业执照，报"材料类型不在清单里"。）
        cur.execute("SELECT id FROM mch_material WHERE apply_no=%s AND doc_type=%s",
                    (apply_no, doc_type))
        if not cur.fetchone():
            raise SystemExit(f"材料类型 {doc_type} 不在清单里")
        cur.execute("""UPDATE mch_material SET status='UPLOADED', expire_at=%s
                       WHERE apply_no=%s AND doc_type=%s""", (expire_at, apply_no, doc_type))
        c.commit()
    finally:
        c.close()
    return {"apply_no": apply_no, "doc_type": doc_type, "status": "UPLOADED"}


def missing(apply_no):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT doc_type FROM mch_material
                       WHERE apply_no=%s AND required=1
                         AND (status NOT IN ('UPLOADED','PASS')
                              OR (expire_at IS NOT NULL AND expire_at < CURDATE()))""",
                    (apply_no,))
        return [r[0] for r in cur.fetchall()]
    finally:
        c.close()


def submit(apply_no):
    """提交：必需材料齐（且没过期）才允许 DRAFT/REJECTED → SUBMITTED。"""
    c = conn()
    try:
        cur = c.cursor()
        row = _get(cur, apply_no)
        if not row:
            raise SystemExit(f"申请 {apply_no} 不存在")
        st = row[4]
        if st not in ("DRAFT", "REJECTED"):
            raise SystemExit(f"状态 {st} 不能提交")
        cur.execute("""SELECT doc_type FROM mch_material
                       WHERE apply_no=%s AND required=1
                         AND (status NOT IN ('UPLOADED','PASS')
                              OR (expire_at IS NOT NULL AND expire_at < CURDATE()))""",
                    (apply_no,))
        lack = [r[0] for r in cur.fetchall()]
        if lack:
            raise SystemExit("材料不齐，不能提交：" + "、".join(lack))
        cur.execute("""UPDATE mch_apply SET status='SUBMITTED', submitted_at=NOW(),
                              reject_code=NULL, reject_reason=NULL
                       WHERE apply_no=%s""", (apply_no,))
        _log(cur, apply_no, st, "SUBMITTED", "merchant", "材料齐全，提交审核")
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
    print(f"✔ {apply_no} 已提交（{st} → SUBMITTED）")
    return "SUBMITTED"


def review(apply_no, reject_code=None, reason=None):
    c = conn()
    try:
        cur = c.cursor()
        row = _get(cur, apply_no)
        if not row:
            raise SystemExit(f"申请 {apply_no} 不存在")
        st = row[4]
        if st == "SUBMITTED":
            cur.execute("UPDATE mch_apply SET status='REVIEWING' WHERE apply_no=%s", (apply_no,))
            _log(cur, apply_no, "SUBMITTED", "REVIEWING", "channel", "渠道受理")
            st = "REVIEWING"
        if st != "REVIEWING":
            raise SystemExit(f"状态 {st} 不在审核中")
        if reject_code:
            cur.execute("""UPDATE mch_apply SET status='REJECTED', reject_code=%s, reject_reason=%s
                           WHERE apply_no=%s""", (reject_code, reason, apply_no))
            _log(cur, apply_no, "REVIEWING", "REJECTED", "channel", f"{reject_code}: {reason}")
            out = "REJECTED"
        else:
            cur.execute("UPDATE mch_apply SET status='SIGNED' WHERE apply_no=%s", (apply_no,))
            _log(cur, apply_no, "REVIEWING", "SIGNED", "channel", "审核通过，电子签约完成")
            out = "SIGNED"
        c.commit()
    finally:
        c.close()
    print(f"✔ {apply_no} 审核结果：{out}")
    return out


def sign(apply_no):
    """兼容旧调用：review 不带驳回参数即视为通过并签约。"""
    return review(apply_no)


def open_channel(apply_no, channel_mch_id, channel_no="WXPAY"):
    """开通：写二级商户号 + 把商家的 audit_status 置 PASS（"能收款了"不只是个状态字段）。"""
    c = conn()
    try:
        cur = c.cursor()
        row = _get(cur, apply_no)
        if not row:
            raise SystemExit(f"申请 {apply_no} 不存在")
        if row[4] != "SIGNED":
            raise SystemExit(f"状态 {row[4]} 不能开通（必须先 SIGNED）")
        merchant_id = row[2]
        cur.execute("""INSERT INTO channel_mch (merchant_id, channel_no, channel_mch_id,
                                               sign_status, status)
                       VALUES (%s,%s,%s,'SIGNED','ENABLE')
                       ON DUPLICATE KEY UPDATE channel_mch_id=VALUES(channel_mch_id),
                                               status='ENABLE'""",
                    (merchant_id, channel_no, channel_mch_id))
        cur.execute("""UPDATE merchant SET wx_sub_mchid=%s, audit_status='PASS' WHERE id=%s""",
                    (channel_mch_id, merchant_id))
        cur.execute("""UPDATE mch_apply SET status='OPENED', opened_at=NOW() WHERE apply_no=%s""",
                    (apply_no,))
        _log(cur, apply_no, "SIGNED", "OPENED", "channel", f"开通二级商户号 {channel_mch_id}")
        c.commit()
    finally:
        c.close()
    print(f"✔ {apply_no} 已开通：二级商户号 {channel_mch_id}（商家 {merchant_id} 现在能收款了）")
    return "OPENED"


def freeze(apply_no, reason):
    c = conn()
    try:
        cur = c.cursor()
        row = _get(cur, apply_no)
        if not row:
            raise SystemExit(f"申请 {apply_no} 不存在")
        f = row[4]
        if f not in ("OPENED", "FROZEN"):
            raise SystemExit(f"状态 {f} 不能冻结")
        t = "FROZEN" if f == "OPENED" else "OPENED"
        cur.execute("UPDATE mch_apply SET status=%s WHERE apply_no=%s", (t, apply_no))
        _log(cur, apply_no, f, t, "risk", reason)
        if t == "FROZEN":
            cur.execute("UPDATE channel_mch SET status='DISABLE' WHERE merchant_id=%s", (row[2],))
        else:
            cur.execute("UPDATE channel_mch SET status='ENABLE' WHERE merchant_id=%s", (row[2],))
        c.commit()
    finally:
        c.close()
    print(f"✔ {apply_no} → {t}（{reason}）")
    return t


def status(apply_no):
    c = conn()
    try:
        cur = c.cursor()
        row = _get(cur, apply_no)
        if not row:
            raise SystemExit(f"申请 {apply_no} 不存在")
        cur.execute("""SELECT doc_type, required, status, expire_at FROM mch_material
                       WHERE apply_no=%s ORDER BY required DESC, doc_type""", (apply_no,))
        mats = cur.fetchall()
        cur.execute("""SELECT from_status, to_status, operator, reason, created_at
                       FROM mch_apply_log WHERE apply_no=%s ORDER BY id""", (apply_no,))
        logs = cur.fetchall()
    finally:
        c.close()
    print(f"\n申请 {row[1]}  商家 {row[2]}  {row[3]}  状态 {row[4]}"
          + (f"（{row[5]}: {row[6]}）" if row[5] else ""))
    print("-" * 62)
    for d, req, st, exp in mats:
        flag = "必需" if req else "选填"
        print(f"  [{flag}] {d:18s} {st:8s} {exp or ''}")
    print("-" * 62)
    for f, t, op, rs, ts in logs:
        print(f"  {ts:%m-%d %H:%M}  {f:9s} → {t:10s} {op:10s} {rs or ''}")
    return row[4]


def demo():
    """一条完整链路：建单 → 少材料提交被拦 → 补齐 → 提交 → 驳回 → 改完重提 → 签约 → 开通。"""
    apply_no = init_apply(4)
    print("\n· 场景 1：材料没齐就想提交（必须被拦）")
    try:
        submit(apply_no)
        raise SystemExit("不该通过：材料不齐居然提交成功了")
    except SystemExit as e:
        print(f"  ✔ 被拦下：{e}")

    print("\n· 场景 2：补齐必需材料（结算账户 + 营业执照 + 法人身份证正反）再提交")
    for doc in REQUIRED:
        upload(apply_no, doc)
    print(f"  仍缺：{missing(apply_no) or '无'}")
    submit(apply_no)

    print("\n· 场景 3：渠道驳回（营业执照模糊），改完再提交")
    review(apply_no, "MATERIAL", "营业执照照片模糊，无法识别统一社会信用代码")
    upload(apply_no, "BUSINESS_LICENSE")
    submit(apply_no)

    print("\n· 场景 4：复审通过 → 签约 → 开通（拿到二级商户号）")
    review(apply_no)
    open_channel(apply_no, "1900000004")
    st = status(apply_no)
    print(f"\n✔ 进件链路跑通：{apply_no} 终态 {st}")
    return {"apply_no": apply_no, "status": st}


def main():
    p = argparse.ArgumentParser(description="商户进件状态机")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("init")
    a.add_argument("--merchant", type=int, required=True)
    a.add_argument("--subject", default="ENTERPRISE")

    b = sub.add_parser("upload")
    b.add_argument("--apply", required=True)
    b.add_argument("--doc", required=True)
    b.add_argument("--expire")

    c1 = sub.add_parser("submit")
    c1.add_argument("--apply", required=True)

    d = sub.add_parser("review")
    d.add_argument("--apply", required=True)
    d.add_argument("--reject")
    d.add_argument("--reason")

    e = sub.add_parser("sign")
    e.add_argument("--apply", required=True)

    f = sub.add_parser("open")
    f.add_argument("--apply", required=True)
    f.add_argument("--channel-mch", required=True)

    g = sub.add_parser("freeze")
    g.add_argument("--apply", required=True)
    g.add_argument("--reason", required=True)

    h = sub.add_parser("status")
    h.add_argument("--apply", required=True)

    sub.add_parser("demo")

    args = p.parse_args()
    if args.cmd == "init":
        init_apply(args.merchant, args.subject)
    elif args.cmd == "upload":
        print(upload(args.apply, args.doc, args.expire))
    elif args.cmd == "submit":
        submit(args.apply)
    elif args.cmd == "review":
        review(args.apply, args.reject, args.reason)
    elif args.cmd == "sign":
        sign(args.apply)
    elif args.cmd == "open":
        open_channel(args.apply, args.channel_mch)
    elif args.cmd == "freeze":
        freeze(args.apply, args.reason)
    elif args.cmd == "status":
        status(args.apply)
    elif args.cmd == "demo":
        demo()


if __name__ == "__main__":
    main()