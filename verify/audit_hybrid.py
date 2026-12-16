"""Rebuild the four journals from dated holdings, original prices and published distributions."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import argparse
import hashlib
import json
from pathlib import Path
import sys

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
from etf_data import CODES, TERMS


def read(path):
    return json.loads(path.read_bytes())


def check(condition, message):
    if not condition:
        raise ValueError(message)


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def audit(folder, funds, history):
    manifest = read(folder / "manifest.json")
    for filename, digest in manifest["outputs"].items():
        check(Path(filename).name == filename and hashlib.sha256((folder / filename).read_bytes()).hexdigest() == digest,
              "Archived output mismatch")
    cfg, summary = read(folder / "config.json"), read(folder / "summary.json")
    check(summary.get("backtest_ready") is False and summary.get("investment_verdict") == "not_evaluated",
          "Invalid research readiness flags")
    check(hashlib.sha256(history.read_bytes()).hexdigest() == cfg["history_sha256"], "Calendar mismatch")
    days = [d for d in read(history)["sessions"] if d.startswith("2024-")]
    base = ROOT / "reports/causal" / cfg["stock_baseline"]
    check(base.resolve().parent == (ROOT / "reports/causal").resolve()
          and hashlib.sha256((base / "manifest.json").read_bytes()).hexdigest() == cfg["stock_manifest_sha256"],
          "Stock baseline mismatch")
    dividends = defaultdict(list)
    for row in read(base / "dividends.json"):
        pdf = ROOT / "data/cninfo" / (row["sha256"] + ".pdf")
        check(hashlib.sha256(pdf.read_bytes()).hexdigest() == row["sha256"], "Stock notice mismatch")
        dividends[row["ex_date"]].append((row["code"], row["record_date"], row["pay_date"], Decimal(row["cash_per_share"])))
    for name, record, ex, pay, gross, digest in TERMS:
        check(hashlib.sha256((funds / (name+".pdf")).read_bytes()).hexdigest() == digest, "Fund notice mismatch")
        dividends[ex].append(("sh." + name[:6], record, pay, Decimal(gross)))
    prices = {}
    for c in CODES:
        path = funds / (c + ".sina")
        check(hashlib.sha256(path.read_bytes()).hexdigest() == cfg["sources"][path.name]["sha256"], "ETF price source changed")
        for row in read(path):
            prices[row["day"], "sh." + c] = (Decimal(row["open"]), Decimal(row["close"]))
    stocks = set(read(base / "size_decisions.json")[0]["targets"])
    for file in (ROOT / "data/raw/year=2024").glob("part-*.parquet"):
        table = pq.ParquetFile(file).read(columns=["code", "date", "open", "close"]).to_pandas()
        for row in table.loc[table.code.isin(stocks)].itertuples():
            prices[str(row.date), row.code] = (Decimal(str(row.open)), Decimal(str(row.close)))
    result = {}
    for name in ("stocks", "mixed", "etf", "stocks_cash"):
        fills, holdings, due = defaultdict(list), {}, defaultdict(Decimal)
        orders = {r["id"]: r for r in read(folder / f"{name}_orders.json")}
        seen = set()
        for fill in read(folder / f"{name}_fills.json"):
            check(fill["date"] in days and fill["order_id"] not in seen, "Unexpected fill")
            seen.add(fill["order_id"])
            fills[fill["date"]].append(fill)
        cash = peak = Decimal(cfg["capital"])
        owed = fees = paid = worst = Decimal(0)
        equity = read(folder / f"{name}_equity.json")
        check([r["date"] for r in equity] == days, "Missing session")
        previous = None
        for row in equity:
            day = row["date"]
            for code, record, pay, gross in dividends[day]:
                check(record == previous, "Record day mismatch")
                declared = money(holdings.get(code, 0) * gross)
                owed += declared
                due[pay] += declared
            for f in fills[day]:
                code, qty = f["code"], f["shares"]
                order = orders[f["order_id"]]
                check(order["decision_date"] < day and order["code"] == code and order["side"] == f["side"]
                      and 0 < qty <= order["shares"] and qty % 100 == 0, "Order or quantity mismatch")
                price = prices[day, code][0]
                check(price == Decimal(f["price"]), "Trade price disagrees with source")
                value = money(qty * price)
                buy = f["side"] == "buy"
                charge = money(max(Decimal(5), value * Decimal(".0003")) +
                               (value * Decimal(".0005") if code in stocks and not buy else 0))
                fees += charge
                cash += (-value if buy else value) - charge
                holdings[code] = holdings.get(code, 0) + (qty if buy else -qty)
                check(cash >= 0 and holdings[code] >= 0 and Decimal(f["cash_after"]) == cash
                      and Decimal(f["fee"]) == charge, "Fill accounting mismatch")
            cash += due[day]
            paid += due[day]
            owed -= due[day]
            actual = {c: q for c, q in holdings.items() if q}
            check(actual == {c: p["shares"] for c, p in row["holdings"].items()}, "Quantity mismatch")
            for c in actual:
                item = row["holdings"][c]
                check(Decimal(item["mark"]) == prices[day, c][1]
                      and Decimal(item["value"]) == actual[c] * prices[day, c][1], "Closing mark mismatch")
            nav = cash + owed + sum(q * prices[day, c][1] for c, q in actual.items())
            peak = max(nav, peak)
            worst = min(worst, nav / peak - 1)
            check(cash == Decimal(row["cash"]) and owed == Decimal(row["receivables"]) and nav == Decimal(row["nav"])
                  and not row["stale_codes"] and abs(float(nav/peak - 1) - row["drawdown"]) < 1e-12,
                  "Daily account mismatch")
            previous = day
        report = summary["groups"][name]
        check(not report["metrics"]["withheld"] and Decimal(report["closing_nav"]) == nav
              and Decimal(report["fees"]) == fees and abs(report["metrics"]["max_drawdown"] - float(worst)) < 1e-12,
              "Summary mismatch")
        result[name] = dict(days=len(days), closing_nav=str(nav), fees=str(fees), distributions=str(paid))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "funds", "history"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.run, args.funds, args.history)
    print(json.dumps(result, indent=2))
