#!/usr/bin/env python3
"""差评周报生成器：把应用 2 的产出打包成商家能直接收的周报。

设计原则（与应用 2 一致）：**数字一律代码算，模型只负责分类和写动作。**
模型在 response 里写的条数一律不采信，全部重算，对不上就进「对账差异」区。

用法：
    python3 scripts/weekly_digest.py                      # 读 eval/app2_api_raw.csv
    python3 scripts/weekly_digest.py --input xxx.csv      # 换输入
    python3 scripts/weekly_digest.py --date 2026-12-14    # 指定周报日期
输出：
    outbox/weekly-digest-YYYY-MM-DD.md
"""

import argparse
import csv
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAT_ORDER = ['quality', 'logistics', 'description', 'service', 'price']
CAT_CN = {'quality': '质量', 'logistics': '物流', 'description': '描述不符',
          'service': '服务', 'price': '价格'}
OWNER = {'quality': '仓储', 'logistics': '客服', 'description': '运营',
         'service': '客服', 'price': '运营'}
# 安全类关键词：命中即进「安全升级」，不等周报周期，24 小时内处理
SAFETY_WORDS = ['鼓包', '发烫', '起火', '冒烟', '漏电', '触电', '断裂', '开裂',
                '刹车', '失灵', '差点摔', '伤到', '划伤手', '有毒', '异味']


def parse_categories(response):
    """从模型输出里抽类别分布表，只当作待对账的数字。"""
    cats = {}
    m = re.search(r'##\s*二、类别分布(.*?)(?=\n##|\Z)', response, re.S)
    block = m.group(1) if m else response
    for line in block.splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) >= 2 and cells[0] in CAT_ORDER:
            try:
                cats[cells[0]] = int(float(cells[1]))
            except ValueError:
                pass
    return cats


