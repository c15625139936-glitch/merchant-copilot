#!/usr/bin/env python3
"""playboard：读 plays.csv，算分，输出本周该跑哪个 play。

用法：
    python3 playbook/playboard.py            # 本周可跑 top 3 + 待触发 + 卡住
    python3 playbook/playboard.py --top 5
    python3 playbook/playboard.py --all      # 连待触发也排名

设计约束：只用标准库。这个脚本要在任何一台没装包的机器上能跑。
"""

import csv
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSV_PATH = HERE / 'plays.csv'

WEIGHTS = {
    'evidence': 0.30,   # 有多少真实证据
    'speed': 0.25,      # 验证越快越优先
    'reuse': 0.20,      # 能复用多少已有资产
    'story': 0.15,      # 能不能变成简历条目或面试故事
    'ready': 0.10,      # 能力是否就绪
}


def hours_score(h):
    if h <= 1:
        return 5
    if h <= 3:
        return 4
    if h <= 8:
        return 3
    if h <= 20:
        return 2
    if h <= 40:
        return 1
    return 0


def score(row):
    return (
        WEIGHTS['evidence'] * row['evidence']
        + WEIGHTS['speed'] * hours_score(row['hours'])
        + WEIGHTS['reuse'] * row['reuse']
        + WEIGHTS['story'] * row['story']
        + WEIGHTS['ready'] * row['ready']
    )


def load():
    with CSV_PATH.open(encoding='utf-8') as f:
        rows = []
        for r in csv.DictReader(f):
            for k in ('evidence', 'hours', 'reuse', 'story'):
                r[k] = float(r[k])
            r['ready'] = 5.0 if r['state'] == 'active' else 0.0
            r['score'] = score(r)
            rows.append(r)
    return rows


def table(rows, title):
    if not rows:
        print(f'{title}：（空）\n')
        return
    print(f'## {title}\n')
    print('| 排名 | play | 分 | 证据 | 成本(小时) | 复用 | 讲述 | 触发条件 |')
    print('|---|---|---|---|---|---|---|---|')
    for i, r in enumerate(rows, 1):
        trig = r['trigger'] if r['trigger'] != '无' else '—'
        print(
            f"| {i} | {r['id']} {r['play']} | {r['score']:.2f} | {int(r['evidence'])} | "
            f"{r['hours']:g} | {int(r['reuse'])} | {int(r['story'])} | {trig} |"
        )
    print()


def main():
    argv = sys.argv[1:]
    top = 3
    show_all = '--all' in argv
    if '--top' in argv:
        top = int(argv[argv.index('--top') + 1])

    rows = load()
    active = sorted([r for r in rows if r['state'] == 'active'], key=lambda r: -r['score'])
    standby = sorted([r for r in rows if r['state'] == 'standby'], key=lambda r: -r['score'])
    blocked = sorted([r for r in rows if r['state'] == 'blocked'], key=lambda r: -r['score'])
    done = [r for r in rows if r['state'] == 'done']

    print(f'台账共 {len(rows)} 条：可跑 {len(active)} / 待触发 {len(standby)} / 卡住 {len(blocked)} / 完成 {len(done)}\n')
    table(active[:top] if not show_all else active, f'本周可跑（前 {top if not show_all else len(active)} 个）')

    if standby:
        print('## 待触发（能力或条件出现就能上）\n')
        print('| play | 分 | 等什么 |')
        print('|---|---|---|')
        for r in standby:
            print(f"| {r['id']} {r['play']} | {r['score']:.2f} | {r['trigger']} |")
        print()

    if blocked:
        print('## 卡住（不是不想做，是做不了）\n')
        print('| play | 被什么卡住 |')
        print('|---|---|')
        for r in blocked:
            print(f"| {r['id']} {r['play']} | {r['trigger']} |")
        print()

    if active:
        best = active[0]
        print(f"**本周就跑** {best['id']}「{best['play']}」：{best['note']}")


if __name__ == '__main__':
    main()