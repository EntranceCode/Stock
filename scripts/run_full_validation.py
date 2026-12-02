"""Full-validation harness for a snapshot series (section 10.2 acceptance).

Runs the engine on one series in several configurations and compares against a
risk-matched benchmark, then reports accounting red lines and the honesty
caveats that bound every number:

* benchmarks - equal-weight buy-and-hold of the same candidate universe inside
  the same budget sleeves, entry costs applied once, valued on adjusted closes;
* risk-matched static - that same buy-and-hold path scaled by one exposure
  factor until its realised volatility equals the hybrid's (§10.2 #4), so a
  return difference cannot be explained by simply holding less equity;
* section 10.3 metrics - net-of-fees annualised return, max drawdown,
  annualised volatility, Sharpe and Calmar under a declared zero risk-free
  rate, gross/one-way turnover, fee ratio, drawdown recovery sessions,
  position concentration (HHI, top1/top3), and the unexecutable ratio;
* ablations - each budget sleeve alone and without the stock sleeve;
* attribution - full-sample and last-window return correlation with the
  hybrid, plus drawdown-overlap ratios, explicitly diagnostic only;
* slippage sensitivity - 0/5/10/20 basis points through the engine cost model;
* pressure scenarios - commission multiples, budget and volatility-target
  neighbourhoods, three chronological market phases, and one extra execution
  session; all cells reported, none selected as a headline;
* universe scope - ``--symbols`` / ``--symbol-limit`` replay only symbols the
  written series declares; the subset is recorded and disclaimed as NOT a
  full-universe result, and older bundles missing contract fields are refused
  with an explicit reason rather than padded with invented values;
* time slices - market phases and the 60/20/20 split are memory slices of the
  immutable snapshots, verified equal to reloading those sessions from disk,
  so a multi-GB series is read once instead of seven times;
* out-of-sample - a 60/20/20 time split of the same written series, explicitly
  recorded as NOT a sealed independent dataset, with the 15-20% drawdown
  research target verdict;
* red lines - negative cash, ledger reconstruction, unexecutable-reduction
  ratio, and actual limit violations by constraint, per run.

``--relax-gates`` relaxes the three verification gates for a mechanics check and
is recorded in every output row; without it the engine holds cash by design and
the run only proves the gates work.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from hybrid_quant.backtest import run_backtest
from hybrid_quant.models import (AssetType, DailyBar, DataSnapshot, FeeConfig,
                                 RiskConfig, Security, StockFactorObservation)

BUDGETS = {"stock": 0.40, "etf_rotation": 0.35, "defensive": 0.25}
ABLATIONS = {
    "hybrid_full": BUDGETS,
    "stock_only": {"stock": 1.00, "etf_rotation": 0.0, "defensive": 0.0},
    "etf_only": {"stock": 0.0, "etf_rotation": 1.00, "defensive": 0.0},
    "defensive_only": {"stock": 0.0, "etf_rotation": 0.0, "defensive": 1.00},
    "no_stock": {"stock": 0.0, "etf_rotation": 0.50, "defensive": 0.50},
}
SLIPPAGE_STEPS = (0.0, 5.0, 10.0, 20.0)
COMMISSION_MULTIPLIERS = (0.5, 1.0, 2.0)
BUDGET_NEIGHBORHOOD = {
    "35_40_25": {"stock": 0.35, "etf_rotation": 0.40, "defensive": 0.25},
    "40_35_25": BUDGETS,
    "45_30_25": {"stock": 0.45, "etf_rotation": 0.30, "defensive": 0.25},
}
VOL_TARGET_NEIGHBORHOOD = (0.10, 0.12, 0.14)
INITIAL_CASH = 1_000_000.0
SESSIONS_PER_YEAR = 252


def daily_returns(navs: list[float]) -> list[float]:
    return [later / earlier - 1.0 for earlier, later in zip(navs, navs[1:])]


def annualized_volatility(navs: list[float]) -> float:
    returns = daily_returns(navs)
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    variance = sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)
    return math.sqrt(variance * SESSIONS_PER_YEAR)


def sharpe_zero_rf(navs: list[float]) -> float:
    """§10.3: annualised Sharpe under an explicitly declared zero risk-free rate."""
    returns = daily_returns(navs)
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    variance = sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)
    if variance <= 0:
        return 0.0
    return mean / math.sqrt(variance) * math.sqrt(SESSIONS_PER_YEAR)


def max_drawdown_of(navs: list[float]) -> float:
    peak, worst = navs[0], 0.0
    for nav in navs:
        peak = max(peak, nav)
        worst = max(worst, 1 - nav / peak)
    return worst


def annualized_return_net(navs: list[float]) -> float:
    """§10.3 annualised NAV return; the NAV path already carries all costs."""
    if len(navs) < 2 or navs[0] <= 0 or navs[-1] <= 0:
        return 0.0
    return (navs[-1] / navs[0]) ** (SESSIONS_PER_YEAR / (len(navs) - 1)) - 1


def calmar_zero_rf(navs: list[float]) -> float | None:
    """§10.3 Calmar under zero risk-free rate; undefined without a drawdown."""
    drawdown = max_drawdown_of(navs)
    return annualized_return_net(navs) / drawdown if drawdown > 0 else None


def turnover_metrics(result, navs: list[float]) -> dict:
    """§10.3 turnover, with both numerator and denominator stated."""
    buys = sum(abs(fill["notional"]) for fill in result["fills"] if fill["side"] == "buy")
    sells = sum(abs(fill["notional"]) for fill in result["fills"] if fill["side"] == "sell")
    mean_nav = sum(navs) / len(navs)
    if mean_nav <= 0:
        return {"status": "not_comparable", "reason": "non-positive mean NAV"}
    return {"status": "reported", "buy_notional": round(buys, 2),
            "sell_notional": round(sells, 2),
            "gross_turnover": round((buys + sells) / mean_nav, 6),
            "one_way_turnover": round(min(buys, sells) / mean_nav, 6),
            "basis": "absolute fill notionals over mean NAV in the replay window; gross, not annualised"}


def drawdown_recovery(navs: list[float]) -> dict:
    """§10.3 sessions needed to regain the peak preceding the worst drawdown."""
    if len(navs) < 2:
        return {"status": "insufficient_history", "sessions": None}
    peak, peak_i, worst = navs[0], 0, 0.0
    worst_peak_i, trough_i = 0, 0
    for index, nav in enumerate(navs):
        if nav > peak:
            peak, peak_i = nav, index
        depth = 1 - nav / peak
        if depth > worst:
            worst, worst_peak_i, trough_i = depth, peak_i, index
    if worst <= 0:
        return {"status": "no_drawdown", "sessions": 0, "max_drawdown": 0.0}
    target = navs[worst_peak_i]
    recovered = next((index for index in range(trough_i + 1, len(navs))
                      if navs[index] >= target - 1e-9), None)
    base = {"max_drawdown": round(worst, 6), "peak_session_index": worst_peak_i,
            "trough_session_index": trough_i}
    if recovered is None:
        return {**base, "status": "not_recovered_within_window", "sessions": None,
                "unrecovered_sessions": len(navs) - 1 - trough_i}
    return {**base, "status": "recovered", "sessions": recovered - trough_i,
            "unrecovered_sessions": 0}


def concentration_metrics(result, navs: list[float]) -> dict:
    """§10.3 position concentration from the engine's own final valuation prices."""
    prices = result.get("final_prices", {})
    holdings = result["equity"][-1]["holdings"]
    weights = []
    for symbol, quantity in holdings.items():
        price = prices.get(symbol)
        if price is not None and navs[-1] > 0:
            weights.append(max(0.0, quantity * price / navs[-1]))
    weights.sort(reverse=True)
    return {"basis": "engine final-session valuation prices over final NAV",
            "position_count": len(holdings), "valued_positions": len(weights),
            "unvalued_positions": len(holdings) - len(weights),
            "gross_exposure": round(sum(weights), 6),
            "top1_weight": round(weights[0], 6) if weights else 0.0,
            "top3_weight": round(sum(weights[:3]), 6),
            "hhi": round(sum(weight * weight for weight in weights), 6)}


