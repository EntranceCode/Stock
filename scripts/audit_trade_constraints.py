"""Offline, post-session audit. Never writes trading flags or changes admission."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from datetime import date
from hashlib import sha256
from io import StringIO
import json
import math
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit
import zlib

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from hybrid_quant.data_registry import DatasetRegistry
from hybrid_quant.first_bars import load_reviews, overlaps
from hybrid_quant.market_inputs import price_limits
from hybrid_quant.replay import Ledger
from scripts.audit_first_bars import quotes
from scripts.build_daily_bar_enriched import limit_prices, limit_ratio
from scripts import build_daily_window as window

SOURCES = "config/trade-constraint-sources.json"
REPORT = "reports/trade-constraints.json"
MATRIX = "reports/trade-constraints.csv"
CONTROL = ("000514", date(2023, 8, 28))
SIDES = ("buy", "sell")
OHLC = window.OHLC
require = window.require


def venue(code):
    require(len(code) == 6 and code.isdigit() and code.startswith(("00", "60")), "Not a reviewed main board")
    return "sz" if code.startswith("00") else "sh"


def price_pair(row):
    """Cross-check two existing implementations, limited to the reviewed non-ST cohort."""
    code, day = row["symbol"], row["trade_date"]
    base, flag = row["preclose"], row["provider_is_st_reported"]
    if type(flag) is not int or flag != 0 or type(base) not in (float, int) or not math.isfinite(base) or base <= 0:
        return None, None
    levels = limit_prices(base, limit_ratio(code, day, False, "stock"))
    require(levels == price_limits(code, str(day), base, flag), f"Price models disagree: {code} {day}")
    return levels


def opening(status, is_st, opening_price, up, down):
    """Only opening inputs may reach the ledger. No later high, low or close."""
    if type(status) is not int or status not in (0, 1):
        return ("unknown_status",) * 2
    if status == 0:
        return ("halt_reported",) * 2
    if type(is_st) is not int or is_st not in (0, 1):
        return ("unknown_risk_warning",) * 2
    if is_st:
        # Risk-warning status is a research exclusion for buys. No verified sell band here.
        return "ST_buy_excluded", "unknown_ST_band"
    bar = dict(tradestatus=status, is_st=is_st, open=opening_price, limit_up=up, limit_down=down)
    return tuple(Ledger.execution_reason(bar, side, False) or "no_model_block" for side in SIDES)


def day_record(row, previous_close, legacy, volume_difference):
    """Describe the completed session separately from the opening check."""
    code, day = row["symbol"], row["trade_date"]
    status, st = row["provider_trade_status"], row["provider_is_st_reported"]
    up, down = price_pair(row)
    op, high, low, close = (row[k] for k in OHLC)
    require(all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in (op, high, low, close))
            and low <= min(op, close) <= max(op, close) <= high, f"Invalid daily prices: {code} {day}")
    require(row["preclose"] == previous_close and previous_close > 0,
            f"Unexplained reference close: {code} {day}")
    buy, sell = opening(status, st, op, up, down)
    record = dict(symbol=code, trade_date=str(day), provider_status=status, provider_st=st,
                  preclose_check="matched", buy_open=buy, sell_open=sell,
                  buy_fill="unknown", sell_fill="unknown", upper="unknown", lower="unknown",
                  legacy_band="not_available", legacy_open_changed="not_available",
                  legacy_outside="not_available",
                  volume_display="different" if volume_difference else "matched")
    if up is None or type(status) is not int or status != 1:
        return record
    require(low >= down and high <= up, f"Price outside reconstructed band: {code} {day}")
    for side, bound, edge in (("upper", up, high), ("lower", down, low)):
        if edge == bound:
            record[side] = "all_day" if low == high else ("close" if close == bound else "intraday")
        else:
            record[side] = "not_touched"
    if legacy is not None:
        old_up, old_down = legacy
        require(all(math.isfinite(v) and v > 0 for v in legacy) and old_up > old_down,
                f"Invalid historical reference: {code} {day}")
        diffs = [label for label, a, b in (("upper", up, old_up), ("lower", down, old_down))
                 if abs(a - b) > 1e-8]
        require(all(abs(a - b) <= 0.01000001 for a, b in ((old_up, up), (old_down, down))),
                f"Large historical band discrepancy: {code} {day}")
        record["legacy_band"] = "+".join(diffs) or "matched"
        record["legacy_outside"] = "yes" if low < old_down or high > old_up else "no"
        record["legacy_open_changed"] = "yes" if opening(status, st, op, *legacy) != (buy, sell) else "no"
    return record


def public_quotes(root, folder, code, refs, days):
    ticker = venue(code) + code
    first = date(2023, 8, 25) if code == CONTROL[0] else date(2023, 12, 29)
    expected = [d for d in days if d >= first]
    qq, sohu = refs["tencent"], refs["sohu"]
    a, b = urlsplit(qq["url"]), urlsplit(sohu["url"])
    params = parse_qs(b.query)
    require(a.hostname == "web.ifzq.gtimg.cn" and b.hostname == "q.stock.sohu.com"
            and parse_qs(a.query)["param"] == [f"{ticker},day,{first},{days[-1]},200,"]
            and params["code"] == ["cn_" + code] and params["period"] == ["d"]
            and params["start"] == [first.strftime("%Y%m%d")] and params["end"] == [days[-1].strftime("%Y%m%d")],
            f"Unexpected quote request: {code}")
    left, right = [json.loads(window.checked(root, folder / ref["file"], ref["sha256"])) for ref in (qq, sohu)]
    other, = right
    require(left["code"] == other["status"] == 0 and other["code"] == "cn_" + code,
            f"Wrong public quote: {code}")
    q = quotes(left["data"][ticker]["day"], (1, 3, 4, 2, 5), first, days[-1])
    s = quotes(other["hq"], (1, 6, 5, 2, 7), first, days[-1])
    require(list(q) == expected == list(s), f"Missing public sessions: {code}")
    for day in expected:
        require(q[day][0] == s[day][0], f"Public price conflict: {code} {day}")
    return {day: (q[day][0], q[day][1] != s[day][1]) for day in expected}


def legacy_rows(registry, pins, targets):
    """Reconcile earlier same-provider partitions, never follow historical absolute paths."""
    _, manifest = registry._manifest("stock_status_reference")
    result = {}
    for path, digest in pins["partitions"].items():
        entry, = [f for f in manifest["source_partitions"] if f["sha256"] == digest]
        records = window.parquet(window.checked(registry.project_root, path, digest))
        require(len(records) == entry["rows"], f"Partition length changed: {path}")
        for row in records:
            key = (row["code"][3:], row["date"])
            if key in targets:
                require(key not in result and row["code"] == venue(key[0]) + "." + key[0],
                        f"Ambiguous historical partition row: {key}")
                result[key] = row
    require(result.keys() == targets, "Missing historical partition observations")
    return result


def check_legacy(row, raw):
    require(all(row[k] == raw[k] for k in (*OHLC, "preclose"))
            and row["provider_trade_status"] == raw["tradestatus"]
            and row["provider_is_st_reported"] == raw["is_st"],
            f"Provider observations disagree: {row['symbol']} {row['trade_date']}")
    return raw["limit_up"], raw["limit_down"]


def as_csv(rows):
    stream = StringIO()
    writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def audit(root):
    source = window.checked(root, SOURCES, sha256((PROJECT / SOURCES).read_bytes()).hexdigest())
    config = json.loads(source)
    folder = root / config["directory"]
    require(set(config["rules"]) == {"sse2023", "szse2023"}, "Missing rulebook")
    for rule in config["rules"].values():
        window.checked(root, folder / rule["file"], rule["sha256"])
    prior = json.loads((PROJECT / "reports/daily-window-review.json").read_bytes())
    require(config["window_sha256"] == prior["research_window"]["evidence_sha256"],
            "Daily window batch changed")
    pins = json.loads(window.checked(root, window.SOURCES, config["window_sha256"]))
    registry = DatasetRegistry(root / "config/datasets.json", root)
    reviews = load_reviews(registry)
    tables, _, _ = window.inputs(registry, pins, include_controls=True)
    days, repairs = window.audit(root, pins, tables)
    codes, sessions = pins["symbols"], days[260:]
    require(set(codes) == set(config["feeds"]) == set(reviews) and len(codes) == 8
            and len(sessions) == 22 and str(sessions[0]) == "2024-01-02" and str(sessions[-1]) == "2024-01-31",
            "Different review cohort")
    targets = {(code, day) for code in codes for day in sessions}
    checked_days = targets | {CONTROL}
    old = legacy_rows(registry, config, {(c, d) for c, d in targets if c not in repairs} | {CONTROL})
    require(not any((r["symbol"], r["ex_date"]) in checked_days for r in tables["action_samples"]),
            "New corporate action requires separate review")
    output = {}
    count = 0
    for code in codes:
        require(not overlaps(reviews[code], days[1]), f"Quarantined history: {code}")
        local = tables["stock_daily"][code]
        if code in repairs:
            rows = repairs[code][0]
        else:
            original = tables["daily_bar_enriched"][code]
            require(original[0]["trade_date"] == days[0], f"Missing anchor: {code}")
            rows = original[1:]
        expected_exchange = "SSE" if venue(code) == "sh" else "SZSE"
        require(all(r["exchange"] == expected_exchange for r in local), f"Wrong exchange: {code}")
        require([r["trade_date"] for r in local] == days and [r["trade_date"] for r in rows] == days[1:]
                and all(r["symbol"] == code for r in rows + local), f"Daily identity gap: {code}")
        feed = public_quotes(root, folder, code, config["feeds"][code], days)
        for i, row in enumerate(rows, 1):
            day = days[i]
            key = code, day
            require(all(abs(row[k] - local[i][k]) <= 0.0001 for k in OHLC), f"Local price conflict: {key}")
            if price_pair(row)[0] is not None:
                count += 1
            if day in feed:
                require(tuple(row[k] for k in OHLC) == feed[day][0], f"Public price conflict: {key}")
            if key not in checked_days:
                continue
            require(days[i-1] in feed, f"Missing prior session: {key}")
            levels = check_legacy(row, old[key]) if key in old else None
            output[key] = day_record(row, feed[days[i-1]][0][3], levels, feed[day][1])
    control = output.pop(CONTROL)
    require(control["buy_open"] == "at_upper_limit" and control["sell_open"] == "no_model_block"
            and control["upper"] == "intraday", "Directional control changed")
    require(output.keys() == targets, "Incomplete session matrix")
    rows = [output[c, d] for d in sessions for c in codes]
    matrix = as_csv(rows)
    report = dict(schema=1, backtest_ready=False, purpose="retrospective_model_check",
                  sources_sha256=sha256(source).hexdigest(), matrix_sha256=sha256(matrix).hexdigest(),
                  symbols=codes, sessions=len(sessions), security_days=len(rows),
                  lookback_band_pairs_checked=count, positive_control=control,
                  counts={key: dict(sorted(Counter(str(r[key]) for r in rows).items()))
                          for key in rows[0] if key not in ("symbol", "trade_date")})
    return report, matrix


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT, help="Local project or restored archive")
    parser.add_argument("--emit", type=Path, help="Create candidate results in a NEW directory under .test-tmp")
    args = parser.parse_args(argv)
    try:
        result, matrix = audit(args.root.resolve())
        if args.emit is not None:
            out = args.emit.resolve()
            require(out.is_relative_to(PROJECT / ".test-tmp"), "Candidate must stay under .test-tmp")
            out.mkdir(parents=True)
            (out / Path(MATRIX).name).write_bytes(matrix)
            (out / Path(REPORT).name).write_bytes((json.dumps(result, indent=2) + "\n").encode())
        else:
            require(json.loads((PROJECT / REPORT).read_bytes()) == result
                    and (PROJECT / MATRIX).read_bytes() == matrix, "Research review changed")
    except (OSError, ValueError, TypeError, KeyError, IndexError, ImportError, zlib.error) as exc:
        print(f"Trade constraint audit failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
