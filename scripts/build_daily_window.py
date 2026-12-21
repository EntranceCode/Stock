"""Reconstruct and compare two January 2024 research series offline. No registration."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import sys
import zlib
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "scripts")]
from audit_baostock_history import FIELDS, normalize_rows, protocol_rows
from hybrid_quant.data_registry import DatasetRegistry, DataNotReady
from hybrid_quant.snapshot_series import SeriesRequest, WINDOW_GAP, build_series

SOURCES = "config/daily-window-sources.json"
TICKERS = ("sz.001872", "sh.600620", "sh.600744")
OHLC = ("open", "high", "low", "close")
# Hand-reviewed facts tied to the exact PDFs in SOURCES. Extending the window
# requires new review, even if the action registry returns an empty list.
CASH = {"001872": {date(2023, 6, 28): 0.45}, "600620": {date(2023, 8, 16): 0.03}, "600744": {}}
PAGES = {
    "001872_cn": [(1, "每10股派4.50元"), (2, "除息日为：2023年6月28日")],
    "600620": [(1, "每股现金红利0.03元"), (1, "2023/8/16")],
    "600744_2022": [(46, "公司本年度不进行利润分配"), (69, "2022年11月30日上市")],
    "600744_agenda": [(234, "2022年度拟不进行利润分配，亦不进行公积金转增股本")],
    "600744_agm": [(3, "公司2022年度利润分配及公积金转增股本的议案审议结果：通过")],
    "600744_2023H1": [(2, "报告期利润分配预案或公积金转增股本预案无")],
}
ASSUME = ("session_close_availability", "turnover_provider_reported", "lot_size_conventional_default",
          "settlement_conventional_default", "buy_sell_equal_to_tradable")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked(root, path, digest):
    path = (root / path).resolve()
    require(path.is_relative_to(root), "Evidence outside project")
    body = path.read_bytes()
    require(sha256(body).hexdigest() == digest, f"SHA-256 mismatch: {path.name}")
    return body


def parquet(body):
    import pyarrow.parquet as pq
    return pq.ParquetFile(BytesIO(body)).read().to_pylist()


def check_notices(root, folder, notices):
    import pymupdf
    require(set(notices) == set(PAGES), "Disclosure inventory changed")
    for name, clauses in PAGES.items():
        body = checked(root, folder / "notices" / f"{name}.pdf", notices[name]["sha256"])
        with pymupdf.open(stream=body, filetype="pdf") as doc:
            if name != "600744_agenda":
                require(name[:6] in doc[0].get_text(), f"Unexpected issuer: {name}")
            for page, clause in clauses:
                text = re.sub(r"\s+", "", doc[page - 1].get_text())
                require(clause in text, f"Notice mismatch: {name} page {page}")


def provider_rows(root, folder, pins, history, ticker):
    # Archive relocation must never follow absolute acquisition-time paths.
    raw, = [f for f in history["raw_responses"] if f["code"] == ticker]
    obs, = [f for f in history["observations"] if f["symbol"] == ticker[3:]]
    require(raw["page"] == 1, f"Unexpected pagination: {ticker}")
    capture = json.loads(checked(root, folder / "history/raw" / f"{ticker}_001.json", raw["sha256"]))
    query = dict(code=ticker, start=pins["anchor"], end=pins["end"], frequency="d")
    for k, v in dict(query, fields=FIELDS, adjustflag="3").items():
        require(capture["params"][k] == v, f"Unexpected wire parameter: {ticker} {k}")
    rows = normalize_rows(FIELDS.split(","), protocol_rows(capture), ticker, pins["anchor"], pins["end"])
    saved = folder / "history/observations" / f"{ticker}_observations.parquet"
    require(len(rows) == obs["rows"] and rows == parquet(checked(root, saved, obs["sha256"])),
            f"Wire observations differ: {ticker}")
    adj = json.loads(checked(root, folder / f"{ticker}.json", pins["adjusted_responses"][ticker]))
    for k, v in dict(query, provider="baostock", fields=["date", "code", *OHLC, "adjustflag"],
                     adjustflag="1").items():
        require(adj[k] == v, f"Unexpected adjustment parameter: {ticker} {k}")
    return rows, adj["rows"]


def check_events(symbol, days, events):
    seen = {}
    for row in events:
        day = row["ex_date"]
        if row["symbol"] == symbol and days[0] < day <= days[-1]:
            require(day not in seen and row["shares_multiplier"] == 1 and day in days
                    and row["asset_type"] == "stock" and not row["effective_date_unknown"],
                    f"Unreviewed action: {symbol} {day}")
            seen[day] = row["cash_per_old_unit_gross"]
    require(seen == CASH[symbol], f"Events disagree with notices: {symbol}")
    return seen


def reconcile(ticker, days, rows, quotes, adjusted, reference, cash):
    """Require the previous close, notice and both price paths to agree each day."""
    symbol, venue = ticker[3:], "SSE" if ticker.startswith("sh.") else "SZSE"
    for series in (rows, quotes, adjusted):
        if series is not None:
            require([r["trade_date"] for r in series] == days and all(r["symbol"] == symbol for r in series),
                    f"Date or identity gap: {ticker}")
    require(adjusted is not None or (symbol == "600744" and not cash), "No reviewed adjustment basis")
    factor = 1.0
    enriched, prices = [], []
    for i, (day, row, quote, ref) in enumerate(zip(days, rows, quotes, reference, strict=True)):
        label = f"{ticker} {day}"
        require(row["exchange"] == quote["exchange"] == venue and len(ref) == 7 and
                ref[:2] == [day.isoformat(), ticker] and ref[-1] == "1", f"Identity mismatch: {label}")
        require(row["provider_trade_status"] == 1 and row["provider_is_st"] in (0, 1),
                f"Unresolved status: {label}")
        volume, amount = row["volume_shares_reported"], row["turnover_cny_reported"]
        require(volume and volume > 0 and amount and amount > 0
                and row["low"] - 0.01 <= amount / volume <= row["high"] + 0.01,
                f"Inconsistent turnover: {label}")
        require(all(abs(row[k] - quote[k]) <= 0.0001 for k in OHLC), f"Local price mismatch: {label}")
        if i:
            previous = rows[i-1]["close"]
            require(row["preclose"] and row["preclose"] > 0
                    and abs(previous - cash.get(day, 0) - row["preclose"]) < 1e-7,
                    f"Unexplained preclose: {label}")
            factor *= previous / row["preclose"]
        else:
            base = float(ref[5]) / row["close"]
            require(math.isfinite(base) and base > 0, f"Invalid anchor: {ticker}")
        # Compare relative factors, never import the vendor's absolute historical scale.
        for k, value in zip(OHLC, ref[2:6]):
            require(math.isclose(float(value) / row[k] / base, factor, rel_tol=1e-6),
                    f"Adjustment drift: {label} {k}")
        if adjusted is not None:
            registered = adjusted[i]
            require(abs(registered["close_raw"] - quote["close"]) < 1e-7 and
                    math.isclose(registered["close_adjusted"] / quote["close"] /
                                 adjusted[0]["adjustment_factor"], factor, rel_tol=1e-6),
                    f"Registered adjustment drift: {label}")
            close = registered["close_adjusted"]
        else:
            close = quote["close"] * factor
        if i:  # the anchor is a control and is never a candidate bar
            enriched.append({k: row[k] for k in ("symbol", "trade_date", *OHLC, "preclose",
                             "turnover_cny_reported", "provider_trade_status", "volume_shares_reported")}
                            | {"provider_is_st_reported": row["provider_is_st"]})
            prices.append(dict(symbol=symbol, trade_date=day, close_adjusted=close))
    return enriched, prices


def inputs(registry, pins, *, include_controls=False):
    """Match registered file contents, including in an independently restored tree."""
    tables, originals, folders = {}, {}, {}
    for key, expected in pins["inputs"].items():
        manifest, inventory = registry._manifest(key)
        folders[key] = manifest.parent
        if isinstance(expected, str):
            item, = [f for f in inventory["files"] if f["sha256"] == expected]
            tables[key] = parquet(checked(registry.project_root, item["path"], expected))
            continue
        originals[key], tables[key] = {}, {}
        for code, digest in expected.items():
            f, = [f for f in inventory["files"] if f["symbol"] == code]
            path = Path(f.get("output") or f["path"])
            if not path.is_absolute():
                path = manifest.parent / path
            require((f.get("output_sha256") or f["sha256"]) == digest, f"Stale input: {key} {code}")
            body = checked(registry.project_root, path, digest)
            originals[key][code] = dict(symbol=code, path=path, rows=f["rows"], sha256=digest)
            if include_controls or code in CASH:
                tables[key][code] = [r for r in parquet(body)
                                     if pins["anchor"] <= r["trade_date"].isoformat() <= pins["end"]]
    return tables, originals, folders


def audit(root, pins, tables):
    folder = root / pins["evidence_dir"]
    history = json.loads(checked(root, folder / "history/manifest.json", pins["history_sha256"]))
    require(history["complete"] and not history["errors"] and len(history["raw_responses"]) == len(TICKERS),
            "Incomplete acquisition")
    check_notices(root, folder, pins["notices"])
    calendars = []
    for venue in ("SSE", "SZSE"):
        calendars.append([r["calendar_date"] for r in tables[venue.lower() + "_calendar"]
                          if r["exchange"] == venue and r["is_scheduled_open"]
                          and pins["anchor"] <= str(r["calendar_date"]) <= pins["end"]])
    days = calendars[0]
    require(days == calendars[1] == sorted(set(days)) and len(days) == 282
            and [str(days[i]) for i in (0, 1, 260, -1)] == [pins[k] for k in ("anchor", "history_start", "start", "end")]
            and history["total_rows"] == len(days) * len(TICKERS), "Unexpected exchange sessions")
    repairs = {}
    for ticker in TICKERS:
        code = ticker[3:]
        listing, = [r for r in tables["security_metadata"] if r["symbol"] == code]
        require(listing["exchange"] == ("SSE" if ticker.startswith("sh.") else "SZSE")
                and listing["source_listing_date"] <= days[0] and not listing["source_termination_date"]
                and not listing["multiple_listing_records_require_review"], f"Listing boundary: {ticker}")
        cash = check_events(code, days, tables["action_samples"])
        rows, reference = provider_rows(root, folder, pins, history, ticker)
        repairs[code] = reconcile(ticker, days, rows, tables["stock_daily"][code],
                                  tables["adjusted_prices"].get(code), reference, cash)
    return days, repairs


def publish(output, originals, repairs, window):
    import pyarrow as pa
    import pyarrow.parquet as pq
    for key, column in (("daily_bar_enriched", 0), ("adjusted_prices", 1)):
        directory = output / key
        directory.mkdir(parents=True)
        entries = originals[key].copy()
        for code, pair in repairs.items():
            if code in entries:
                continue
            rows = pair[column]
            path = directory / f"{code}.parquet"
            pq.write_table(pa.Table.from_pylist(rows), path)
            entries[code] = dict(symbol=code, path=path, rows=len(rows), sha256=sha256(path.read_bytes()).hexdigest())
        files = [dict(item, path=Path(os.path.relpath(item["path"], directory)).as_posix())
                 for _, item in sorted(entries.items())]
        manifest = dict(backtest_ready=False, research_window=window, files=files)
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")


def compare(output, before, after, days, repairs, pins):
    """Check every emitted lookback and every unchanged bar, not just symbol counts."""
    original = sorted(set(pins["symbols"]) - set(repairs))
    require(before["symbols"]["included"] == original and before["symbols"]["excluded_reasons"] ==
            {"enriched_coverage_missing": len(repairs)}, "Baseline exclusions changed")
    require(after["symbols"]["included"] == pins["symbols"] and not after["symbols"]["excluded_count"]
            and after["historical_data_admitted"] is False and WINDOW_GAP in after["readiness_gaps"],
            "Unexpected coverage or admission")
    width = pins["trailing_window"]
    totals = [0, 0]
    for n, day in enumerate(days[width:], width):
        results = []
        for j, index in enumerate((before, after)):
            item = index["sessions"][n - width]
            require(item["trade_date"] == str(day), "Unexpected snapshot date")
            path = (output / index["series_id"] / item["manifest"]).with_name("payload.json")
            payload = json.loads(checked(output, path, item["payload_sha256"]))
            bars = payload["bars"]
            results.append([r for r in bars if r["symbol"] in original])
            totals[j] += len(bars)
            if j:
                require(WINDOW_GAP in payload["readiness_gaps"], "Research flag lost")
                require(len(bars) == width * len(pins["symbols"]), f"Bar count: {day}")
                for code in pins["symbols"]:
                    subset = [r for r in bars if r["symbol"] == code]
                    require([r["trade_date"] for r in subset] == [str(d) for d in days[n-width+1:n+1]],
                            f"Lookback mismatch: {code} {day}")
                    if code in repairs:
                        enriched, prices = repairs[code]
                        for i, bar in enumerate(subset, n-width):
                            require(bar["adjusted_close"] == prices[i]["close_adjusted"] and
                                    bar["turnover"] == enriched[i]["turnover_cny_reported"] and
                                    bar["tradable"] == bool(enriched[i]["provider_trade_status"]) and
                                    bar["volume"] is None, f"Payload mismatch: {code} {day}")
        require(results[0] == results[1], f"Unchanged controls drifted: {day}")
    return totals


def run(root):
    published = json.loads((PROJECT / "reports/daily-window-review.json").read_bytes())
    body = checked(root, SOURCES, published["research_window"]["evidence_sha256"])
    pins = json.loads(body)
    require([pins[k] for k in ("anchor", "history_start", "start", "end", "trailing_window")] ==
            ["2022-12-07", "2022-12-08", "2024-01-02", "2024-01-31", 260]
            and set(pins["adjusted_responses"]) == set(TICKERS) and len(pins["symbols"]) == 8
            and set(pins["inputs"]["stock_daily"]) == set(pins["symbols"])
            and set(pins["inputs"]["adjusted_prices"]) == set(pins["symbols"]) - {"600744"}
            and set(pins["inputs"]["daily_bar_enriched"]) == set(pins["symbols"]) - set(CASH),
            "Window or cohort requires new review")
    window = dict(history_start=pins["history_start"], start=pins["start"], end=pins["end"],
                  scope="first_bar_review_202401", evidence_sha256=sha256(body).hexdigest())
    registry = DatasetRegistry(root / "config/datasets.json", root)
    tables, originals, folders = inputs(registry, pins)
    days, repairs = audit(root, pins, tables)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = registry._inside(root / "data/external/daily_window" / f"{stamp}_{uuid4().hex[:8]}")
    output.mkdir(parents=True)
    publish(output, originals, repairs, window)
    series = []
    for adjusted, enriched in [(folders["adjusted_prices"], folders["daily_bar_enriched"]),
                               (output / "adjusted_prices", output / "daily_bar_enriched")]:
        request = SeriesRequest(start=date.fromisoformat(pins["start"]), end=date.fromisoformat(pins["end"]),
                                adjusted_dir=adjusted, enriched_dir=enriched, assume=ASSUME,
                                symbols=tuple(pins["symbols"]), trailing_window=pins["trailing_window"])
        index = build_series(root, request, output)
        require(index["registry_admission_at_build"]["status"] != "unavailable" and
                len(index["sessions"]) == index["self_check"]["bundles_reconstructed"] == 22,
                "Unavailable registry or incomplete replay")
        series.append(index)
    before, after = series
    counts = compare(output, before, after, days, repairs, pins)
    review = dict(schema=1, research_window=window, anchor=pins["anchor"], backtest_ready=False,
                  sessions=len(after["sessions"]), trailing_window=pins["trailing_window"],
                  before=before["symbols"], after=after["symbols"], unchanged_bar_references=counts[0],
                  total_bar_references=counts[1], assumptions=sorted(ASSUME), gaps=after["readiness_gaps"],
                  evidence={s: dict(wire_rows=len(days), enriched_rows=len(pair[0]),
                                    verified_preclose_transitions=len(days)-1,
                                    cash_ex_dates=[str(d) for d in CASH[s]],
                                    adjustment="anchor_relative" if s == "600744" else "registered")
                            for s, pair in sorted(repairs.items())})
    require(review == published, "Replay differs from the published research review")
    (output / "review.json").write_bytes((json.dumps(review, indent=2, ensure_ascii=False) + "\n").encode())
    (output / "series-pair.json").write_bytes(json.dumps(dict(before=before["series_id"],
                                                             after=after["series_id"])).encode())
    return output, review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT, help="Stock root or restored evidence tree")
    try:
        args = parser.parse_args()
        output, review = run(args.root.resolve())
    except (DataNotReady, ValueError, OSError, KeyError, TypeError, IndexError, ImportError, zlib.error) as exc:
        print(f"窗口复核未通过，停止构建：{exc}", file=sys.stderr)
        return 2
    print(output)
    print(f"{len(review['before']['included'])} -> {len(review['after']['included'])} symbols, "
          f"{review['sessions']} sessions, {review['total_bar_references']} bar references, research only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
