# -*- coding: utf-8 -*-
r"""把 size 因子拆开看：逐年、去两年、口径、容量。

为什么要有这一层：全部结论压在一个因子上，必须证明它不是某两段行情的伪影，
也不是"某个板块"的别名。这里同时把"成交额口径"和"真流通市值口径"并排跑，
因为 FACTOR_RECIPE 里的 size 实际是 -ln(20日均成交额)，不是市值。

口径与 eval/bt.py 完全一致（T 收盘信号 / T+1 开盘买 / T+2 开盘卖 / 可成交过滤），
唯一差别是这里只跑多头 Q5，并按年、按板块、按剔除年份切。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bt as B  # noqa: E402
import ic as M  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANN = 242


def board_of(code: str) -> str:
    if code.startswith("sh.68"):
        return "科创板"
    if code.startswith("sz.30"):
        return "创业板"
    if code.startswith("sh.60"):
        return "沪主板"
    if code.startswith("sz.00"):
        return "深主板"
    return "其他"


def build(raw_dir: str) -> pd.DataFrame:
    """面板：在 bt 的口径上补 amount / turn / 流通市值 / 真市值因子。"""
    df = M.load(raw_dir, None)
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    parts = []
    for code, g in df.groupby("code", sort=False):
        g = g.reset_index(drop=True)
        adj = g["adj"]
        ret1 = adj.pct_change(fill_method=None)
        # 流通市值 = 成交额 / 换手率(小数)；turn 为 0 或缺失时不可算
        fmc = (g["amount"] / (g["turn"] / 100.0)).where(g["turn"] > 0)
        p = pd.DataFrame({
            "code": code, "date": g["date"], "board": board_of(code),
            "adj_open": g["open"] * g["adj_ratio"],
            "open": g["open"], "raw_amount": g["amount"], "turn": g["turn"],
            "tradestatus": g["tradestatus"], "is_st": g["is_st"],
            "n_obs": np.arange(1, len(g) + 1),
            "next_tradestatus": g["tradestatus"].shift(-1),
            "next_is_st": g["is_st"].shift(-1),
            "next_open": g["open"].shift(-1),
            "next_limit_up": g["limit_up"].shift(-1),
            "next2_tradestatus": g["tradestatus"].shift(-2),
            "float_mcap": fmc,
        })
        p["next_adj_open"] = p["adj_open"].shift(-1)
        p["next2_adj_open"] = p["adj_open"].shift(-2)
        p["f_size"] = M.FACTOR_RECIPE["size"](adj, ret1, g["turn"], g["amount"])
        p["f_vol20"] = M.FACTOR_RECIPE["vol20"](adj, ret1, g["turn"], g["amount"])
        p["f_rev5"] = M.FACTOR_RECIPE["rev5"](adj, ret1, g["turn"], g["amount"])
        # 真·市值口径：-ln(20日均流通市值)，量纲与 size 一致（都是 -ln(元)）
        p["f_mcap"] = -np.log(fmc.rolling(20).mean().clip(lower=1.0))
        parts.append(p)
    return pd.concat(parts, ignore_index=True)


def eligible(panel: pd.DataFrame) -> pd.DataFrame:
    return B.eligible(panel)


def q5_daily(elig: pd.DataFrame, col: str, cost_bp: float = 20.0) -> pd.DataFrame:
    """返回逐日：Q5 毛收益、净收益、换手、持仓（code 列表与权重）。"""
    rows, prev = [], {}
    for d, g in elig.groupby("date"):
        x = g[[col, "code", "r_hold", "board", "next_open", "raw_amount"]].dropna(subset=[col, "r_hold"])
        if len(x) < M.MIN_XS:
            continue
        try:
            lab = pd.qcut(x[col], 5, labels=False, duplicates="drop")
        except ValueError:
            continue
        if lab.nunique() < 5:
            continue
        sub = x.loc[lab == 4]
        cur = {c: 1.0 / len(sub) for c in sub["code"]}
        turn = B.turnover_series(prev, cur)
        prev = cur
        rows.append({
            "date": d, "gross": float(sub["r_hold"].mean()),
            "turn": turn, "cost": turn * cost_bp / 1e4,
            "n": len(sub),
            "med_amount": float(sub["raw_amount"].median()),
            "p10_amount": float(sub["raw_amount"].quantile(0.10)),
            "med_price": float(sub["next_open"].median()),
            "boards": sub["board"].value_counts().to_dict(),
            "codes": list(sub["code"]),
        })
    out = pd.DataFrame(rows).set_index("date")
    out["net"] = out["gross"] - out["cost"]
    return out


def sharpe(s: pd.Series) -> float | None:
    s = s.dropna()
    if len(s) < 20 or s.std(ddof=1) == 0:
        return None
    return round(float(s.mean() / s.std(ddof=1) * np.sqrt(ANN)), 3)


def ann(s: pd.Series) -> float | None:
    s = s.dropna()
    if len(s) == 0:
        return None
    return round(float(np.prod(1 + s.to_numpy()) ** (ANN / len(s)) - 1), 6)


def stats(s: pd.Series) -> dict:
    return {"days": int(len(s)), "ann_net": ann(s), "sharpe": sharpe(s),
            "sum_net": round(float(s.sum()), 6)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--out", default=os.path.join(ROOT, "reports"))
    ap.add_argument("--selfcheck", action="store_true")
    a = ap.parse_args()

    panel = build(os.path.join(a.root, "data", "raw"))
    elig = eligible(panel)
    print(f"可成交 {len(elig):,} 行 / {elig['code'].nunique()} 只", flush=True)

    res = {"window": [str(elig['date'].min().date()), str(elig['date'].max().date())],
           "codes": int(elig["code"].nunique()), "rows_eligible": int(len(elig)), "factors": {}}

    for name, col in (("size_成交额", "f_size"), ("size_流通市值", "f_mcap")):
        d = q5_daily(elig, col)
        yr_net = d["net"].groupby(d.index.year).sum()
        yr = {}
        for y, s in d.groupby(d.index.year)["net"]:
            yr[int(y)] = stats(s)
        tot = float(yr_net.sum())
        top2 = yr_net.abs().nlargest(2)
        top2_share = float(yr_net.loc[top2.index].sum() / tot) if tot != 0 else None
        ex = {}
        for y in (2015, 2021):
            sub = d[d.index.year != y]["net"]
            ex[f"ex{y}"] = stats(sub)
        # 板块分解：把 Q5 的日收益按"该板块在 Q5 内等权"重算
        brd = {}
        bret = {b: [] for b in ("沪主板", "深主板", "创业板", "科创板")}
        bcnt = {b: [] for b in bret}
        for d_, row in d.iterrows():
            for b in bret:
                if b in row["boards"]:
                    bcnt[b].append(row["boards"][b])
                else:
                    bcnt[b].append(0)
        # 各板块持仓占比（按只数）
        tot_n = sum(d["n"])
        board_share = {b: round(sum(bcnt[b]) / tot_n, 4) for b in bret}
        res["factors"][name] = {
            "col": col,
            "full": stats(d["net"]),
            "gross_sharpe": sharpe(d["gross"]),
            "ann_turnover": round(float(d["turn"].mean()) * ANN, 2),
            "by_year": yr,
            "yearly_sum_net": {int(k): round(float(v), 6) for k, v in yr_net.items()},
            "top2_years": [int(y) for y in top2.index],
            "top2_share_of_total": round(top2_share, 4) if top2_share is not None else None,
            "ex_year": ex,
            "board_share_of_q5": board_share,
            "capacity": {
                "med_amount_of_q5_median_yuan": int(d["med_amount"].median()),
                "p10_amount_of_q5_median_yuan": int(d["p10_amount"].median()),
                "med_price_yuan": round(float(d["med_price"].median()), 2),
                "med_holdings": int(d["n"].median()),
            },
            "holdings_last": d["codes"].iloc[-1],
        }
        f = res["factors"][name]
        print(f"\n{name}: 全期净年化 {f['full']['ann_net']:+.2%} 夏普 {f['full']['sharpe']} "
              f"换手 {f['ann_turnover']:.1f}")
        print(f"  前2年 {f['top2_years']} 贡献占比 {f['top2_share_of_total']:.1%}")
        for k, v in ex.items():
            print(f"  {k}: 净年化 {v['ann_net']:+.2%} 夏普 {v['sharpe']}")
        print(f"  板块占比 {board_share}")
        print(f"  容量: Q5 单票日成交额中位 {f['capacity']['med_amount_of_q5_median_yuan']:,} 元")

    os.makedirs(a.out, exist_ok=True)
    p = os.path.join(a.out, "size_decomp.json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    print(f"\n已写 {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
