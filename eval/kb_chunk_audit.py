#!/usr/bin/env python3
"""知识库切分体检：在导入前预判召回稀释，不消耗额度。

用法：
    python3 eval/kb_chunk_audit.py              # 体检 kb/ 与 kb_real/
    python3 eval/kb_chunk_audit.py --dir kb     # 只体检一个目录
    python3 eval/kb_chunk_audit.py --write      # 同时把结果写入 eval/kb_audit_report.md

体检依据的是真实调优参数：`##` 分节、切片 400、重叠 0、文档召回 12 条。
只看标准库，不需要 pandas。
"""

import argparse
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHUNK = 400          # 切片长度
TOP_K = 12           # 文档召回条数
SHORT = 60           # 低于此长度视为碎片切片
BIG_DOC = 1000       # 单篇超过此字数就会被切成多片

CATEGORIES = {
    '发货与物流': ['发货', '物流', '揽收', '快递', '地址', '备货'],
    '售后与退款': ['售后', '退', '拒收', '运费', '举证'],
    '商品与详情页': ['商品', '详情', '标题', '主图', '图片', 'SKU', '规格', '类目资质'],
    '价格与促销': ['价格', '定价', '促销', '优惠', '活动价', '券'],
    '流量与推广': ['流量', '推广', '广告', '直播', '种草', '报名'],
    '违规与处罚': ['违规', '处罚', '虚假', '申诉', '侵权', '用语'],
    '店铺与资质': ['店铺', '入驻', '保证金', '资质', '营业执照', '开票', '费率', '招商'],
    '数据与指标': ['指标', '数据', 'GMV', '转化', '考核', '评价'],
}


def clean_body(text):
    """去掉首行 demo 标记与一级标题，只留正文。"""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines and lines[0].startswith('【demo 语料'):
        lines = lines[1:]
    if lines and lines[0].startswith('# '):
        lines = lines[1:]
    return '\n'.join(lines).strip()


def split_sections(body):
    """按 `##` 分节；没有 `##` 的整篇算一节。"""
    parts = re.split(r'(?m)^##\s+', body)
    head, sections = parts[0].strip(), [p.strip() for p in parts[1:]]
    if head:
        sections.insert(0, head)
    return [s for s in sections if s]