def correlation(left: list[float], right: list[float]) -> float | None:
    if len(left) != len(right) or len(left) < 2:
        return None
    mean_left, mean_right = sum(left) / len(left), sum(right) / len(right)
    var_left = sum((item - mean_left) ** 2 for item in left)
    var_right = sum((item - mean_right) ** 2 for item in right)
    if var_left <= 0 or var_right <= 0:
        return None
    covariance = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right))
    return covariance / math.sqrt(var_left * var_right)


def drawdown_flags(navs: list[float]) -> list[bool]:
    peak = navs[0]
    flags = []
    for nav in navs:
        peak = max(peak, nav)
        flags.append(nav < peak - 1e-9)
    return flags


REQUIRED_SECURITY_FIELDS = (
    "symbol", "exchange", "asset_type", "listed_on", "buy_lot_size",
    "settlement_sessions", "industry_exposure", "tracking_index",
    "historical_metadata_verified", "lookthrough_verified",
    "eligible_for_new_positions",
)


def series_scope(index: dict, symbols=None, symbol_limit: int | None = None) -> dict:
    """Resolve the replay universe from symbols the written series declares.

    A subset is never silently padded from the registry: unknown codes are
    rejected, and the report has to state that a subset is not full-universe.
    """
    declared = tuple(sorted(index["symbols"]["included"]))
    if symbols is not None and symbol_limit is not None:
        raise ValueError("Use either --symbols or --symbol-limit, not both")
    subset = symbols is not None or symbol_limit is not None
    if symbols is not None:
        requested = tuple(sorted(set(symbols)))
        unknown = [item for item in requested if item not in declared]
        if unknown:
            raise ValueError(f"Symbols not declared by the series: {unknown}")
        selected, selection = requested, "explicit --symbols list"
    elif symbol_limit is not None:
        if symbol_limit < 1:
            raise ValueError("--symbol-limit must be at least 1")
        selected = declared[:symbol_limit]
        selection = f"first {symbol_limit} declared symbols in sorted order"
    else:
        selected, selection = declared, "all symbols declared by the written series"
    return {
        "mode": "symbol_subset" if subset else "all_declared_symbols",
        "selection": selection,
        "declared_symbols": len(declared),
        "loaded_symbols": len(selected),
        "is_symbol_subset": subset,
        "is_full_registered_universe": False,
        "selected_symbols": list(selected) if subset else [],
        "note": "The written series is itself a candidate subset of the registered datasets; "
                "a symbol subset replay is not a full-universe result.",
    }


