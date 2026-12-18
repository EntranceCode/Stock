# -*- coding: utf-8 -*-
r"""生成扩样本 universe：已完成票全保留 + 从同一池子补抽到 N 只。

为什么要单独写：collect.py 的 universe 按 (sample, seed) 命名固定，
换 sample 会重新 random.sample，已采的 236 只里只有约 24% 会撞上，
等于白扔 3 小时采集量。这里显式拼一份"旧票优先"的名单，
collect.py 见到同名 universe 文件就直接用，断点续跑自然生效。

用法：
  & $py "$root\collect\build_universe.py" --target 1000 --seed 437
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re

import pandas as pd
import baostock as bs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STOCK = re.compile(r"^(sh\.(60|68)|sz\.(00|30))\d{4}$")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--target", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=437)
    ap.add_argument("--universe-day", default="2016-01-04")
    a = ap.parse_args()

    state = os.path.join(a.root, "data", "state")
    done_path = os.path.join(state, "done_codes.jsonl")
    out_path = os.path.join(state, f"universe_{a.target}_{a.seed}.json")

    done = []
    if os.path.exists(done_path):
        for line in open(done_path, encoding="utf-8"):
            line = line.strip()
            if line:
                done.append(json.loads(line)["code"])
    done = [c for c in dict.fromkeys(done) if STOCK.match(c)]
    print(f"已完成个股 {len(done)} 只，目标 {a.target} 只")

    need = a.target - len(done)
    if need <= 0:
        json.dump(sorted(done)[: a.target], open(out_path, "w", encoding="utf-8"),
                  ensure_ascii=False)
        print(f"已完成数已达目标，直接写 {out_path}")
        return 0

    bs.login()
    rs = bs.query_all_stock(day=a.universe_day)
    rows = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    pool = [c for c in pd.DataFrame(rows, columns=rs.fields)["code"] if STOCK.match(c)]
    bs.logout()
    print(f"池子 {len(pool)} 只（同日清单，已剔除板块指数）")

    rest = [c for c in pool if c not in set(done)]
    random.seed(a.seed)
    picked = random.sample(rest, min(need, len(rest)))
    codes = sorted(set(done) | set(picked))
    json.dump(codes, open(out_path, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"补抽 {len(picked)} 只 → universe 共 {len(codes)} 只 → {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
