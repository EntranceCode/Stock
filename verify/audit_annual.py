"""Reconcile annual development journals against independent original quotes and notices."""
import argparse
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path

import pyarrow.parquet as pq

# Frozen development years. Identifiers are selected at the first close of each
# year. These are regression fixtures, never a source of forward trading signals.
SELECTION = {
    "2023": "600269 600635 601188 002428 002540 002743 300157 300238 300302 300310",
    "2024": "600308 600866 603508 002213 002258 002418 002752 300120 300208 300259",
    "2025": "600182 600774 601996 000900 000931 002111 002440 002620 002686 300055",
}
PARTITIONS = {
    "2023": "9391a3fc6f12e48e6d51f3c571fccc2cdd6f4ab725f1083bea253579daef2a55",
    "2024": "a1043e39e73257e15fe6a89de0a1cc7ff2c16d55989bf16938a65ee1bfd19bb9",
    "2025": "78c8bbc5cae45d2fbaffacf5889f5d0814efa9435f0402001d03c3f14632bd9e",
}
SINA = {
    "510050": "de42a4d224c4cc59b831eb0643f25cc092798734b498be7e561fc6b91980f061",
    "510300": "8e98de4b5840922ee4a910ca6d1d132887f6fa0805935006ed830889b1116382",
    "510500": "e1915cf5b3aff3d9e432243ecc7d73b2b1727c8018fc7f9acc29032d1ee3c2cb",
    "512100": "414a44de51c37485df5d024a0bb759748a846ac8e11d5f82892b281b76e634d5",
}
CALENDAR = "0c0c34ac228a14785ef00f1be96444f54f4071c95707374256930e59c8e424ab"
GROUPS = ("stocks_cash", "mixed", "dynamic", *("hold_" + code for code in SINA))
CAPITAL = Decimal("20000")


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def money(value):
    return value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def fingerprint(items):
    return sha256("\n".join(items).encode()).hexdigest()


def checked_outputs(run):
    """Use only hashed relative inventory members. Never trust paths from a report."""
    run = run.resolve()
    hashes = json.loads((run / "manifest.json").read_bytes())["outputs"]
    required = {"summary.json", "config.json", "inputs.json"}
    required.update(f"{y}/{kind}.json" for y in SELECTION for kind in ("signals", "risk", "actions"))
    required.update(f"{y}/{g}_{k}.json" for y in SELECTION for g in GROUPS
                    for k in ("equity", "orders", "fills", "decisions", "events", "pending"))
    require(hashes.keys() == required, "Incomplete output inventory")
    reports = {}
    for name, expected in hashes.items():
        path = (run / name).resolve()
        require(path.is_relative_to(run) and path.relative_to(run).as_posix() == name, "Invalid output path")
        body = path.read_bytes()
        require(sha256(body).hexdigest() == expected, "Changed run output: " + name)
        if name == "summary.json" or name.endswith(("/signals.json", "_orders.json", "_equity.json", "_fills.json")):
            reports[name] = json.loads(body)
    return reports


def quotes(lab, year, days, stocks, closes):
    prices = {}
    files = list((lab / f"data/raw/year={year}").glob("part-*.parquet"))
    require(fingerprint(sorted(sha256(p.read_bytes()).hexdigest() for p in files)) == PARTITIONS[year],
            "Stock partitions differ from reviewed inputs")
    for file in files:
        frame = pq.ParquetFile(file).read(columns=["date", "code", "open", "close"]).to_pandas()
        for row in frame.loc[frame.code.isin(stocks)].itertuples():
            prices[str(row.date), row.code] = Decimal(str(row.open)), Decimal(str(row.close))
    for code, expected in SINA.items():
        body = (lab / "data/etf_2024/cfe09f08c82e" / (code + ".sina")).read_bytes()
        require(sha256(body).hexdigest() == expected, "Changed ETF quotes")
        for row in json.loads(body):
            closes[row["day"], "sh." + code] = Decimal(row["close"])
            if row["day"].startswith(year + "-"):
                prices[row["day"], "sh." + code] = Decimal(row["open"]), Decimal(row["close"])
    symbols = stocks | {"sh." + code for code in SINA}
    require(prices.keys() == {(day, c) for c in symbols for day in days}, "Missing or unexpected quote")
    return prices


def dividends(notices, days):
    result, seen = defaultdict(list), set()
    previous = dict(zip(days[1:], days))
    for row in notices:
        ex, code, pay = row["ex_date"], row["code"], row["pay_date"]
        if ex[:4] != days[0][:4]:
            continue
        require((code, ex) not in seen and previous.get(ex) == row["record_date"] and pay in days and ex <= pay,
                "Dividend date or identity mismatch")
        seen.add((code, ex))
        result[ex].append((code, pay, Decimal(row["cash_per_share"])))
    return result