def chunk_count(section, size=CHUNK):
    """片段按固定长度切片，无重叠。"""
    n = len(section)
    return max(1, -(-n // size))


def audit_file(path):
    raw = path.read_text(encoding='utf-8')
    body = clean_body(raw)
    sections = split_sections(body)
    chunks = []
    for sec in sections:
        n = chunk_count(sec)
        if n == 1:
            chunks.append(len(sec))
        else:
            for i in range(n):
                chunks.append(len(sec[i * CHUNK:(i + 1) * CHUNK]))
    return {
        'name': path.stem,
        'path': str(path.relative_to(ROOT)),
        'chars': len(body),
        'sections': len(sections),
        'chunks': len(chunks),
        'chunk_lens': chunks,
        'has_marker': raw.lstrip().startswith('【demo 语料'),
    }


def guess_category(text):
    scores = {c: sum(text.count(k) for k in kws) for c, kws in CATEGORIES.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] else '未分类'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', nargs='*', default=['kb', 'kb_real'],
                    help='要体检的目录，默认 kb 与 kb_real')
    ap.add_argument('--write', action='store_true', help='写入 eval/kb_audit_report.md')
    args = ap.parse_args()

    files = []
    for d in args.dir:
        files += sorted((ROOT / d).glob('*.md'))
    files = [f for f in files if f.name != 'README.md']
    if not files:
        sys.exit('没找到语料文件')

    rows = [audit_file(f) for f in files]
    all_chunks = [c for r in rows for c in r['chunk_lens']]
    total_chars = sum(r['chars'] for r in rows)

    out = []
    out.append('# 知识库切分体检报告\n')
    out.append(f'语料目录：{", ".join(args.dir)}　文件数：{len(rows)}　正文总字数：{total_chars:,}\n')
    out.append(f'体检参数：`##` 分节 / 切片 {CHUNK} 字 / 重叠 0 / 文档召回 {TOP_K} 条\n')

    out.append('## 一、切片总量\n')
    out.append('| 指标 | 数值 |')
    out.append('| --- | --- |')
    out.append(f'| 切片总数 | {len(all_chunks)} |')
    out.append(f'| 单篇平均切片 | {len(all_chunks) / len(rows):.1f} |')
    out.append(f'| 最长切片 | {max(all_chunks)} 字 |')
    out.append(f'| 最短切片 | {min(all_chunks)} 字 |')
    out.append(f'| 中位切片 | {statistics.median(all_chunks):.0f} 字 |')
    out.append('')

    worst = max(rows, key=lambda r: r['chunks'])
    out.append(f'单篇切出最多的是 `{worst["name"]}`：{worst["chars"]} 字 → {worst["chunks"]} 片，'
               f'占召回位 {worst["chunks"]}/{TOP_K}。\n')

    out.append('## 二、稀释风险\n')
    if worst['chunks'] >= TOP_K:
        out.append(f'**高风险**：`{worst["name"]}` 单篇就占满全部 {TOP_K} 个召回位，'
                   '任何包含该文档的问题都会把其他来源挤出去。这正是 18→20 篇时分数掉到 0.68 的机制。\n')
    elif worst['chunks'] >= TOP_K // 2:
        out.append(f'**中风险**：`{worst["name"]}` 占 {worst["chunks"]}/{TOP_K} 个召回位，'
                   '与另一个长文档同时命中就会挤掉答案。\n')
    else:
        out.append(f'**低风险**：单篇最多占 {worst["chunks"]}/{TOP_K} 个召回位，稀释空间充足。\n')

    top2 = sorted(rows, key=lambda r: -r['chunks'])[:2]
    top2_sum = sum(r['chunks'] for r in top2)
    if top2_sum >= TOP_K:
        out.append(f'**最危险的一对**：`{top2[0]["name"]}` + `{top2[1]["name"]}` 合计 '
                   f'{top2_sum} 片 ≥ 召回位 {TOP_K}，这两篇同时命中时其他来源全部出局——'
                   '这正是 18→20 篇加入两篇平台原文后得分掉到 0.68 的机制。\n')

    long_docs = [r for r in rows if r['chars'] > BIG_DOC]
    out.append(f'超 {BIG_DOC} 字的长篇：{len(long_docs)} 篇'
               + ('（' + '、'.join(f'`{r["name"]}` {r["chars"]} 字' for r in long_docs) + '）' if long_docs else '')
               + '\n')

    frags = [c for c in all_chunks if c < SHORT]
    out.append(f'低于 {SHORT} 字的碎片切片：{len(frags)} 个'
               + ('，容易在召回里占据名额但不承载答案' if frags else '') + '\n')

    missing_marker = [r['name'] for r in rows
                      if r['path'].startswith('kb/') and not r['has_marker']]
    out.append(f'缺 `【demo 语料】` 首行标记：{len(missing_marker)} 篇'
               + ('（' + '、'.join(f'`{m}`' for m in missing_marker) + '）' if missing_marker else '')
               + '\n')

    out.append('## 三、分类覆盖\n')
    cats = {}
    for r in rows:
        cats.setdefault(guess_category(r['name']), []).append(r)
    out.append('| 类别 | 篇数 | 切片数 | 文档 |')
    out.append('| --- | --- | --- | --- |')
    for c in CATEGORIES:
        got = cats.get(c, [])
        out.append(f'| {c} | {len(got)} | {sum(r["chunks"] for r in got)} | '
                   + ('、'.join(r['name'] for r in got) if got else '**空**') + ' |')
    if '未分类' in cats:
        out.append(f'| 未分类 | {len(cats["未分类"])} | '
                   f'{sum(r["chunks"] for r in cats["未分类"])} | '
                   + '、'.join(r['name'] for r in cats['未分类']) + ' |')
    out.append('')

    out.append('## 四、明细\n')
    out.append('| 文档 | 字数 | 节数 | 切片 | 最长切片 |')
    out.append('| --- | --- | --- | --- | --- |')
    for r in sorted(rows, key=lambda x: -x['chunks']):
        out.append(f'| {r["name"]} | {r["chars"]} | {r["sections"]} | '
                   f'{r["chunks"]} | {max(r["chunk_lens"])} |')
    out.append('')

    out.append('## 五、结论\n')
    verdict = []
    if worst['chunks'] >= TOP_K // 2:
        avg = worst['chars'] // max(1, worst['sections'])
        if avg < 150:
            verdict.append(f'`{worst["name"]}` 只有 {worst["chars"]} 字却切出 {worst["chunks"]} 片，'
                           f'原因是 `##` 小节太碎（{worst["sections"]} 节、平均 {avg} 字/节）。'
                           '合并小节到每节 150 字以上，能把切片数降到 3 以内，'
                           '不增加阅读负担却直接腾出召回位')
        else:
            verdict.append(f'`{worst["name"]}` 是 {worst["chars"]} 字的真实长文'
                           f'（{worst["sections"]} 节、平均 {avg} 字/节），切片数降不下来——'
                           '它不是排版问题，是绝对长度问题。原始规则文本不该改写，'
                           '对策只有两个：提高文档召回数，或按场景把它拆成多篇')
    if frags:
        verdict.append(f'合并或删除 {len(frags)} 个碎片切片，避免占位不承载答案')
    if missing_marker:
        verdict.append('补 `【demo 语料】` 首行标记，这是合规底线')
    empty = [c for c in CATEGORIES if c not in cats]
    thin = [c for c in CATEGORIES if 0 < len(cats.get(c, [])) < 3]
    if empty:
        verdict.append('空缺类别：' + '、'.join(empty) + '，扩容时优先补')
    if thin:
        verdict.append('薄弱类别（不足 3 篇）：' + '、'.join(thin) + '，是 200 篇扩容的第一优先级')
    if not verdict:
        verdict.append('当前切片结构与分类覆盖无阻断项，可以按 20 篇一批继续扩容')
    for i, v in enumerate(verdict, 1):
        out.append(f'{i}. {v}')
    out.append('')

    text = '\n'.join(out)
    print(text)
    if args.write:
        target = ROOT / 'eval' / 'kb_audit_report.md'
        target.write_text(text, encoding='utf-8')
        print(f'已写入 {target.relative_to(ROOT)}')


if __name__ == '__main__':
    main()