def parse_actions(response):
    """抽「本周改进动作」段落里的类别 → 动作文本。"""
    actions = {}
    m = re.search(r'##\s*四、本周改进动作(.*?)(?=\n##|\Z)', response, re.S)
    if not m:
        return actions
    for line in m.group(1).splitlines():
        line = line.strip().lstrip('-').strip()
        for cat in CAT_ORDER:
            if line.startswith(cat + '：') or line.startswith(cat + ':'):
                actions[cat] = line.split('：', 1)[-1].split(':', 1)[-1].strip()
    return actions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', default='eval/app2_api_raw.csv')
    ap.add_argument('--date', default=date.today().isoformat())
    ap.add_argument('--outdir', default='outbox')
    ap.add_argument('--min-items', type=int, default=20,
                    help='低于此条数在周报顶部加样本不足提示')
    args = ap.parse_args()

    path = ROOT / args.input
    rows = list(csv.DictReader(path.open(encoding='utf-8-sig')))

    reviews, batches = [], []
    parsed = []          # 与 rows 对齐：每行的评论条数，解析失败记 0
    for row in rows:
        try:
            batch = json.loads(row['query'])
        except (KeyError, json.JSONDecodeError):
            parsed.append(0)
            continue
        parsed.append(len(batch))
        batches.append(batch)
        reviews += batch

    if not reviews:
        raise SystemExit('输入里没有可解析的评论')

    # ---- 全部由代码重算，不采信模型写的数字 ----
    total = len(reviews)
    sku_count = Counter(r.get('sku', '未知') for r in reviews)
    rating_count = Counter(int(r.get('rating', 0)) for r in reviews)
    severity = [r for r in reviews if int(r.get('rating', 5)) <= 1]

    model_cats, model_actions, reconcile = Counter(), {}, []
    for idx, row in enumerate(rows, 1):
        resp = row.get('response') or ''
        cats = parse_categories(resp)
        model_cats.update(cats)
        model_actions.update(parse_actions(resp))
        n_reviews = parsed[idx - 1]
        if cats and sum(cats.values()) != n_reviews:
            reconcile.append(f'第 {idx} 批：模型分类合计 {sum(cats.values())} 条，'
                             f'实际评论 {n_reviews} 条，差 {n_reviews - sum(cats.values())} 条')
        if not cats:
            reconcile.append(f'第 {idx} 批：没有解析到类别分布，模型输出格式变了或该批失败')

    cat_total = sum(model_cats.values())
    if cat_total != total:
        reconcile.append(f'全周：类别合计 {cat_total} 条，评论总数 {total} 条，'
                         f'差 {total - cat_total} 条（差额条目未分类）')

    lines = []
    lines.append(f'# 差评周报 · {args.date}\n')
    if total < args.min_items:
        lines.append(f'> 样本量不足 {args.min_items} 条（本周 {total} 条），结论仅供参考。\n')

    safety = [r for r in reviews
              if any(w in (r.get('content_masked') or '') for w in SAFETY_WORDS)]
    lines.append('## 零、安全升级（24 小时内处理，不等周报周期）\n')
    if safety:
        lines.append(f'命中安全关键词 {len(safety)} 条，按平台规则这类问题应优先下架核查或停发批次：\n')
        for r in safety:
            hits = '、'.join(w for w in SAFETY_WORDS if w in (r.get('content_masked') or ''))
            lines.append(f'- {r.get("review_id", "—")}｜{r.get("sku", "—")}｜'
                         f'{r.get("content_masked", "")}（命中：{hits}）')
    else:
        lines.append('本周未命中安全关键词。')
    lines.append('')

    lines.append('## 一、本周总览\n')
    lines.append('| 指标 | 数值 |')
    lines.append('| --- | --- |')
    lines.append(f'| 差评条数 | {total} |')
    lines.append(f'| 涉及批次数 | {len(batches)} |')
    lines.append(f'| 1 星条数 | {rating_count.get(1, 0)} |')
    lines.append(f'| 1–2 星条数 | {rating_count.get(1, 0) + rating_count.get(2, 0)} |')
    lines.append(f'| 涉及 SKU 数 | {len(sku_count)} |')
    lines.append('')

    lines.append('## 二、按 SKU\n')
    lines.append('| SKU | 条数 | 占本周 | 其中 1 星 |')
    lines.append('| --- | --- | --- | --- |')
    for sku, n in sku_count.most_common():
        ones = sum(1 for r in reviews if r.get('sku') == sku and int(r.get('rating', 5)) == 1)
        lines.append(f'| {sku} | {n} | {n / total * 100:.0f}% | {ones} |')
    lines.append('')

    lines.append('## 三、按问题类别\n')
    lines.append('| 类别 | 条数 | 占比 | 责任方 |')
    lines.append('| --- | --- | --- | --- |')
    for cat, n in model_cats.most_common():
        lines.append(f'| {CAT_CN.get(cat, cat)}（{cat}） | {n} | {n / cat_total * 100:.0f}% | '
                     f'{OWNER.get(cat, "—")} |')
    lines.append('')

    lines.append('## 四、本周动作建议\n')
    lines.append('以下由模型基于分类给出，**数字以第一节为准**，动作按责任方分派：\n')
    for cat in CAT_ORDER:
        if cat in model_actions:
            lines.append(f'- **{CAT_CN.get(cat, cat)}（{OWNER.get(cat, "—")}）**：{model_actions[cat]}')
    lines.append('')

    lines.append('## 五、需要人工看一眼\n')
    if severity:
        lines.append(f'1 星条目 {len(severity)} 条，建议逐条核对是否已有售后介入：')
        for r in severity[:5]:
            lines.append(f'   - {r.get("review_id", "—")}｜{r.get("sku", "—")}｜'
                         f'{r.get("content_masked", "")[:20]}')
    else:
        lines.append('本周没有 1 星条目。')
    lines.append('')

    lines.append('## 六、对账\n')
    if reconcile:
        lines.append('模型输出与代码重算不一致，以代码为准：\n')
        for item in reconcile:
            lines.append(f'- {item}')
    else:
        lines.append('模型分类合计与评论总数一致，无需人工修正。')
    lines.append('')

    outdir = ROOT / args.outdir
    outdir.mkdir(exist_ok=True)
    target = outdir / f'weekly-digest-{args.date}.md'
    target.write_text('\n'.join(lines), encoding='utf-8')

    print('\n'.join(lines[:14]))
    print(f'… 完整周报：{target.relative_to(ROOT)}（{total} 条，{len(sku_count)} 个 SKU，'
          f'{len(safety)} 条安全升级，{len(reconcile)} 项对账差异）')


if __name__ == '__main__':
    main()