def check_signals(year, signals, sessions, closes, notices):
    """Rebuild each 60-session return from endpoint prices and ex-day reinvestments."""
    require(sessions == sorted(set(sessions)), "Unordered or duplicate sessions")
    first = {}
    for index, day in enumerate(sessions):
        if day.startswith(year + "-"):
            first.setdefault(day[:7], index)
    require(set(first) == {f"{year}-{m:02d}" for m in range(1, 13)}
            and set(signals) == {sessions[i] for i in first.values()}, "Monthly signal dates mismatch")
    codes = sorted("sh." + code for code in SINA)
    cash = {}
    for row in notices:
        code, ex = row["code"], row["ex_date"]
        if code in codes:
            require((ex, code) not in cash and row["available_on"] <= ex, "Invalid ETF distribution")
            cash[ex, code] = Decimal(row["cash_per_share"])
    for i in first.values():
        day = sessions[i]
        entry = signals[day]
        require(i >= 60 and set(entry) == {"chosen", "scores"} and set(entry["scores"]) == set(codes),
                "Missing warm-up or unexpected signal fields on " + day)
        window = sessions[i - 60:i + 1]
        scores = {}
        for code in codes:
            require(all((d, code) in closes and closes[d, code].is_finite() and closes[d, code] > 0
                        for d in window), "Missing or invalid close for " + code)
            # A buyer at the starting close misses that day's distribution.
            units = Decimal(1)
            for d in window[1:]:
                if (d, code) in cash:
                    units *= 1 + cash[d, code] / closes[d, code]
            scores[code] = units * closes[day, code] / closes[window[0], code] - 1
            reported = Decimal(entry["scores"][code])
            require(reported.is_finite() and abs(scores[code] - reported) <= Decimal("1e-22"),
                    f"ETF score mismatch on {day} for {code}")
        winner = max(codes, key=scores.get)
        require(entry["chosen"] == (winner if scores[winner] > 0 else None),
                "ETF selection mismatch on " + day)


def audit_group(name, days, prices, distributions, stocks, orders, fills, equity, stats):
    require([r["date"] for r in equity] == days, "Session mismatch")
    ordered = {r["id"]: r for r in orders}
    require(len(ordered) == len(orders), "Duplicate order")
    for order in orders:
        require(order["decision_date"] in days and type(order["shares"]) is int and order["shares"] > 0
                and order["shares"] % 100 == 0 and order["side"] in ("buy", "sell"), "Invalid order")
    by_day, seen = defaultdict(list), set()
    for f in fills:
        key = f["order_id"]
        require(f["date"] in days and key in ordered and key not in seen, "Invalid or duplicate fill")
        seen.add(key)
        by_day[f["date"]].append(f)
    # Each stock has a 5% budget at the first close. The fixed samples are all
    # tradable at the next open, and zero-lot allocations remain in cash.
    expected = {c: int(CAPITAL / 20 / prices[days[0], c][1] / 100) * 100 for c in stocks}
    expected = {c: q for c, q in expected.items() if q}
    holdings, due = {}, defaultdict(Decimal)
    fund_flow, fund_fees, fund_div = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    cash = peak = CAPITAL
    owed = paid = fees = worst = Decimal(0)
    for i, row in enumerate(equity):
        day = row["date"]
        settled = dict(holdings)
        for code, pay, gross in distributions.get(day, ()):
            amount = money(holdings.get(code, 0) * gross)
            if code not in stocks:
                fund_div[code] += amount
            due[pay] += amount
            owed += amount
        for f in by_day[day]:
            order = ordered[f["order_id"]]
            code, qty, buy = f["code"], f["shares"], f["side"] == "buy"
            require(order["decision_date"] < day and (not buy or order["decision_date"] == days[i - 1])
                    and order["code"] == code and order["side"] == f["side"]
                    and type(qty) is int and 0 < qty <= order["shares"] and qty % 100 == 0,
                    "Fill chronology or quantity mismatch")
            require(code in stocks or (name != "stocks_cash" and
                    (not name.startswith("hold_") or (code == "sh." + name[5:] and i == 1 and buy))),
                    "Unexpected fund transaction")
            if not buy:
                require(qty <= settled.get(code, 0), "Sale exceeds settled shares")
                settled[code] -= qty
            price = prices[day, code][0]
            value = money(qty * price)
            require(price > 0 and price == Decimal(f["price"]) and value == Decimal(f["notional"]),
                    "Trade price or notional mismatch")
            charge = money(max(Decimal(5), value * Decimal(".0003")) +
                           (value * Decimal(".0005") if code in stocks and not buy else 0))
            cash += (-value if buy else value) - charge
            if code not in stocks:
                fund_flow[code] += -value if buy else value
                fund_fees[code] += charge
            fees += charge
            holdings[code] = holdings.get(code, 0) + (qty if buy else -qty)
            require(cash >= 0 and Decimal(f["cash_after"]) == cash and Decimal(f["fee"]) == charge,
                    "Fill cash or fee mismatch")
        cash += due[day]
        paid += due[day]
        owed -= due[day]
        holdings = {c: q for c, q in holdings.items() if q}
        require({c: q for c, q in holdings.items() if c in stocks} == (expected if i else {}),
                "Stock sleeve mismatch")
        if name.startswith("hold_") and i:
            fund = "sh." + name[5:]
            require(holdings.get(fund) == int(CAPITAL / 2 / prices[days[0], fund][1] / 100) * 100,
                    "Buy-and-hold sleeve mismatch")
        require(holdings == {c: p["shares"] for c, p in row["holdings"].items()}, "Closing shares mismatch")
        nav = cash + owed
        for c, qty in holdings.items():
            item, price = row["holdings"][c], prices[day, c][1]
            require(price == Decimal(item["mark"]) and price * qty == Decimal(item["value"]), "Mark mismatch")
            nav += price * qty
        peak = max(peak, nav)
        drawdown = nav / peak - 1
        worst = min(worst, drawdown)
        require(not row["stale_codes"] and nav == Decimal(row["nav"]) and cash == Decimal(row["cash"])
                and owed == Decimal(row["receivables"]) and abs(float(drawdown) - row["drawdown"]) < 1e-12,
                "Closing account mismatch")
    require(Decimal(str(stats["closing_nav"])) == nav and Decimal(str(stats["fees"])) == fees
            and stats["fills"] == len(fills) and abs(stats["max_drawdown"] - float(worst)) < 1e-12,
            "Summary mismatch")
    pnl = {}
    for code in sorted({c for d, c in prices if d == days[-1]} - stocks):
        change = fund_flow[code] + holdings.get(code, 0) * prices[days[-1], code][1]
        net = change + fund_div[code] - fund_fees[code]
        pnl[code] = dict(price_pnl=change, fees=fund_fees[code], dividends=fund_div[code], net=net)
    if pnl:
        reported = {c: {k: Decimal(v) for k, v in fields.items()} for c, fields in stats["etf_pnl"].items()}
        require(pnl == reported and sum(fund_fees.values()) == Decimal(stats["etf_fees"])
                and sum(row["net"] for row in pnl.values()) == Decimal(stats["etf_net"]), "ETF attribution mismatch")
    return dict(sessions=len(days), fills=len(fills), closing_nav=str(nav), fees=str(fees), dividends=str(paid))


