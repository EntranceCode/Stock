"""Decision-only features and selectors, separated from future return labels."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import numpy as np
import pandas as pd

import ic as M


def features(raw):
    required = {"date", "code", "open", "high", "low", "close", "adj_ratio", "volume", "amount", "turn", "tradestatus", "is_st", "preclose"}
    if required - set(raw):
        raise ValueError(f"Missing input fields: {sorted(required - set(raw))}")
    data = raw.copy()
    data["date"] = pd.to_datetime(data["date"])
    if data.duplicated(["date", "code"]).any():
        raise ValueError("Duplicate code/date observations must be resolved explicitly")
    session_index = {day: index for index, day in enumerate(sorted(data["date"].unique()))}
    parts = []
    for _, group in data.groupby("code", sort=True):
        group = group.sort_values("date").reset_index(drop=True)
        for column in required - {"date", "code"}:
            group[column] = pd.to_numeric(group[column], errors="coerce")
        adj = group["close"] * group["adj_ratio"]
        valid = np.isfinite(adj) & (adj > 0) & np.isfinite(group["close"]) & (group["close"] > 0)
        prices = group[["open", "high", "low", "close"]]
        activity = group[["volume", "amount"]]
        active_ok = (np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
                     & group["high"].eq(prices.max(axis=1)) & group["low"].eq(prices.min(axis=1))
                     & np.isfinite(activity).all(axis=1) & activity.ge(0).all(axis=1))
        valid &= group["tradestatus"].eq(0) | (group["tradestatus"].eq(1) & active_ok)
        group["valid_observation"] = valid
        gap = group["date"].map(session_index).diff().gt(1)
        group["research_segment"] = (gap | ~valid | ~valid.shift(1, fill_value=True)).cumsum()
        group["n_obs"] = group.groupby("research_segment").cumcount() + 1
        for name in M.FACTOR_RECIPE:
            group["f_" + name] = np.nan
        for _, segment in group.groupby("research_segment", sort=False):
            prices = adj.loc[segment.index]
            returns = prices.pct_change(fill_method=None)
            for name, recipe in M.FACTOR_RECIPE.items():
                group.loc[segment.index, "f_" + name] = recipe(prices, returns, segment["turn"], segment["amount"])
        # Do not carry next_*, r_hold, or forward labels into a selector.
        group = group[[column for column in group if not column.startswith("next") and column not in ("r_hold", "fwd5")]]
        group["decision_eligible"] = (valid & (group["tradestatus"] == 1) & (group["is_st"] == 0)
            & (group["n_obs"] >= M.MIN_HIST) & (group["close"] > 0)
            & (group["adj_ratio"] > 0) & (group["volume"] > 0) & (group["amount"] > 0))
        parts.append(group)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def select_targets(frame, factor="size", n_hold=10, min_xs=100, illiq_tail=0.2, price_cap=20.0, seed=7, rebalance="annual"):
    if factor not in M.FACTOR_RECIPE or n_hold <= 0 or min_xs < 5 or not 0 <= illiq_tail < 1 or price_cap <= 0:
        raise ValueError("Invalid frozen selection parameters")
    if rebalance not in ("annual", "monthly", "daily"):
        raise ValueError("Unsupported rebalance schedule")
    decisions, records, periods = {}, [], set()
    rng = np.random.default_rng(seed)
    for day, group in frame.groupby("date", sort=True):
        period = day.year if rebalance == "annual" else (day.year, day.month) if rebalance == "monthly" else day
        if period in periods:
            continue
        column = "f_" + factor
        eligible = group.loc[group["decision_eligible"] & np.isfinite(group[column])].sort_values("code")
        if len(eligible) < min_xs:
            continue
        labels = pd.qcut(eligible[column], 5, labels=False, duplicates="drop")
        if labels.nunique() != 5:
            continue
        periods.add(period)
        pool = eligible.loc[labels == 4]
        if factor == "size" and len(pool):
            pool = pool[pool["amount"] > pool["amount"].quantile(illiq_tail)]
        pool = pool[pool["close"] <= price_cap]  # Decision close, never next open.
        codes = pool["code"].to_numpy()
        picked = sorted(rng.choice(codes, size=min(n_hold, len(codes)), replace=False).tolist()) if len(codes) else []
        key = day.date().isoformat()
        # A partial basket reserves its empty slots as cash.
        decisions[key] = {code: 1 / n_hold for code in picked}
        records.append({"date": key, "eligible_count": len(eligible), "pool_count": len(pool), "picked": picked,
                        "empty_slots": n_hold - len(picked), "industry_constraint": "not_applied_current_snapshot_is_not_history"})
    return decisions, records


def price_limits(code, day, preclose, is_st):
    """Bounded research reconstruction; not verified exchange reference prices.

    Historical ST/IPO/relisting exceptions are not silently called normal.
    Correct the explicit GEM date error in the old collector; exclude ST bands.
    """
    if not np.isfinite(preclose) or preclose <= 0 or is_st != 0:
        return None, None
    digits = code.split(".")[-1]
    if digits.startswith(("688", "689")):
        rate = Decimal("0.20")
    elif digits.startswith(("300", "301", "302")):
        rate = Decimal("0.20") if day >= "2020-08-24" else Decimal("0.10")
    elif digits.startswith(("60", "00")):
        rate = Decimal("0.10")
    else:
        return None, None
    price = Decimal(str(preclose))
    return (float((price * (1 + rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            float((price * (1 - rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)))


def sessions_from_frame(frame, start, end):
    sessions, differences = {}, 0
    for row in frame.loc[(frame["date"] >= start) & (frame["date"] <= end)].to_dict("records"):
        day = row.pop("date").date().isoformat()
        code = row["code"]
        up, down = price_limits(code, day, row["preclose"], row["is_st"])
        if up is not None and (row.get("limit_up") != up or row.get("limit_down") != down):
            differences += 1
        row["limit_up"], row["limit_down"] = up, down
        sessions.setdefault(day, {})[code] = row
    return sessions, differences
