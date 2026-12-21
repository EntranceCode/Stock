"""Check the ten largest unresolved gaps against pinned CNINFO notices, offline by default.

The candidate intervals are hand-reviewed. Dates in a resumption notice are
retrospective, never inputs to orders or the registered gap inventory.
"""
import argparse
from collections import defaultdict
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hybrid_quant import readiness, session_gaps
from hybrid_quant.data_registry import DatasetRegistry


def notice(base, ref, download):
    import pymupdf

    url = ref["url"]
    if not re.fullmatch(r"https://static\.cninfo\.com\.cn/finalpage/\d{4}-\d\d-\d\d/\d+\.PDF", url):
        raise ValueError("unexpected notice URL")
    path = base / url.rsplit("/", 1)[1]
    if download and not path.exists():
        import requests

        response = requests.get(url, timeout=20, allow_redirects=False)
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != ref["sha256"]:
            raise ValueError("download changed")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(response.content)
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != ref["sha256"]:
        raise ValueError("notice changed")
    with pymupdf.open(stream=payload, filetype="pdf") as document:
        return re.sub(r"\s", "", "".join(p.get_text() for p in document))


def cn(day):
    return f"{day.year}年{day.month}月{day.day}日"


def halt_anchor(start, gap, text):
    if re.search(cn(start) + r"(?:（(?:星期|周)[一二三四五]）)?(?:上午)?(?:开市)?起?(?:开始|临时)?停牌"
                 r"|" + cn(start) + r"）停牌一天"
                 r"|" + cn(start) + r"，公司股票因公司被.{1,8}中院裁定重整连续停牌"
                 r"|" + cn(start) + r"开始因重整事项停牌", text):
        return True
    # This filing explicitly lists all three halted days.
    if len(gap) == 3 and all(d.year == start.year for d in gap):
        dates = "、".join(cn(d).split("年")[1] for d in sorted(gap))
        return f"{start.year}年{dates}停牌三天" in text
    return False


def validate(case, texts, sessions, bars, missing):
    """Require notice anchors, exact missing interval and an observed resumption bar."""
    code = case["symbol"]
    start, end = map(date.fromisoformat, (case["halt"], case["resume"]))
    gap = {d for d in sessions if start <= d < end}
    if not gap or not gap <= missing or end not in sessions or end not in bars:
        raise ValueError("incomplete gap or resumption")
    if any(start <= d < end for d in bars):
        raise ValueError("bar inside proposed suspension")
    if not 1 <= len(texts) <= 2 or not all(re.search(r"(?:证券|股票)代码[：:]" + code, s[:320]) for s in texts):
        raise ValueError("issuer mismatch")
    if case.get("last_trade"):
        last = date.fromisoformat(case["last_trade"])
        if (last != max(d for d in sessions if d < start) or last not in bars
                or "A股股票暂停上市前最后交易日（" + cn(last) + "）" not in texts[0]):
            raise ValueError("last session mismatch")
    elif "全天" in texts[0] and (
            f"{start.year}/{start.month}/{start.day}全天{start.year}/{start.month}/{start.day}"
            f"{end.year}/{end.month}/{end.day}" in texts[0]):
        if len(gap) != 1 or not re.search(code + r".{1,12}A股[停复]牌", texts[0]):
            raise ValueError("unexpected suspension table")
        return gap
    elif not halt_anchor(start, gap, texts[0]):
        raise ValueError("halt date not confirmed")
    if case.get("one_session"):
        if len(gap) != 1 or cn(start) + "开市起停牌1个交易日" not in texts[0]:
            raise ValueError("one-day halt not confirmed")
    elif not re.search(cn(end) + r"(?:（(?:星期|周)[一二三四五]）)?(?:上午)?(?:开市)?起?(?:在上海证券交易所)?(?:复牌|恢复上市|恢复交易)"
                       r"|" + cn(start) + rf"停牌之日起满两个月的下一个交易日，即{end.month}月{end.day}日起，实施退市风险警示并复牌",
                       texts[-1]):
        raise ValueError("resumption date not confirmed")
    return gap