def audit(run, stock_root, lab_root):
    files = checked_outputs(run)
    summary = files["summary.json"]
    require(summary["schema"] == "stock.annual.v1" and summary["backtest_ready"] is False
            and summary["years"].keys() == SELECTION.keys() and summary["reinitialize_each_year"] is True
            and summary["investment_verdict"] == "not_evaluated" and summary["sealed_sessions"] == 0
            and summary["capital"] == CAPITAL,
            "Invalid research scope")
    calendar = json.loads((stock_root / "data/research/annual/calendar.json").read_bytes())
    all_days = [r["calendar_date"] for r in calendar if r["is_trading_day"] == "1"]
    sessions = [day for day in all_days if day[:4] in SELECTION]
    require(fingerprint(sessions) == CALENDAR, "Unexpected calendar")
    raw = (stock_root / "hybrid_quant/annual_notices.json").read_bytes()
    require(sha256(raw).hexdigest() == "b67f277ab67470e34f0fc529f71d5cea2a05d2ce621020c40a55303ea25fd1d5",
            "Changed distribution catalog")
    years = {}
    months = 0
    for year, selection in SELECTION.items():
        days = [d for d in sessions if d[:4] == year]
        stocks = {("sh." if c[0] == "6" else "sz.") + c for c in selection.split()}
        closes = {}
        prices = quotes(lab_root, year, days, stocks, closes)
        signals = files[f"{year}/signals.json"]
        check_signals(year, signals, all_days, closes, json.loads(raw))
        months += len(signals)
        events = dividends(json.loads(raw), days)
        groups = summary["years"][year]["groups"]
        require(set(groups) == set(GROUPS), "Unexpected comparison groups")
        years[year] = {}
        for name in GROUPS:
            logs = [files[f"{year}/{name}_{kind}.json"] for kind in ("orders", "fills", "equity")]
            years[year][name] = audit_group(name, days, prices, events, stocks, *logs, groups[name])
            base = years[year]["stocks_cash"]
            require(Decimal(years[year][name]["closing_nav"]) - Decimal(base["closing_nav"]) == Decimal(groups[name]["etf_net"])
                    and Decimal(years[year][name]["fees"]) - Decimal(base["fees"]) == Decimal(groups[name]["etf_fees"]),
                    "Unexplained difference from cash control")
        def closing(group):
            return Decimal(years[year][group]["closing_nav"])
        data = summary["years"][year]
        require(data["sessions"] == len(days) and closing("mixed") - closing("stocks_cash") == Decimal(data["rotation_minus_cash"])
                and closing("dynamic") - closing("mixed") == Decimal(data["dynamic_minus_rotation"]),
                "Invalid annual differences")
    return dict(backtest_ready=False, notices_sha256=sha256(raw).hexdigest(), years=years,
                signals=months, scores=months * len(SINA),
                account_days=len(sessions) * len(GROUPS),
                fills=sum(v["fills"] for g in years.values() for v in g.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "stock-root", "lab-root"):
        parser.add_argument("--" + key, type=Path, required=True)
    print(json.dumps(audit(**vars(parser.parse_args())), indent=2))
