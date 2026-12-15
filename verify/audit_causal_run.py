"""Independently reconstruct cash, shares, receivables and NAV from saved logs."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from dividends import reviewed_rows, verify_pdf

D = lambda value: Decimal(str(value))
money = lambda value: value.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def audit(root, folder):
    root, folder = root.resolve(), folder.resolve()
    if not folder.is_relative_to(root / "reports"):
        raise ValueError("Run must belong to this project's reports")
    manifest = read(folder / "manifest.json")
    for entry in manifest["outputs"]:
        path = (folder / entry["path"]).resolve()
        if not path.is_relative_to(folder) or sha(path) != entry["sha256"]:
            raise ValueError("Output file hash/path mismatch")
    for entry in manifest["code"]:
        path = (folder / entry["snapshot"]).resolve()
        if not path.is_relative_to(folder) or sha(path) != entry["sha256"]:
            raise ValueError("Code snapshot hash/path mismatch")
    inputs = read(folder / "inputs.json")
    import pyarrow as pa
    import pyarrow.parquet as pq
    for entry in inputs["files"]:
        path = Path(entry["path"]).resolve()
        if not path.is_relative_to(root) or sha(path) != entry["sha256"] or pq.ParquetFile(path).metadata.num_rows != entry["rows"]:
            raise ValueError("Source file hash/path/row mismatch")
    config = read(folder / "config.json")
    notices = defaultdict(list)
    if config.get("action_file"):
        raw = (folder / "dividends.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != config["action_file_sha256"]:
            raise ValueError("Dividend input hash mismatch")
        for item in reviewed_rows(raw):
            verify_pdf(item, (root / "data/cninfo" / (item["sha256"] + ".pdf")).read_bytes())
            notices[item["ex_date"]].append(item)
    # Compare fresh saved marks to independently read source closes, as well
    # as reconstructing journal arithmetic. No generated mark is self-proof.
    needed, source_closes = set(), {}
    for factor in config["factors"]:
        for row in read(folder / f"{factor}_equity.json"):
            needed.update((row["date"], code) for code in row["holdings"] if code not in row["stale_codes"])
    needed_codes = {code for _, code in needed}
    import pyarrow.compute as pc
    for entry in inputs["files"]:
        table = pq.ParquetFile(entry["path"]).read(columns=["code", "date", "close"])
        table = table.filter(pc.is_in(table["code"], value_set=pa.array(sorted(needed_codes), type=table["code"].type)))
        for item in table.to_pylist():
            key = str(item["date"]), item["code"]
            if key in needed:
                source_closes[key] = D(item["close"])
    results = {}
    for factor in config["factors"]:
        orders = {row["id"]: row for row in read(folder / f"{factor}_orders.json")}
        fills_by_day, events_by_day = defaultdict(list), defaultdict(list)
        for row in read(folder / f"{factor}_fills.json"):
            fills_by_day[row["date"]].append(row)
        for row in read(folder / f"{factor}_events.json"):
            events_by_day[row["date"]].append(row)
        cash, receivables, peak, quantities, filled = D(config["capital"]), D(0), D(config["capital"]), {}, defaultdict(int)
        equity = read(folder / f"{factor}_equity.json")
        days = {row["date"] for row in equity}
        if (set(fills_by_day) | set(events_by_day)) - days:
            raise ValueError("Journal outside equity dates")
        due, paid, count_paid = [], D(0), 0
        last = None
        for row in equity:
            day = row["date"]
            if last is not None and day <= last:
                raise ValueError("Equity dates are not strictly ascending")
            expected = []
            for notice in notices[day]:
                code = notice["code"]
                if last is not None and last != notice["record_date"]:
                    raise ValueError("Record date mismatch")
                shares = quantities.get(code, 0)
                if shares:
                    amount = money(shares * D(notice["cash_per_share"]))
                    expected.append((code, shares, amount))
                    due.append((notice["pay_date"], code, amount))
                    receivables += amount
            actual_actions = [(e["code"], e["shares"], D(e["receivable"])) for e in events_by_day[day]
                              if e["reason"] == "explicit_action"]
            if sorted(actual_actions) != sorted(expected):
                raise ValueError("Dividend entitlement disagrees with record-date shares and notice")
            last = day
            for fill in fills_by_day[day]:
                order = orders[fill["order_id"]]
                if not order["decision_date"] < day or fill["side"] != order["side"] or fill["code"] != order["code"]:
                    raise ValueError("Fill does not follow its saved order")
                count = fill["shares"]
                if type(count) is not int or count <= 0:
                    raise ValueError("Invalid fill quantity")
                filled[order["id"]] += count
                if filled[order["id"]] > order["shares"]:
                    raise ValueError("Filled shares exceed the fixed order")
                notional = money(D(fill["price"]) * count)
                fees = config["fees"]
                charge = money(max(D(fees["minimum"]), notional * D(fees["commission"]))
                               + (notional * D(fees["sell_tax"]) if fill["side"] == "sell" else D(0)))
                if notional != D(fill["notional"]) or charge != D(fill["fee"]):
                    raise ValueError("Notional or fee arithmetic mismatch")
                direction = 1 if fill["side"] == "buy" else -1
                code = fill["code"]
                quantities[code] = quantities.get(code, 0) + direction * count
                cash -= direction * notional + charge
                if cash < 0 or quantities[code] < 0 or cash != D(fill["cash_after"]):
                    raise ValueError("Cash/quantity reconstruction failed")
            payments = [(code, amount) for date, code, amount in due if date <= day]
            due = [item for item in due if item[0] > day]
            journal = [(e["code"], D(e["amount"])) for e in events_by_day[day] if e["reason"] == "dividend_paid"]
            if sorted(journal) != sorted(payments):
                raise ValueError("Dividend payments disagree with notice dates or amounts")
            for _, amount in payments:
                cash += amount
                paid += amount
                count_paid += 1
                receivables -= amount
            actual = {code: count for code, count in quantities.items() if count}
            if actual != {code: p["shares"] for code, p in row["holdings"].items()}:
                raise ValueError("Saved closing quantities disagree with the fill journal")
            value = sum((D(p["mark"]) * p["shares"] for p in row["holdings"].values()), D(0))
            for code, position in row["holdings"].items():
                if code not in row["stale_codes"] and D(position["mark"]) != source_closes.get((day, code)):
                    raise ValueError("Fresh mark does not match independently read source close")
            nav = cash + receivables + value
            peak = max(peak, nav)
            if cash != D(row["cash"]) or receivables != D(row["receivables"]) or nav != D(row["nav"]):
                raise ValueError("Closing cash/receivables/NAV mismatch")
            if abs(float(nav / peak - 1) - row["drawdown"]) > 1e-12:
                raise ValueError("Drawdown does not use the reconciled NAV and initial capital")
        results[factor] = {"sessions_reconciled": len(equity), "orders": len(orders), "fills": sum(len(rows) for rows in fills_by_day.values()),
                           "gross_dividends_paid": str(paid), "dividend_payments_reconciled": count_paid,
                           "closing_cash": str(cash), "cash_shares_receivables_NAV_exact": True, "fresh_marks_match_source_closes": True}
    return {"evaluated_at": datetime.now(timezone.utc).isoformat(), "run_manifest": str(folder / "manifest.json"),
            "run_manifest_sha256": sha(folder / "manifest.json"), "audit_code_sha256": sha(Path(__file__)), "hashes_and_input_rows_verified": True,
            "account_checks_pass": True, "backtest_ready": False, "investment_evidence_verified": False, "factors": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.root, args.run)
    output = args.root / "reports/causal_validation" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=False)
    (output / "audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"audit": str(output / "audit.json"), "account_checks_pass": True, "factors": result["factors"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