def remaining_work(remaining, markets, calendars):
    """Group only unresolved days by adjacent open sessions for each symbol."""
    lengths = []
    positions = {m: {day: i for i, day in enumerate(days)} for m, days in calendars.items()}
    for code, days in remaining.items():
        market = markets.get(code)
        if not market and positions["SSE"] != positions["SZSE"]:
            raise ValueError("ambiguous calendar")
        indices = positions[market or "SSE"]
        previous = None
        for day in sorted(days):
            if day not in indices:
                raise ValueError("missing day outside registered sessions")
            if previous is None or indices[day] != previous + 1:
                lengths.append(0)
            lengths[-1] += 1
            previous = indices[day]
    counts = {}
    for name, low, high in (("one", 1, 2), ("two_to_nine", 2, 10),
                            ("ten_to_forty_nine", 10, 50), ("fifty_or_more", 50, None)):
        group = [n for n in lengths if n >= low and (high is None or n < high)]
        counts[name] = {"intervals": len(group), "days": sum(group)}
    return {"symbols": len(remaining), "intervals": len(lengths), "days": sum(lengths),
            "by_consecutive_sessions": counts}


def audit(root, download=False):
    registry = DatasetRegistry(root / "config/datasets.json", root)
    _, daily = readiness._manifest(registry, "stock_daily")
    if session_gaps.summarise(registry, "stock_daily", daily, daily.get("session_gap_records") or [],
                              "stock_daily") is None:
        raise ValueError("stale registered gaps")
    path, inventory = readiness._manifest(registry, "session_gaps")
    file, = [f for f in inventory["files"] if Path(f["path"]).name == "gaps.parquet"]
    missing = defaultdict(set)
    for row in readiness._rows(readiness._entry_path(path, file), ("symbol", "trade_date", "unexplained", "cause")):
        if row["unexplained"]:
            if row["cause"] != "unverified":
                raise ValueError("review active status conflicts first")
            missing[row["symbol"]].add(row["trade_date"])
    top = sorted(missing, key=lambda k: (-len(missing[k]), k))[:10]
    cases = json.loads((root / "config/pilot-gaps.json").read_text(encoding="utf-8"))
    if len(top) != 10 or set(top) != {c["symbol"] for c in cases}:
        raise ValueError("sample changed")
    markets = readiness._security_exchange_map(registry)
    calendars = readiness._open_days_by_exchange(registry)
    results = []
    for code in top:
        exchange = markets.get(code)
        if not exchange and set(calendars["SSE"]) != set(calendars["SZSE"]):
            raise ValueError("ambiguous calendar")
        sessions = set(calendars[exchange or "SSE"])
        entry, = [e for e in daily["files"] if e["symbol"] == code]
        series = registry._inside(Path(entry["output"]))
        if hashlib.sha256(series.read_bytes()).hexdigest() != entry["output_sha256"]:
            raise ValueError("series changed")
        bars = {r["trade_date"] for r in readiness._rows(series, ("trade_date",))}
        covered, failed, intervals = set(), [], 0
        for case in cases:
            if case["symbol"] != code:
                continue
            try:
                texts = [notice(root / "data/external/pilot_gaps", ref, download) for ref in case["documents"]]
                gap = validate(case, texts, sessions, bars, missing[code])
            except (ValueError, OSError, RuntimeError) as exc:
                failed.append({"halt": case["halt"], "error": str(exc) if type(exc) is ValueError else type(exc).__name__})
                continue
            if covered & gap:
                raise ValueError("overlapping intervals")
            covered.update(gap)
            intervals += 1
        results.append({"symbol": code, "calendar": exchange or "identical SSE and SZSE calendars",
                        "missing": len(missing[code]), "candidate_halts": len(covered),
                        "matched_intervals": intervals, "failed": failed})
    return {"scope": "Retrospective candidates only. Top ten by unresolved count, ties by code. No inference outside sample.",
            "sources": "config/pilot-gaps.json", "documents": sum(len(c["documents"]) for c in cases),
            "registered_changes": 0, "unresolved_total": sum(map(len, missing.values())),
            "outside_sample": remaining_work({k: v for k, v in missing.items() if k not in top}, markets, calendars),
            "sample_days": sum(r["missing"] for r in results),
            "candidate_days": sum(r["candidate_halts"] for r in results), "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    result = audit(root, args.download)
    output = root / "reports/pilot-gaps.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(result["candidate_days"], "/", result["sample_days"])
    return 2 if result["candidate_days"] != result["sample_days"] or any(r["failed"] for r in result["results"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