def load_series(series_dir: Path, relaxed: bool, start: date | None = None,
                end: date | None = None, *, symbols=None,
                symbol_limit: int | None = None) -> tuple[DataSnapshot, ...]:
    """Rebuild engine snapshots from a written series, optionally gated open.

    ``symbols`` / ``symbol_limit`` keep only a declared subset so a large
    series can be replayed without materialising every symbol. Bundles from an
    older schema are rejected with an explicit reason; no field is invented to
    make them load. Parsed dates are shared across sessions because every
    bundle repeats its trailing window and the values are immutable.
    """
    index = json.loads((series_dir / "series.json").read_text(encoding="utf-8"))
    scope = series_scope(index, symbols, symbol_limit)
    wanted = frozenset(scope["selected_symbols"]) if scope["is_symbol_subset"] else None
    dates: dict[str, date] = {}
    instants: dict[str, datetime] = {}

    def as_date(text: str) -> date:
        value = dates.get(text)
        if value is None:
            value = dates[text] = date.fromisoformat(text)
        return value

    def as_instant(text: str) -> datetime:
        value = instants.get(text)
        if value is None:
            value = instants[text] = datetime.fromisoformat(text)
        return value

    snapshots = []
    for entry in index["sessions"]:
        day = as_date(entry["trade_date"])
        if start is not None and day < start:
            continue
        if end is not None and day > end:
            continue
        payload = json.loads((series_dir / entry["manifest"]).parent.joinpath("payload.json").read_text(encoding="utf-8"))
        securities = {}
        for record in payload["securities"]:
            if wanted is not None and record["symbol"] not in wanted:
                continue
            missing = [key for key in REQUIRED_SECURITY_FIELDS if key not in record]
            if missing:
                raise ValueError(
                    f"Series {index['series_id']} session {day.isoformat()}: incompatible bundle "
                    f"schema, missing {missing}; rebuild with the current builder (fields are "
                    f"never invented to make an old series load)")
            securities[record["symbol"]] = Security(
                symbol=record["symbol"], asset_type=AssetType(record["asset_type"]),
                listed_on=as_date(record["listed_on"]), exchange=record["exchange"],
                delist_date=(as_date(record["delist_date"]) if record.get("delist_date") else None),
                buy_lot_size=record["buy_lot_size"], settlement_sessions=record["settlement_sessions"],
                industry_exposure={"unclassified": 1.0} if relaxed else dict(record["industry_exposure"]),
                tracking_index=record["tracking_index"],
                historical_metadata_verified=True if relaxed else record["historical_metadata_verified"],
                lookthrough_verified=True if relaxed else record["lookthrough_verified"],
                eligible_for_new_positions=True if relaxed else record["eligible_for_new_positions"])
        histories = {symbol: [] for symbol in securities}
        for record in payload["bars"]:
            if wanted is not None and record["symbol"] not in wanted:
                continue
            histories[record["symbol"]].append(DailyBar(
                symbol=record["symbol"], trade_date=as_date(record["trade_date"]),
                open=record["open"], high=record["high"], low=record["low"], close=record["close"],
                turnover=record["turnover"], available_at=as_instant(record["available_at"]),
                adjusted_close=record["adjusted_close"], volume=record.get("volume"),
                tradable=record["tradable"],
                buyable=record["buyable"], sellable=record["sellable"]))
        factors = {symbol: [] for symbol in securities}
        for record in payload["factors"]:
            if wanted is not None and record["symbol"] not in wanted:
                continue
            factors[record["symbol"]].append(StockFactorObservation(
                symbol=record["symbol"], quality=record["quality"], value=record["value"],
                available_at=as_instant(record["available_at"]),
                original_version_verified=True if relaxed else record["original_version_verified"]))
        ages = payload["listing_age_sessions"]
        if wanted is not None:
            ages = {key: value for key, value in ages.items() if key in wanted}
        snapshots.append(DataSnapshot(
            as_instant(payload["decision_at"]), securities,
            {symbol: tuple(items) for symbol, items in histories.items()},
            {symbol: tuple(items) for symbol, items in factors.items()},
            ages))
    return tuple(snapshots)


def slice_snapshots(snapshots, start: date | None = None,
                    end: date | None = None) -> tuple[DataSnapshot, ...]:
    """Chronological slice of already-materialised, immutable snapshots.

    Market phases and the 60/20/20 split used to re-read the same bundles from
    disk six times. A full-pool series is several GB, so that is pure I/O
    duplication: the engine owns all mutable account state and never writes to
    a snapshot. ``load_series(..., start, end)`` produces identical values.
    """
    return tuple(snapshot for snapshot in snapshots
                 if (start is None or snapshot.decision_at.date() >= start)
                 and (end is None or snapshot.decision_at.date() <= end))


