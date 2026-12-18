# -*- coding: utf-8 -*-
"""从 messages.db 生成每个人的说话风格素材（样本 + 统计）。

用法：
    python stylecard.py                 # 全部历史，最少 30 条的人，每人 60 条样本
    python stylecard.py --days 14       # 只要最近 14 天
    python stylecard.py --samples 120 --min 50
输出：workspace/style/<昵称>.md 以及 index.md
"""
import argparse
import json
import os
import random
import re
import sqlite3
import sys
import time
from collections import Counter

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "messages.db")
OUT_DIR = os.path.join(BASE, "workspace", "style")

WS_RE = re.compile(r"\s+")


def norm(t):
    return WS_RE.sub("", t).lower()


def top_phrases(texts, n=12):
    cnt = Counter()
    for t in texts:
        clean = re.sub(r"（引用[^）]*）", "", t)
        clean = re.sub(r"\[[^\]]*\]", "", clean)
        for i in range(len(clean) - 1):
            for L in (2, 3, 4):
                if i + L <= len(clean):
                    frag = clean[i:i + L]
                    if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", frag):
                        cnt[frag] += 1
    return [w for w, c in cnt.most_common(n * 3) if c >= 3][:n]


def punct_stats(texts):
    s = "".join(texts)
    total = max(1, len(s))
    stats = {}
    for ch, name in (("，", "逗号"), ("。", "句号"), ("？", "问号"), ("！", "叹号"),
                     ("…", "省略号"), ("~", "波浪号"), ("~", "波浪号")):
        stats[name] = round(s.count(ch) * 1000.0 / total, 1)
    return stats


def pick_samples(rows, k, rng):
    """按长度分档随机抽样：每次重新洗牌，不会老是那几条。"""
    seen = set()
    buckets = [[], [], []]
    for _, text, ts, _fwd in rows:
        n = norm(text)
        if len(n) < 2 or n in seen:
            continue
        if n.startswith("（引用") and len(n) < 12:
            continue
        if n.startswith("[图片]"):
            continue
        seen.add(n)
        L = len(n)
        b = 0 if L <= 8 else (1 if L <= 28 else 2)
        buckets[b].append(text.replace("\n", " ")[:300])
    for b in buckets:
        rng.shuffle(b)
    quotas = [int(k * 0.5), int(k * 0.35), k]
    out, pos = [], [0, 0, 0]
    for b, q in enumerate(quotas):
        take = min(q, len(buckets[b]))
        out.extend(buckets[b][:take])
        pos[b] = take
    rest = []
    for b in range(3):
        rest.extend(buckets[b][pos[b]:])
    rng.shuffle(rest)
    out.extend(rest[:max(0, k - len(out))])
    rng.shuffle(out)
    return out[:k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=0)
    ap.add_argument("--min", type=int, default=30)
    ap.add_argument("--samples", type=int, default=60)
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    rng = random.Random(args.seed if args.seed is not None else time.time())

    if not os.path.exists(DB_PATH):
        print("没有 messages.db，先让 bot 跑一阵")
        return 1
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    since = time.time() - args.days * 86400 if args.days else 0
    rows = conn.execute(
        "SELECT sender_id, sender_name, chat_id, text, ts, forward FROM msgs WHERE ts >= ? ORDER BY ts",
        (since,)).fetchall()

    people = {}
    for r in rows:
        if not r["sender_name"]:
            continue
        p = people.setdefault(r["sender_name"], {"id": r["sender_id"], "rows": [], "chats": Counter()})
        p["rows"].append((r["ts"], r["text"], len(r["text"] or ""), r["forward"]))
        p["chats"][str(r["chat_id"])] += 1

    os.makedirs(args.out, exist_ok=True)
    made = []
    for name, p in sorted(people.items(), key=lambda kv: -len(kv[1]["rows"])):
        rs = p["rows"]
        if len(rs) < args.min:
            continue
        texts = [t for _, t, _, _ in rs]
        lens = sorted(len(t) for t in texts)
        med = lens[len(lens) // 2]
        samples = pick_samples(rs, args.samples, rng)
        stats = punct_stats(texts)
        phrases = top_phrases(texts)
        safe = re.sub(r'[\\/:*?"<>|]', "_", name)[:40]
        path = os.path.join(args.out, safe + ".md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# %s 的说话素材\n\n" % name)
            f.write("- QQ: %s\n" % p["id"])
            f.write("- 消息数：%d，涉及 %d 个会话\n" % (len(rs), len(p["chats"])))
            f.write("- 长度中位数：%d 字\r\n" % med)
            f.write("- 每千字标点：" + "，".join("%s %.1f" % (k, v) for k, v in stats.items()) + "\n")
            f.write("- 高频片段：" + ("、".join(phrases) if phrases else "（无）") + "\n\n")
            f.write("## 原始发言样本\n\n")
            for t in samples:
                f.write("- " + t + "\n")
            f.write("\n## 让模型总结的提示\n\n")
            f.write("上面这些是同一个人在 QQ 群里的真实发言。请归纳他的说话风格："
                    "句子长短、标点习惯、口头禅、常用的词和骂法、开玩笑的方式、情绪表达。"
                    "写 200 字以内，供模仿使用。\n")
        made.append((name, len(rs), os.path.basename(path)))

    with open(os.path.join(args.out, "index.md"), "w", encoding="utf-8") as f:
        f.write("# 风格素材索引\n\n生成时间：%s\n\n" % time.strftime("%Y-%m-%d %H:%M"))
        f.write("| 昵称 | 消息数 | 文件 |\n|---|---|---|\n")
        for name, n, fn in made:
            f.write("| %s | %d | %s |\n" % (name, n, fn))
        f.write("\n共 %d 人，总消息 %d 条。\n" % (len(made), len(rows)))

    print("写出 %d 人，样本目录：%s" % (len(made), args.out))
    for name, n, fn in made[:20]:
        print("  %-16s %5d  %s" % (name, n, fn))
    return 0


if __name__ == "__main__":
    sys.exit(main())
