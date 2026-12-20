"""Reconcile the first-bar discrepancies using archived, unadjusted public observations.

No network, price rewriting, calendar interpolation, or substitution of ticker histories.
Run without flags to verify the checked-in decision file against the local evidence.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hybrid_quant.first_bars import checked, load_reviews, SOURCES, REVIEW
from hybrid_quant.data_registry import DatasetRegistry

FIELDS = ("open", "high", "low", "close")
PEERS = {"000028": "000024", "000514": "000510"}


def require(test, message):
    if not test:
        raise ValueError(message)


def close(a, b, tolerance=0.0001):
    return len(a) == len(b) and all(abs(x - y) <= tolerance for x, y in zip(a, b))


def quotes(rows, keys, start, end):
    """Key by exchange day before comparison. Vendor column orders differ."""
    result = {}
    for row in rows:
        day = date.fromisoformat(row[0])
        values = tuple(float(row[i]) for i in keys)
        prices, volume = values[:4], values[4]
        require(start <= day <= end and day not in result and all(map(math.isfinite, values))
                and 0 < prices[2] <= min(prices[0], prices[3]) <= max(prices[0], prices[3]) <= prices[1]
                and volume >= 0, f"Invalid or duplicate public quote on {day}")
        result[day] = (prices, volume)
    require(result and list(result) == sorted(result), "Empty or unordered public quotes")
    return result


def compare_feeds(tencent, sohu):
    require(tencent.keys() == sohu.keys(), "Public day sets differ")
    for day, (prices, volume) in tencent.items():
        other, amount = sohu[day]
        # Tencent reports three decimals, Sohu two. Public volumes can round to lots.
        require(close(prices, other, .005001) and abs(volume - amount) <= .500001,
                f"Public references disagree on {day}")


def references(root, folder, code, record, first):
    ticker = record["historical_code"]
    prefix = {"SZSE": "sz", "SSE": "sh"}[record["exchange"]]
    require(ticker == prefix + ("000022" if code == "001872" else code), f"Wrong venue or alias for {code}")
    qq, sh = record["tencent"], record["sohu"]
    tq, sq = urlsplit(qq["url"]), urlsplit(sh["url"])
    params = parse_qs(sq.query)
    name, period, start, end, _, adjustment = parse_qs(tq.query)["param"][0].split(",")
    require((tq.hostname, sq.hostname) == ("web.ifzq.gtimg.cn", "q.stock.sohu.com")
            and name == ticker and period == "day" and not adjustment and params["period"] == ["d"]
            and params["code"] == ["cn_" + ticker[2:]], f"Wrong quote request for {code}")
    data = json.loads(checked(root, folder / qq["file"], qq["sha256"]))
    other, = json.loads(checked(root, folder / sh["file"], sh["sha256"]))
    require(data["code"] == other["status"] == 0 and other["code"] == "cn_" + ticker[2:],
            f"Unexpected public response for {code}")
    start, end = date.fromisoformat(start), date.fromisoformat(end)
    left, right = (date.fromisoformat(params[k][0]) for k in ("start", "end"))
    require(max(start, left) <= first and end == right, f"Public window does not cover {code}")
    q = quotes(data["data"][ticker]["day"], (1, 3, 4, 2, 5), start, end)
    s = quotes(other["hq"], (1, 6, 5, 2, 7), left, right)
    compare_feeds(q, s)
    require(min(q) == date.fromisoformat(record["listed_on"]) or code in PEERS.values(),
            f"First trading date disagrees for {code}")
    return q


def verify_pdf(root, folder, record, phrases):
    import pymupdf
    body = checked(root, folder / record["file"], record["sha256"])
    with pymupdf.open(stream=body, filetype="pdf") as document:
        text = re.sub(r"\s+", "", document[record["page"] - 1].get_text())
    require(all(phrase in text for phrase in phrases), f"Disclosure mismatch in {record['file']}")


def local_bars(root, entry, exchange):
    import pyarrow.parquet as pq
    code = entry["symbol"]
    raw = root / "data/quotes/stocks" / (code + "_daily.parquet")
    inputs = pq.read_table(BytesIO(checked(root, raw, entry["source_sha256"]))).to_pylist()
    staged = pq.read_table(BytesIO(checked(root, entry["output"], entry["output_sha256"]))).to_pylist()
    require(len(inputs) == len(staged) == entry["rows"], f"Row count mismatch for {code}")
    result = {}
    for i, (original, bar) in enumerate(zip(inputs, staged), 1):
        day = bar["trade_date"]
        bucket = ((day - date(1970, 1, 1)).days * 86400 + 15 * 3600) // 1000
        require(bar["symbol"] == code and bar["exchange"] == exchange and day not in result
                and bucket == original["time"] == bar["source_time"]
                and original["tick_volume"] == bar["volume_raw"]
                and all(original[k] == bar[k] for k in FIELDS), f"Raw/staged mismatch for {code} row {i}")
        result[day] = (tuple(bar[k] for k in FIELDS), bar["volume_raw"])
    require(list(result) == sorted(result) and str(min(result)) == entry["start"]
            and str(max(result)) == entry["end"], f"Invalid local date bounds for {code}")
    return result


def classify(local, public, listed):
    """Disagreeing prices and public days missing locally remain quarantined."""
    early = sorted(d for d in local if d < listed)
    require(early and min(public) == listed and listed in local, "Unsupported listing boundary")
    window = {d for d in local if listed <= d <= max(public)}
    flags = {}
    for day in sorted(window | public.keys()):
        if day not in local:
            reason = "missing_local"
        elif day not in public:
            reason = "local_only"
        elif close(local[day][0], public[day][0]):
            continue
        elif close(local[day][0], tuple(10 * n for n in public[day][0])):
            reason = "tenfold_price_basis"
        else:
            reason = "price_disagreement"
        flags.setdefault(reason, []).append(str(day))
    # Do not stitch across a hole. A later research window must clear the entire
    # disputed prefix including all lookback bars, even on a matching first day.
    through = max([str(early[-1])] + [days[-1] for days in flags.values()])
    return dict(local_first=str(early[0]), listed_on=str(listed), days_early=(listed - early[0]).days,
                pre_listing_dates=list(map(str, early)), public_days=len(public), checked_until=str(max(public)),
                differences=flags, quarantine_through=through,
                withheld_local_rows=sum(str(d) <= through for d in local))


def diagnose(code, local, refs, prefix, peer_local=None):
    if code in PEERS:
        peer = PEERS[code]
        sample = [d for d in local if d <= prefix]
        matched = [d for d in sample if d in refs[peer] and close(local[d][0], refs[peer][d][0])]
        proof = dict(peer=peer, compared=len(sample), compared_through=str(prefix), same_ohlc=len(matched),
                     same_close=sum(d in refs[peer] and abs(local[d][0][-1] - refs[peer][d][0][-1]) < .0001
                                    for d in sample),
                     same_ohlc_and_raw_volume=sum(local[d][1] == refs[peer][d][1] for d in matched))
        if peer_local is not None:
            proof["local_peer_exact"] = sum(local[d] == peer_local.get(d) for d in sample)
        return proof
    if code in ("000012", "001872"):
        early = [d for d in local if d < min(refs[code])]
        matches = [d for d in early if d.replace(year=d.year + 1) in refs[code]
                   and close(local[d][0], refs[code][d.replace(year=d.year + 1)][0])]
        return dict(next_year_same_ohlc=len(matches), checked=len(early))
    return dict(flat_pre_listing_bars=sum(len(set(row[0])) == 1 for d, row in local.items()
                                         if d < min(refs[code])))


def audit(root):
    import pyarrow.parquet as pq
    from scripts.audit_security_cutoff import audit as check_exchange

    registry = DatasetRegistry(root / "config/datasets.json", root)
    _, daily = registry._manifest("stock_daily")
    _, meta = registry._manifest("security_metadata")
    _, provider = registry._manifest("etf_universe")
    evidence = check_exchange(root)
    require(evidence["exchange_reconciled"] and not evidence["uncorroborated"]
            and not evidence["baostock"].get("mismatch"), "Exchange source review failed")
    old = json.loads(checked(root, meta["report"], meta["report_sha256"]))
    sources = (root / SOURCES).read_bytes()
    pins = json.loads(sources)
    folder = root / pins["directory"]
    for record in pins["disclosures"]:
        verify_pdf(root, folder, record, record["match"])
    listing, = [e for e in meta["files"] if e["dataset"] == "listing_candidates"]
    candidates = pq.read_table(BytesIO(checked(root, listing["path"], listing["sha256"]))).to_pylist()
    basic, = [e for e in provider["files"] if Path(e["path"]).name == "query_stock_basic.json"]
    provider_rows = json.loads(checked(root, basic["path"], basic["sha256"]))["rows"]
    inputs = {e["symbol"]: e for e in daily["files"]}
    conflicts = {e["symbol"]: e for e in old["date_conflicts"]}
    require(len(conflicts) == len(old["date_conflicts"]) and set(conflicts) == set(pins["stocks"]) - set(PEERS.values()),
            "Review the changed conflict set before using these sources")
    refs = {}
    compared_with = {v: k for k, v in PEERS.items()}
    for code, spec in pins["stocks"].items():
        listed = date.fromisoformat(spec["listed_on"])
        candidate, = [r for r in candidates if r["symbol"] == code and r["exchange"] == spec["exchange"]]
        require(candidate["source_listing_date"] == listed and not candidate["multiple_listing_records_require_review"],
                f"Ambiguous exchange interval for {code}")
        ticker = spec["historical_code"]
        for number in {ticker[2:], code}:
            row, = [r for r in provider_rows if r[0] == ticker[:2] + "." + number and r[4] == "1"]
            require(row[2] == str(listed), f"BaoStock listing conflict for {number}")
        verify_pdf(root, folder, spec["document"], [spec["document"]["issuer"],
                                                    f"{listed.year}年{listed.month}月{listed.day}日"])
        first = date.fromisoformat(conflicts[compared_with.get(code, code)]["local_first"])
        refs[code] = references(root, folder, code, spec, first)
    peer = local_bars(root, inputs["000510"], "SZSE")
    cases = {}
    for code, conflict in conflicts.items():
        spec, entry = pins["stocks"][code], inputs[code]
        listed = date.fromisoformat(spec["listed_on"])
        require(conflict["source_listing"] == str(listed) and conflict["local_first"] == entry["start"]
                and conflict["source_termination"] is None, f"Unsupported lifecycle for {code}")
        local = local_bars(root, entry, spec["exchange"])
        result = classify(local, refs[code], listed)
        prefix = date.fromisoformat(result["pre_listing_dates"][-1])
        if code == "000514":
            # Follow the other ticker only to the last day before local prices
            # first agree with the issuer's own public series.
            first_match = min(d for d in refs[code] if d in local and close(local[d][0], refs[code][d][0]))
            prefix = max(d for d in local if d < first_match)
        result.update(exchange=spec["exchange"], historical_code=spec["historical_code"],
                      source_sha256=entry["source_sha256"], output_sha256=entry["output_sha256"],
                      diagnostic=diagnose(code, local, refs, prefix, peer if code == "000514" else None))
        cases[code] = result
    return dict(schema=1, as_of=meta["as_of"], metadata_run=Path(meta["output"]).name,
                stock_run=daily["run_id"], sources_sha256=sha256(sources).hexdigest(),
                exchange_inventory_sha256=old["source_manifest_sha256"], listing_sha256=listing["sha256"],
                provider_sha256=basic["sha256"],
                local_comparisons={"000510": {k: inputs["000510"][k] for k in ("source_sha256", "output_sha256")}},
                cases=cases, backtest_ready=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Data root, including a restored archive")
    parser.add_argument("--emit", action="store_true", help="Print a candidate review without registering it")
    args = parser.parse_args()
    root = args.root.resolve()
    result = audit(root)
    if args.emit:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    cases = load_reviews(DatasetRegistry(root / "config/datasets.json", root))
    require(cases == result["cases"] and json.loads((root / REVIEW).read_bytes()) == result, "Review changed")
    totals = Counter()
    for code, case in cases.items():
        totals.update({k: len(v) for k, v in case["differences"].items()})
        print(code, case["listed_on"], len(case["pre_listing_dates"]), case["quarantine_through"],
              case["diagnostic"])
    print("verified", len(cases), "pre-listing", sum(len(c["pre_listing_dates"]) for c in cases.values()),
          "public days", sum(c["public_days"] for c in cases.values()),
          "withheld", sum(c["withheld_local_rows"] for c in cases.values()), dict(totals))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, IndexError, OSError, ImportError) as exc:
        print(f"First-bar audit failed: {exc}", file=sys.stderr)
        sys.exit(2)