def engine_run(snapshots, budgets, slippage_bps, *, fee_config=None, risk_config=None,
               execution_delay_sessions=0):
    # D5 (2026-11-10): no verified historical industry source. Disable the
    # industry cap explicitly and record it, rather than letting a synthetic
    # single bucket silently bind the whole equity sleeve.
    fees = fee_config if fee_config is not None else FeeConfig(slippage_bps=slippage_bps)
    risk = risk_config if risk_config is not None else RiskConfig(industry_cap_enabled=False)
    return run_backtest(snapshots, initial_cash=INITIAL_CASH, fee_config=fees,
                        risk_config=risk, budgets=budgets,
                        extra_execution_delay_sessions=execution_delay_sessions)


def summarize(result) -> dict:
    equity = result["equity"]
    navs = [item["nav"] for item in equity]
    # The denominator is every desired reduction, not just the ones that could
    # not be executed; counting only the latter makes the ratio trivially 1.0.
    attempted = sum(item.get("desired_reductions", 0) for item in result["decisions"])
    reductions = sum(1 for item in result["decisions"]
                     for order in item.get("unexecutable_reductions", []))
    fees = sum(fill["commission"] + fill["tax"] for fill in result["fills"])
    violation_counts = Counter(
        violation["constraint"] for decision in result["decisions"]
        for violation in decision["actual_limit_violations"])
    calmar = calmar_zero_rf(navs)
    return {
        "sessions": len(equity),
        "orders": len(result["orders"]),
        "fills": len(result["fills"]),
        "final_nav": round(navs[-1], 2),
        "total_return": round(navs[-1] / navs[0] - 1, 6),
        "max_drawdown": round(max_drawdown_of(navs), 6),
        "annualized_volatility": round(annualized_volatility(navs), 6),
        "annualized_return_net_of_fees": round(annualized_return_net(navs), 6),
        "sharpe_zero_rf": round(sharpe_zero_rf(navs), 6),
        "calmar_zero_rf": round(calmar, 6) if calmar is not None else None,
        "turnover": turnover_metrics(result, navs),
        "drawdown_recovery": drawdown_recovery(navs),
        "concentration": concentration_metrics(result, navs),
        "fees_paid": round(fees, 2),
        "fee_ratio": round(fees / INITIAL_CASH, 6),
        "distinct_symbols_bought": len({fill["symbol"] for fill in result["fills"] if fill["side"] == "buy"}),
        "desired_reductions": attempted,
        "unexecutable_reductions": reductions,
        "unexecutable_ratio": round(reductions / attempted, 6) if attempted else 0.0,
        "actual_limit_violations": sum(violation_counts.values()),
        "actual_limit_violations_by_constraint": dict(sorted(violation_counts.items())),
        "negative_cash_sessions": len([item for item in equity if item["cash"] < -1e-6]),
        "execution_statuses": {status: sum(1 for event in result["execution_events"] if event["status"] == status)
                               for status in sorted({event["status"] for event in result["execution_events"]})},
    }


def reconcile(result) -> dict:
    """Independent cash and holdings reconstruction from the fills."""
    cash, holdings = INITIAL_CASH, {}
    for fill in result["fills"]:
        fee = fill["commission"] + fill["tax"]
        if fill["side"] == "buy":
            cash -= fill["notional"] + fee
            holdings[fill["symbol"]] = holdings.get(fill["symbol"], 0) + fill["quantity"]
        else:
            cash += fill["notional"] - fee
            holdings[fill["symbol"]] -= fill["quantity"]
    holdings = {symbol: quantity for symbol, quantity in holdings.items() if quantity}
    final = result["equity"][-1]
    return {"cash_difference": round(abs(cash - final["cash"]), 9),
            "holdings_match": holdings == final["holdings"]}


def gate_diagnostics(result) -> dict:
    """Explain an all-cash run instead of reporting unexplained zeros.

    The engine records why every candidate was excluded; the acceptance report
    must carry those reasons so a zero-order result is evidence about the data
    gates and cannot be mistaken for a strategy result.
    """
    first = result["decisions"][0] if result["decisions"] else {}
    per_sleeve = {}
    for sleeve, target in first.get("strategy_targets", {}).items():
        messages = target.get("reasons", [])
        excluded = [item for item in messages if item.startswith("Excluded ")]
        distinct = sorted({item.split(": ", 1)[1] for item in excluded if ": " in item})
        per_sleeve[sleeve] = {
            "excluded_count": len(excluded),
            "distinct_exclusion_reasons": distinct,
            "other_reasons": [item for item in messages if not item.startswith("Excluded ")],
        }
    return {"orders": len(result["orders"]), "per_sleeve": per_sleeve}


