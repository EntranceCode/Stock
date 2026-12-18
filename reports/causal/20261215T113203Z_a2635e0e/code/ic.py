# -*- coding: utf-8 -*-
r"""环0 横截面 IC：日频 Spearman IC -> 按年聚合 -> 手册判据。

判据（手册 §8）：①|IC 年均值| >= 0.02 ②12 个年值同号 >= 10 ③年值 t >= 2.58
（Bonferroni：同时检验 5 个因子，alpha=0.05/5=0.01，双侧临界 2.576）
环0 通过 = 5 个因子中 >= 2 个入选。

自检：python eval/ic.py --selfcheck（用构造数据证明指标可算、会随输入变、常数输入返 NaN）
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
from pathlib import Path
import sys

sys.stdout.reconfigure(encoding="utf-8")

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

MIN_XS = 100          # 截面最少股票数
MIN_HIST = 60         # 上市/数据不足 60 个交易日的观测剔除
IC_FLOOR = 0.02
T_CRIT = 2.58
SAME_SIGN_MIN = 10


# ---------------- 数据 ----------------
def load(raw_dir: str, codes: list[str] | None = None) -> pd.DataFrame:
    files = sorted(glob.glob(os.path.join(raw_dir, "year=*", "part-*.parquet")))
    if not files:
        raise SystemExit("没有 raw 数据，先跑 collect.py")
    df = pd.concat([pq.read_table(f).to_pandas() for f in files], ignore_index=True)
    df = df.drop_duplicates()
    if df.duplicated(["code", "date"]).any():
        raise ValueError("Conflicting duplicate code/date records require source review")
    # 只保留个股：sh.60/68、sz.00/002/300；剔除 sz.399xxx 等板块指数
    keep = df["code"].str.match(r"^(sh\.(60|68)|sz\.(00|30))\d{4}$")
    df = df[keep].copy()
    if codes is not None:
        df = df[df["code"].isin(set(codes))].copy()
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    df["adj"] = df["close"] * df["adj_ratio"]
    return df


def load_bad_returns(root: str) -> pd.DataFrame:
    p = os.path.join(root, "data", "quality", "bad_returns.parquet")
    pointer = Path(root) / "reports/quality/latest.json"
    if pointer.exists():
        evidence = json.loads(pointer.read_text(encoding="utf-8"))
        candidate = Path(evidence["path"]).resolve()
        if not candidate.is_relative_to(Path(root).resolve()) or hashlib.sha256(candidate.read_bytes()).hexdigest() != evidence["sha256"]:
            raise ValueError("Invalid quality evidence path or SHA-256")
        p = str(candidate)
    if not os.path.exists(p):
        return pd.DataFrame(columns=["code", "date"])
    b = pq.read_table(p).to_pandas()
    b["date"] = pd.to_datetime(b["date"]).dt.date
    return b[["code", "date"]].drop_duplicates()


# ---------------- 因子 ----------------
# 因子配方：唯一真源。审计器直接 import 这份，避免"审的公式"和"用的公式"是两套。
# 每个 lambda 只允许用 t 及之前的数据（前视审计会逐切点验证这一点）。
FACTOR_RECIPE = {
    "rev5": lambda adj, ret1, turn, amount: -(adj / adj.shift(5) - 1.0),
    "mom20": lambda adj, ret1, turn, amount: adj / adj.shift(20) - 1.0,
    "vol20": lambda adj, ret1, turn, amount: -ret1.rolling(20).std(),
    "turn20": lambda adj, ret1, turn, amount: -turn.rolling(20).mean(),
    "size": lambda adj, ret1, turn, amount: -np.log(amount.rolling(20).mean().clip(lower=1.0)),
}


def build_features(df: pd.DataFrame, bad: pd.DataFrame,
                   recipe: dict | None = None, filter_tradable: bool = True) -> pd.DataFrame:
    """在每只票的时序上算因子与前瞻收益；返回带 factor_* 与 fwd5 的表。

    筛选只使用当日已知状态；前瞻收益是评价标签，不参与候选资格。
    filter_tradable=False 用于独立的公式前视审计。
    """
    recipe = recipe or FACTOR_RECIPE
    out = []
    for code, g in df.groupby("code", sort=False):
        g = g.reset_index(drop=True)
        adj = g["adj"]
        ret1 = adj.pct_change(fill_method=None)   # 显式不填充，避免未来版本默认变更改变口径
        turn = g["turn"]
        amount = g["amount"]
        feat = pd.DataFrame({
            "code": code,
            "date": g["date"],
            "adj": adj,
            "ret1": ret1,
            "fwd5": adj.shift(-5) / adj - 1.0,
            "tradestatus": g["tradestatus"],
            "is_st": g["is_st"],
            "limit_up": g["limit_up"],
            "close": g["close"],
            "n_obs": np.arange(1, len(g) + 1),
            # 次日是否被封在涨停（无法买入）
            "next_close": g["close"].shift(-1),
            "next_limit_up": g["limit_up"].shift(-1),
        })
        for name, fn in recipe.items():
            feat[f"f_{name}"] = fn(adj, ret1, turn, amount)
        out.append(feat)
    f = pd.concat(out, ignore_index=True)

    if len(bad):
        bad_keys = {(str(r.code), pd.Timestamp(r.date).date()) for r in bad.itertuples()}
        for _, group in f.groupby("code", sort=False):
            hit = pd.Series([(str(r.code), pd.Timestamp(r.date).date()) in bad_keys
                             for r in group.itertuples()], index=group.index)
            crossing = hit.copy()
            for offset in range(1, 6):
                crossing |= hit.shift(-offset, fill_value=False)
            f.loc[crossing.index[crossing], "fwd5"] = np.nan
            for name in recipe:
                f.loc[hit.index[hit], "f_" + name] = np.nan

    if not filter_tradable:
        return f

    # 可交易过滤
    f = f[(f["tradestatus"] == 1) & (f["is_st"] == 0) & (f["n_obs"] >= MIN_HIST)]
    return f


FACTORS = ["rev5", "mom20", "vol20", "turn20", "size"]


# ---------------- IC ----------------
def daily_ic(feat: pd.DataFrame, factor: str, min_xs: int = MIN_XS) -> pd.Series:
    """按日横截面 Spearman IC（秩相关）。"""
    col = f"f_{factor}"
    w = feat[["date", "code", col, "fwd5"]].dropna()
    if w.empty:
        return pd.Series(dtype=float)
    x = w.pivot(index="date", columns="code", values=col)
    y = w.pivot(index="date", columns="code", values="fwd5")
    y = y.reindex(index=x.index, columns=x.columns)

    ics, dates = [], []
    xv = x.to_numpy(dtype=float)
    yv = y.to_numpy(dtype=float)
    for i in range(xv.shape[0]):
        a, b = xv[i], yv[i]
        m = np.isfinite(a) & np.isfinite(b)
        if m.sum() < min_xs:
            continue
        ra = pd.Series(a[m]).rank().to_numpy()
        rb = pd.Series(b[m]).rank().to_numpy()
        sa, sb = ra.std(), rb.std()
        if sa == 0 or sb == 0:
            continue
        ics.append(float(np.mean((ra - ra.mean()) * (rb - rb.mean())) / (sa * sb)))
        dates.append(x.index[i])
    return pd.Series(ics, index=pd.to_datetime(dates), dtype=float)


def yearly(ic: pd.Series) -> pd.Series:
    return ic.groupby(ic.index.year).mean()


def judge(y: pd.Series) -> dict:
    y = y.dropna()
    n = len(y)
    if n == 0:
        return {"years": 0, "mean": None, "t": None, "same_sign": 0, "selected": False,
                "why": "无年值"}
    mean = float(y.mean())
    sd = float(y.std(ddof=1)) if n > 1 else 0.0
    t = float(mean / sd * np.sqrt(n)) if sd > 0 else 0.0
    sign = 1 if mean >= 0 else -1
    same = int((np.sign(y) == sign).sum())
    # 同号判定已随 sign 取方向，t 也必须取双侧：否则同号 12/12 的强负向因子会被判死
    ok = (abs(mean) >= IC_FLOOR) and (same >= SAME_SIGN_MIN) and (abs(t) >= T_CRIT)
    fail = []
    if abs(mean) < IC_FLOOR:
        fail.append(f"|IC|={abs(mean):.4f}<0.02")
    if same < SAME_SIGN_MIN:
        fail.append(f"同号{same}/{n}<10")
    if abs(t) < T_CRIT:
        fail.append(f"|t|={abs(t):.2f}<2.58")
    return {"years": n, "mean": round(mean, 5), "t": round(t, 2),
            "direction": "正向" if sign > 0 else "负向（需取反使用）",
            "same_sign": same, "selected": bool(ok),
            "why": ("满足三条（方向：" + ("正向" if sign > 0 else "负向，回测时因子取反") + "）")
            if ok else "；".join(fail)}


# ---------------- 自检 ----------------
def test_metric_selfcheck(verbose: bool = True) -> bool:
    """构造数据证明 IC 指标真实可用（而非恒 0 / 常量 / 回填）。"""
    rng = np.random.default_rng(7)
    n_code, n_day = 120, 300
    rets = rng.normal(0, 0.02, size=(n_day, n_code))
    codes = [f"s{i:03d}" for i in range(n_code)]
    dates = pd.bdate_range("2020-01-01", periods=n_day)

    def make(factor_vals: np.ndarray, y: np.ndarray) -> pd.DataFrame:
        f = pd.DataFrame({"date": np.repeat(dates, n_code),
                          "code": np.tile(codes, n_day),
                          "f_x": factor_vals.reshape(-1), "fwd5": y.reshape(-1)})
        return f

    y = rets
    # a) 真信号：factor 与 y 高度相关
    f_sig = y + rng.normal(0, 0.004, size=y.shape)
    ic_sig = daily_ic(make(f_sig, y), "x", min_xs=50)
    # b) 反号：同一 factor，y 取负
    ic_rev = daily_ic(make(f_sig, -y), "x", min_xs=50)
    # c) 常数因子
    ic_const = daily_ic(make(np.ones_like(y), y), "x", min_xs=50)

    checks = {
        "a.能算出且显著": (len(ic_sig) > 100 and abs(ic_sig.mean()) > 0.5),
        "b.收益反号后 IC 变号": (len(ic_sig) > 0 and len(ic_rev) > 0
                                 and np.sign(ic_sig.mean()) == -np.sign(ic_rev.mean())),
        "c.常数因子返回空/NaN 而非 0": (len(ic_const) == 0),
        "d.与相邻指标不同值": (len(ic_sig) > 0 and abs(ic_sig.mean() - y.mean()) > 1e-6),
    }
    if verbose:
        for k, v in checks.items():
            print(f"  [{('PASS' if v else 'FAIL')}] {k}")
        if len(ic_sig):
            print(f"  参考值：IC(真信号)={ic_sig.mean():.4f}  IC(反号)={ic_rev.mean():.4f}  "
                  f"样本日数={len(ic_sig)}")
    return all(checks.values())


# ---------------- 报告 ----------------
def run(root: str, factors: list[str], out_dir: str, codes_file: str | None = None) -> dict:
    from datetime import datetime, timezone
    from uuid import uuid4
    out_dir = str(Path(out_dir) / "causal_ic" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]))
    codes = None
    if codes_file:
        codes = json.load(open(codes_file, encoding="utf-8"))
        print(f"限定代码清单 {os.path.basename(codes_file)}：{len(codes)} 个代码")
    df = load(os.path.join(root, "data", "raw"), codes)
    bad = load_bad_returns(root)
    feat = build_features(df, bad)
    print(f"特征表 {len(feat):,} 行 / {feat['code'].nunique()} 只 / "
          f"{feat['date'].min()} ~ {feat['date'].max()}")

    res = {}
    table_years = {}
    for fac in factors:
        ic = daily_ic(feat, fac)
        y = yearly(ic)
        j = judge(y)
        res[fac] = {"ic_days": int(len(ic)), "ic_mean_all": round(float(ic.mean()), 5) if len(ic) else None,
                    **j}
        table_years[fac] = {int(k): (round(float(v), 4) if pd.notna(v) else None) for k, v in y.items()}
        print(f"  {fac:8s} 日IC {len(ic):5d} 天 | 年均值 {j['mean']} | t={j['t']} | "
              f"同号 {j['same_sign']}/{j['years']} | {'入选' if j['selected'] else '未入选'} ({j['why']})")

    n_sel = sum(1 for v in res.values() if v["selected"])
    passed = n_sel >= 2
    report = {
        "interpretation": "exploratory_historical_association_not_strategy_admission",
        "investment_verdict": "not_evaluated",
        "limitations": ["fixed_historical_sample", "overlapping_forward_labels", "price_adjustment_and_availability_unverified"],
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "rows": int(len(feat)),
        "codes": int(feat["code"].nunique()),
        "date_min": str(feat["date"].min()),
        "date_max": str(feat["date"].max()),
        "criteria": {"ic_floor": IC_FLOOR, "t_crit": T_CRIT, "same_sign_min": SAME_SIGN_MIN,
                     "bonferroni_m": len(factors), "alpha": 0.05, "pass_rule": ">=2 of 5"},
        "factors": res,
        "yearly_ic": table_years,
        "selected_count": n_sel,
        "ring0_pass": bool(passed),
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "ic_probe.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)

    years = sorted({y for v in table_years.values() for y in v})
    lines = ["| 因子 | " + " | ".join(str(y) for y in years) + " | 均值 | t | 同号 | 判定 |",
             "|" + "---|" * (len(years) + 5)]
    for fac in factors:
        v = res[fac]
        cells = " | ".join("—" if table_years[fac].get(y) is None else f"{table_years[fac][y]:+.3f}"
                           for y in years)
        mean_s = "—" if v["mean"] is None else f"{v['mean']:+.4f}"
        t_s = "—" if v["t"] is None else f"{v['t']:.2f}"
        lines.append(f"| {fac} | {cells} | {mean_s} | {t_s} | "
                     f"{v['same_sign']}/{v['years']} | {'入选' if v['selected'] else '未入选'} |")
    md = "\n".join(lines)
    with open(os.path.join(out_dir, "ic_probe.md"), "w", encoding="utf-8") as fh:
        fh.write("# 环0 IC 探针（探索性历史关联，不是策略准入）\n\n" + md + "\n\n"
                 f"入选 {n_sel}/5 → 环0 {'通过' if passed else '未通过'}"
                 f"（判据：|IC|≥0.02、12 年同号≥10、t≥2.58）\n")
    print(f"\n入选 {n_sel}/{len(factors)} → 环0 {'通过' if passed else '未通过'}")
    print(f"已写 {out_dir}\\ic_probe.json 与 .md")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--factors", default=",".join(FACTORS))
    ap.add_argument("--out", default=None)
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--codes-file", default=None, help="只算清单内的票（用于同库复现基线样本）")
    a = ap.parse_args()
    if a.selfcheck:
        ok = test_metric_selfcheck()
        print("自检" + ("全部通过" if ok else "未通过"))
        return 0 if ok else 1
    out = a.out or os.path.join(a.root, "reports")
    run(a.root, [x.strip() for x in a.factors.split(",") if x.strip()], out, a.codes_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