def buy_and_hold(snapshots, budgets) -> tuple[list[float], int]:
    """Equal-weight buy-and-hold NAV path over the same candidate universe.

    Entry costs are applied once at the first session on the engine's cost
    model; valuation uses adjusted closes, so the path is a total-return proxy
    for the same asset mix without any selection.
    """
    fees = FeeConfig()
    navs, cash, holdings = [], INITIAL_CASH, {}
    first = snapshots[0]
    for sleeve, budget in budgets.items():
        if budget <= 0:
            continue
        wanted = {"stock": AssetType.STOCK, "etf_rotation": AssetType.EQUITY_ETF,
                  "defensive": AssetType.BOND_ETF}[sleeve]
        symbols = sorted(symbol for symbol, security in first.securities.items()
                         if security.asset_type == wanted)
        if not symbols:
            continue
        allocation = INITIAL_CASH * budget / len(symbols)
        for symbol in symbols:
            history = first.known_history(symbol)
            if not history:
                continue
            bar = history[-1]
            price = bar.adjusted_close if bar.adjusted_close is not None else bar.close
            if price is None or price <= 0:
                continue
            quantity = int(allocation // (price * (1 + fees.slippage_bps / 10000)))
            if quantity <= 0:
                continue
            cost = quantity * price * (1 + fees.slippage_bps / 10000)
            commission = max(cost * fees.commission_rate, fees.minimum_commission)
            cash -= cost + commission
            holdings[symbol] = quantity
    for snapshot in snapshots:
        nav = cash
        for symbol, quantity in holdings.items():
            history = snapshot.known_history(symbol)
            if not history:
                continue
            bar = history[-1]
            price = bar.adjusted_close if bar.adjusted_close is not None else bar.close
            nav += quantity * (price if price is not None else 0.0)
        navs.append(nav)
    return navs, len(holdings)


def benchmark(snapshots, budgets) -> dict:
    navs, symbols_held = buy_and_hold(snapshots, budgets)
    return {"sessions": len(navs), "final_nav": round(navs[-1], 2),
            "total_return": round(navs[-1] / navs[0] - 1, 6),
            "max_drawdown": round(max_drawdown_of(navs), 6),
            "annualized_volatility": round(annualized_volatility(navs), 6),
            "annualized_return_entry_costs_only": round(annualized_return_net(navs), 6),
            "sharpe_zero_rf": round(sharpe_zero_rf(navs), 6),
            "symbols_held": symbols_held,
            "note": "equal-weight buy-and-hold of the same candidate universe per sleeve; entry costs once"}


def risk_matched_path(static_navs, hybrid_navs) -> tuple[list[float], float]:
    """Scale a static NAV path by one exposure factor to match realised vol.

    Scaling returns linearly makes the matched leg's standard deviation exactly
    ``scale * sigma_static``; choosing ``scale = sigma_hybrid / sigma_static``
    therefore equalises realised risk without changing the static selection.
    """
    static_vol = annualized_volatility(static_navs)
    hybrid_vol = annualized_volatility(hybrid_navs)
    if len(static_navs) < 3 or static_vol <= 0 or hybrid_vol <= 0:
        raise ValueError("both legs need non-zero realised volatility to match")
    scale = hybrid_vol / static_vol
    matched_navs = [INITIAL_CASH]
    for change in daily_returns(static_navs):
        matched_navs.append(matched_navs[-1] * (1 + scale * change))
    return matched_navs, scale


def risk_matched_static(snapshots, budgets, hybrid_navs) -> dict:
    """§10.2 #4: a static portfolio scaled to the hybrid's realised volatility.

    One exposure factor on the same buy-and-hold path removes the trivial "it
    only held less equity" explanation: both legs then carry the same realised
    risk. The residual is costless cash (scale < 1) or costless leverage
    (scale > 1); the cash rate and financing cost are declared, not hidden.
    """
    static_navs, symbols_held = buy_and_hold(snapshots, budgets)
    static_returns = daily_returns(static_navs)
    static_vol = annualized_volatility(static_navs)
    hybrid_vol = annualized_volatility(hybrid_navs)
    base = {
        "method": "one exposure scale applied to the same-candidate buy-and-hold path",
        "risk_measure": "annualised standard deviation of daily NAV returns, 252 sessions",
        "risk_free_rate": "zero (explicitly declared, §10.3)",
        "financing_assumption": "cash residual and leverage are costless; no margin interest modelled",
        "symbols_held": symbols_held,
        "hybrid_annualized_volatility": round(hybrid_vol, 6),
        "static_annualized_volatility": round(static_vol, 6),
        "hybrid_total_return": round(hybrid_navs[-1] / hybrid_navs[0] - 1, 6),
    }
    if len(static_returns) < 2 or static_vol <= 0 or hybrid_vol <= 0:
        return {**base, "status": "not_comparable", "exposure_scale": None,
                "reason": "one leg has no realised volatility (all-cash run or degenerate path)"}
    matched_navs, scale = risk_matched_path(static_navs, hybrid_navs)
    return {**base,
            "status": "matched",
            "exposure_scale": round(scale, 6),
            "exposure_interpretation": "costless leverage" if scale > 1 else "costless cash residual",
            "matched_annualized_volatility": round(annualized_volatility(matched_navs), 6),
            "matched_total_return": round(matched_navs[-1] / matched_navs[0] - 1, 6),
            "matched_max_drawdown": round(max_drawdown_of(matched_navs), 6),
            "matched_sharpe_zero_rf": round(sharpe_zero_rf(matched_navs), 6),
            "note": "both legs carry the same realised volatility, so a return difference is not explained by holding less equity"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--series", type=Path, required=True, help="快照序列目录")
    parser.add_argument("--out", type=Path, default=PROJECT / "reports/full-validation", help="报告输出目录")
    parser.add_argument("--relax-gates", action="store_true",
                        help="放开三门做机制检查（记录在案；不加则引擎按证据原状全现金）")
    parser.add_argument("--symbols", default=None,
                        help="逗号分隔的证券代码，只回放该序列声明的这些符号（子集，报告登记）")
    parser.add_argument("--symbol-limit", type=int, default=None,
                        help="按代码排序只回放该序列声明的前 N 只（子集，报告登记）")
    parser.add_argument("--cap-buffer", type=float, default=0.98,
                        help="目标权重占 cap 的比例 (0,1]；正式默认 0.98 给 T+1 价格漂移留 2%% headroom，显式 1.0 复现历史行为")
    args = parser.parse_args(argv)
    if not 0 < args.cap_buffer <= 1:
        parser.error("--cap-buffer must be in (0, 1]")
    base_risk = RiskConfig(industry_cap_enabled=False, cap_buffer=args.cap_buffer)

    series_dir = args.series.resolve()
    index = json.loads((series_dir / "series.json").read_text(encoding="utf-8"))
    days = [date.fromisoformat(item["trade_date"]) for item in index["sessions"]]
    relaxed = args.relax_gates
    scope_symbols = (tuple(sorted({item.strip() for item in args.symbols.split(",") if item.strip()}))
                     if args.symbols else None)
    scope = series_scope(index, scope_symbols, args.symbol_limit)
    print("series:", index["series_id"], "| sessions:", len(days), "| symbols:",
          scope["loaded_symbols"], "/", scope["declared_symbols"], "| scope:", scope["mode"],
          "| gates:", "relaxed" if relaxed else "as evidence leaves them", flush=True)

    snapshots = load_series(series_dir, relaxed, symbols=scope_symbols,
                            symbol_limit=args.symbol_limit)

    def scoped_slice(start=None, end=None):
        return slice_snapshots(snapshots, start, end)
    runs = {}
    hybrid_navs = [INITIAL_CASH]
    hybrid_result = None
    returns_by_run: dict[str, list[float]] = {}
    drawdown_by_run: dict[str, list[bool]] = {}
    for name, budgets in ABLATIONS.items():
        result = engine_run(snapshots, budgets, 5.0, risk_config=base_risk)
        navs = [item["nav"] for item in result["equity"]]
        returns_by_run[name] = daily_returns(navs)
        drawdown_by_run[name] = drawdown_flags(navs)
        if name == "hybrid_full":
            hybrid_navs = navs
            hybrid_result = result
        runs[name] = {**summarize(result), **reconcile(result), "budgets": budgets}
        print("ablation", name, "->", runs[name]["final_nav"], flush=True)
    sensitivity = {}
    for slippage in SLIPPAGE_STEPS:
        result = engine_run(snapshots, BUDGETS, slippage, risk_config=base_risk)
        sensitivity[f"{slippage:g}bps"] = {**summarize(result), **reconcile(result)}
        print("slippage", slippage, "->", sensitivity[f"{slippage:g}bps"]["final_nav"], flush=True)

    # §10.3: report the whole stress grid, never just its best cell.
    base_fees = FeeConfig()
    commission = {}
    for multiplier in COMMISSION_MULTIPLIERS:
        fees = replace(base_fees, commission_rate=base_fees.commission_rate * multiplier,
                       slippage_bps=5.0)
        result = engine_run(snapshots, BUDGETS, 5.0, fee_config=fees, risk_config=base_risk)
        commission[f"{multiplier:g}x"] = {
            **summarize(result), **reconcile(result),
            "commission_rate": fees.commission_rate,
            "minimum_commission": fees.minimum_commission,
        }
        print("commission", f"{multiplier:g}x", "->", commission[f"{multiplier:g}x"]["final_nav"], flush=True)

    budget_neighbourhood = {}
    for label, budgets in BUDGET_NEIGHBORHOOD.items():
        result = engine_run(snapshots, budgets, 5.0, risk_config=base_risk)
        budget_neighbourhood[label] = {**summarize(result), **reconcile(result), "budgets": budgets}
        print("budget", label, "->", budget_neighbourhood[label]["final_nav"], flush=True)

    volatility_neighbourhood = {}
    for target in VOL_TARGET_NEIGHBORHOOD:
        risk = replace(base_risk, target_annual_vol=target)
        result = engine_run(snapshots, BUDGETS, 5.0, risk_config=risk)
        volatility_neighbourhood[f"{target:g}"] = {
            **summarize(result), **reconcile(result), "target_annual_vol": target}
        print("vol target", target, "->", volatility_neighbourhood[f"{target:g}"]["final_nav"], flush=True)

    # A flat neighbourhood is not robustness evidence: if the volatility cap
    # never binds in this window (or the run is all cash), the three targets
    # replay into byte-identical results.
    vol_comparison_keys = ("total_return", "max_drawdown", "annualized_volatility", "orders", "fills")
    vol_signatures = {tuple(cell[key] for key in vol_comparison_keys)
                      for cell in volatility_neighbourhood.values()}
    vol_assessment = {
        "status": "indistinguishable_in_this_window" if len(vol_signatures) == 1 else "differentiated",
        "comparison_keys": list(vol_comparison_keys),
        "interpretation": "Identical cells mean the volatility cap never changed a decision in this "
                          "window (or the run held all cash); they are not proof of parameter robustness.",
    }

    phases = {}
    if len(days) >= 6:
        size = len(days) // 3
        for phase_number in range(3):
            start = days[phase_number * size]
            end = days[(phase_number + 1) * size - 1] if phase_number < 2 else days[-1]
            part = scoped_slice(start, end)
            if len(part) < 2:
                continue
            result = engine_run(part, BUDGETS, 5.0, risk_config=base_risk)
            label = f"phase_{phase_number + 1}"
            phases[label] = {"from": start.isoformat(), "to": end.isoformat(),
                             **summarize(result), **reconcile(result)}
            print("phase", phase_number + 1, "->", phases[label]["final_nav"], flush=True)

    execution_delay = {}
    for value in (0, 1):
        result = engine_run(snapshots, BUDGETS, 5.0, risk_config=base_risk,
                            execution_delay_sessions=value)
        fills = result["fills"]
        execution_delay[f"extra_delay_{value}"] = {
            **summarize(result), **reconcile(result),
            "extra_execution_delay_sessions": value,
            "first_fill_trade_date": fills[0]["trade_date"] if fills else None,
            "last_fill_trade_date": fills[-1]["trade_date"] if fills else None,
            "rejection_reasons": dict(sorted(Counter(
                event["reason"] for event in result["execution_events"]
                if event["status"] == "rejected").items())),
            "note": (
                "orders keep decision-date quantities but are attempted one session later; "
                "settled quantities and tradability may have changed by then, so rejections and "
                "actual limit violations are reported rather than netted out; orders planned in "
                "the final sessions may never be attempted"
                if value else
                "orders are attempted at the next session's open, the engine's plain T+1 replay"),
        }
        print("execution delay", value, "->", execution_delay[f"extra_delay_{value}"]["final_nav"], flush=True)

    plain_first = execution_delay["extra_delay_0"]["first_fill_trade_date"]
    delayed_first = execution_delay["extra_delay_1"]["first_fill_trade_date"]
    delay_timing_check = (
        "not_comparable" if not (plain_first and delayed_first) else
        "shifted_later" if delayed_first > plain_first else "not_shifted")

    split = {}
    if len(days) >= 10:
        train_end = days[int(len(days) * 0.6) - 1]
        oos_start = days[int(len(days) * 0.8)]
        for name, (start, end) in {"full": (None, None),
                                   "train_60": (None, train_end),
                                   "sealed_oos_20": (oos_start, None)}.items():
            part = scoped_slice(start, end)
            if len(part) < 2:
                split[name] = {"sessions": len(part), "note": "too few sessions to replay"}
                continue
            result = engine_run(part, BUDGETS, 5.0, risk_config=base_risk)
            split[name] = {**summarize(result), **reconcile(result), "budgets": BUDGETS}
            print("split", name, "->", split[name]["final_nav"], flush=True)

    # §10.2 attribution: correlation and drawdown overlap are diagnostics on
    # independent runs, never a substitute for the shared-account result.
    window = min(10, len(days) - 1)
    hybrid_returns = returns_by_run.get("hybrid_full", [])
    hybrid_flags = drawdown_by_run.get("hybrid_full", [])
    per_module = {}
    for name in ABLATIONS:
        if name == "hybrid_full":
            continue
        module_returns = returns_by_run[name]
        full_corr = correlation(module_returns, hybrid_returns)
        rolling_corr = (correlation(module_returns[-window:], hybrid_returns[-window:])
                        if window >= 2 else None)
        compared = min(len(drawdown_by_run[name]), len(hybrid_flags))
        overlap = (sum(1 for index in range(compared)
                       if drawdown_by_run[name][index] and hybrid_flags[index]) / compared
                   if compared else 0.0)
        per_module[name] = {
            "full_sample_correlation_with_hybrid": round(full_corr, 6) if full_corr is not None else None,
            "rolling_window_sessions": window,
            "last_window_correlation_with_hybrid": round(rolling_corr, 6) if rolling_corr is not None else None,
            "drawdown_overlap_ratio": round(overlap, 6),
        }

    # §10.3: the split is a time slice of one written series, not a genuinely
    # sealed independent dataset. Record the 15-20% drawdown target verdict
    # without claiming the window is long enough to substantiate it.
    oos_drawdown = split.get("sealed_oos_20", {}).get("max_drawdown")
    if oos_drawdown is None:
        target_status = "not_evaluable"
    elif oos_drawdown > 0.20:
        target_status = "not_met"
    elif oos_drawdown >= 0.15:
        target_status = "within_target"
    else:
        target_status = "below_target"

    report = {
        "generated_at": datetime.now().isoformat(),
        "series": {"id": index["series_id"], "path": str(series_dir),
                   "sessions": len(days), "symbols": scope["loaded_symbols"],
                   "declared_symbols": scope["declared_symbols"],
                   "first_session": days[0].isoformat(), "last_session": days[-1].isoformat(),
                   "self_check": index["self_check"]},
        "universe_scope": scope,
        "gates": "relaxed_for_mechanics_check" if relaxed else "as_evidence_leaves_them",
        "cap_buffer": {
            "value": args.cap_buffer,
            "meaning": "target weight = cap * value; 1.0 is the historical behaviour, "
                       "<1.0 leaves headroom for T+1 price drift",
            "applied_to_all_runs": True,
        },
        "industry_neutralization": {
            "status": "not_performed",
            "decision": "D5",
            "industry_cap_enabled": False,
            "reason": "no verified historical industry classification source",
        },
        "relaxation_scope": (["listing dates from official exchange lists and the provider security-basic snapshot",
                              "factor values from the sampled-verified provider snapshot",
                              "industry exposure as a single declared unclassified bucket for statistics only"]
                             if relaxed else []),
        "caveats": [
            "Not evidence of strategy effectiveness: no industry neutralisation was performed "
            "(D5, industry cap explicitly disabled), ETF tracking indices are name-derived, "
            "the universe is a fetched subset, and factor versions are sampled-verified only.",
            "The benchmark shares the universe and budgets but not the strategy logic.",
            "Volatility and Sharpe declare a zero risk-free rate; the risk-matched static portfolio "
            "assumes costless cash/leverage and no margin interest (§10.3).",
            "Annualised return, volatility, Sharpe and Calmar use 252 sessions; on a short replay window "
            "annualisation is a stated convention, not an extrapolatable performance claim.",
            "The whole pressure-scenario grid is reported and none of its cells is selected as a headline; "
            "one extra execution session keeps decision-date quantities and may leave final-session orders unattempted.",
            "Identical volatility-target cells mean the cap never bound in this window (or the run was all cash); "
            "they are not evidence of parameter robustness.",
            "The one-extra-session replay fixes order quantities at the decision close while prices, tradability "
            "and settled quantities move; resulting rejected orders and actual security-cap breaches are "
            "reported by reason and by constraint, not netted out.",
            "The three market phases are equal-length chronological slices of one short written series with no "
            "externally verified regime labels; they are diagnostics, not independent market regimes.",
            "The written series declares only a candidate subset of the registered datasets; even a replay "
            "of every symbol it declares is not a full registered-universe result.",
        ],
        "ablations": runs,
        "strategy_gate_diagnostics": gate_diagnostics(hybrid_result) if hybrid_result else {},
        "tradability_evidence": {
            "reasons": index.get("tradability_reasons", {}),
            "reason_classes": index.get("tradability_reason_classes", {}),
            "post_holiday_limits_completed_in_product": index.get("post_holiday_limits_completed_in_product", 0),
            "post_holiday_limits_applied_in_series": index.get("post_holiday_limits_applied_in_series", 0),
        },
        "slippage_sensitivity": sensitivity,
        "pressure_scenarios": {
            "status": "all_reported",
            "selection": "none; every scenario is reported and none is selected as the headline",
            "commission_sensitivity": commission,
            "parameter_neighborhood": {
                "budgets": budget_neighbourhood,
                "target_annual_vol": volatility_neighbourhood,
            },
            "vol_target_assessment": vol_assessment,
            "market_phases": {
                "segments": 3,
                "detail": phases,
                "note": "Equal-length chronological slices of the same short written series, with no "
                        "externally verified regime labels; diagnostics, not independent market regimes.",
            },
            "execution_delay": execution_delay,
            "execution_delay_timing_check": delay_timing_check,
            "note": "§10.3 asks for commission sensitivity, 5/10/20bp slippage, one extra execution "
                    "session, parameter neighbourhood and different market phases to be reported together.",
        },
        "time_split": split,
        "time_split_methodology": {
            "status": "time_slice_of_one_written_series",
            "sealed_oos_is_independent_dataset": False,
            "parameter_selection_window_used": False,
            "carry_in_holdings_at_split": False,
            "note": "Each segment replays a slice of the same written series from a fresh initial cash balance; "
                    "it is a diagnostic, not a sealed independent dataset, and no parameter was selected on the "
                    "development slice. The split boundary carries no holdings into the test segment.",
            "drawdown_research_target": {
                "lower": 0.15, "upper": 0.20,
                "observed_sealed_oos_max_drawdown": oos_drawdown,
                "status": target_status,
                "note": "A short replay cannot substantiate a 15-20% drawdown target; the verdict is recorded, not claimed.",
            },
        },
        "module_attribution": {
            "status": "diagnostic_only",
            "method": "daily NAV returns of each independent run against the shared-risk hybrid run",
            "per_module": per_module,
            "note": "Independent-run returns must not be weighted and summed into a shared-account result; "
                    "per-strategy virtual-account contribution attribution is not implemented.",
        },
        "benchmark": benchmark(snapshots, BUDGETS),
        "risk_matched_static": risk_matched_static(snapshots, BUDGETS, hybrid_navs),
    }
    if scope["is_symbol_subset"]:
        report["caveats"].append(
            f"Only {scope['loaded_symbols']} of {scope['declared_symbols']} symbols declared by the "
            "written series were replayed; the result is a symbol subset, not a full-universe result, "
            "and must not be compared with an all-symbol replay as if they shared a candidate pool.")
    args.out.mkdir(parents=True, exist_ok=True)
    destination = args.out / f"{index['series_id']}.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nreport:", destination)
    print(json.dumps({"benchmark": report["benchmark"],
                      "hybrid_full": {k: report["ablations"]["hybrid_full"][k]
                                      for k in ("final_nav", "total_return", "max_drawdown", "fees_paid")},
                      "gates": report["gates"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
