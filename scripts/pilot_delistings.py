"""Ten deliberately selected delistings. Offline by default, never updates admission.

Use --download to fetch missing, SHA-256-pinned CNINFO PDFs. Only the first
page of each notice supplies dates. No future notice can be a trading signal.
"""
import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
DAY = r"(\d{4})年(\d{1,2})月(\d{1,2})日"


def one(items):
    item, = items
    return item


def read_day(pattern, text):
    fields = one(set(re.findall(pattern, text)))
    return date(*map(int, fields)).isoformat()


def extract(symbol, notice, suspension=""):
    for page in (notice, suspension) if suspension else (notice,):
        if set(re.findall(r"证券代码[：:](\d{6})(?!\d)", page)) != {symbol}:
            raise ValueError("wrong security")
    if "股票终止上市暨摘牌" not in notice:
        raise ValueError("not a delisting notice")
    end = read_day(DAY + r"(?:被上海证券交易所终止上市暨|公司股票将|被)?摘牌", notice)
    if "不进入退市整理期交易" in notice:
        if "不进入退市整理期" not in suspension:
            raise ValueError("needs a separate halt notice")
        last = read_day("截至" + DAY + r"，[^。]{0,60}收盘价", suspension)
        halt = read_day("公司将于" + DAY + "开市起停牌", suspension)
        return "halt_without_consolidation", last, halt, end
    if "退市整理期已结束" in notice:
        last = read_day("截至" + DAY + "公司股票已在退市整理期交易满15个交易日，退市整理期已结束", notice)
        halt = read_day(symbol + r"[^。]{1,10}A股停牌(\d{4})/(\d{1,2})/(\d{1,2})(?!\d)", notice)
        return "consolidation_end_with_halt", last, halt, end
    return "explicit_last_day", read_day("最后交易日期?为" + DAY, notice), None, end


def reconcile(facts, boundary, calendar, observations):
    """Distinguish a direct statement from indirect support and conflicts."""
    kind, last, halt, end = facts
    if (last >= end or last not in calendar or end not in calendar
            or end != boundary["official_termination_date"]
            or last != boundary["observed_last_bar_date"]
            or boundary["provider_agrees_with_official"] is False):
        raise ValueError("inconsistent dates")
    between = {day for day in calendar if last < day < end}
    if (halt and (not between or halt != min(between))) or (not halt and between):
        raise ValueError("halt does not cover interval")
    tail = {}
    for row in observations:
        day = row["trade_date"].isoformat()
        if row["symbol"] != boundary["symbol"] or row["exchange"] != boundary["exchange"]:
            raise ValueError("wrong observation identity")
        if day < last:
            continue
        if day in tail or day > end or day not in calendar:
            raise ValueError("unexpected or duplicated day")
        tail[day] = row
    if not (between | {last}) <= tail.keys():
        raise ValueError("missing status")
    final = tail.pop(last)
    if final["provider_trade_status"] != 1 or not (final["volume_shares_reported"] or 0) > 0:
        raise ValueError("last observation not active")
    if any(r["provider_trade_status"] != 0 or r["volume_shares_reported"] != 0 for r in tail.values()):
        raise ValueError("contradictory activity after last day")
    return {"evidence": kind, "candidate_last_day": last, "halt_start": halt,
            "notice_delisting": end, "intervening_inactive_sessions": len(between)}


def pinned(path, expected_hash):
    if sha256(path.read_bytes()).hexdigest() != expected_hash:
        raise ValueError("digest mismatch")
    return path


def first_page(cache, ref, download):
    import pymupdf

    if not re.fullmatch(r"\d{10}", ref["id"]):
        raise ValueError("invalid id")
    published = date.fromisoformat(ref["date"])
    url = f"https://static.cninfo.com.cn/finalpage/{published}/{ref['id']}.PDF"
    path = cache / (ref["id"] + ".pdf")
    if download and not path.exists():
        import requests
        response = requests.get(url, timeout=20, allow_redirects=False)
        if response.status_code != 200 or sha256(response.content).hexdigest() != ref["sha256"]:
            raise ValueError("unexpected response")
        cache.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(response.content)
    with pymupdf.open(pinned(path, ref["sha256"])) as doc:
        return url, re.sub(r"\s+", "", doc[0].get_text())


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def audit(root, download=False):
    import pyarrow.parquet as pq

    config = read(root / "config/pilot-delistings.json")
    registry = read(root / "config/datasets.json")["datasets"]
    external = root / "data/external"
    history = external / "baostock_history" / config["observations_run"]
    files = read(history / "manifest.json")["files"]

    def single_file(name):
        manifest = root / registry[name]["manifest"]
        item = one(read(manifest)["files"])
        return pinned(manifest.parent / Path(item["path"]).name, item["sha256"])

    boundaries = [json.loads(line) for line in single_file("delisting_boundaries").read_text(
        encoding="utf-8").splitlines()]
    calendars = {}
    for exchange in ("SZSE", "SSE"):
        table = pq.read_table(single_file(exchange.lower() + "_calendar"))
        calendars[exchange] = {r["calendar_date"].isoformat() for r in table.to_pylist()
                               if r["exchange"] == exchange and r["is_scheduled_open"]}

    cases = []
    for code, refs in config["cases"].items():
        entry = {"symbol": code, "evidence": "unresolved", "sources": {}}
        cases.append(entry)
        try:
            boundary = one(r for r in boundaries if r["symbol"] == code)
            exchange = boundary["exchange"]
            entry.update(exchange=exchange, observed_last=boundary["observed_last_bar_date"],
                         registered_termination=boundary["official_termination_date"])
            pages = {}
            for key, ref in refs.items():
                entry["sources"][key], pages[key] = first_page(external / "pilot_delistings", ref, download)
            facts = extract(code, **pages)
            item = one(f for f in files if f["symbol"] == code)
            path = pinned(history / "observations" / Path(item["path"]).name, item["sha256"])
            entry.update(reconcile(facts, boundary, calendars[exchange], pq.read_table(path).to_pylist()))
        except (ValueError, OSError, RuntimeError) as error:
            entry["failure"] = str(error) if type(error) is ValueError else type(error).__name__

    return {"scope": "Selected cases with local observations only. Retrospective, no admission or trading signals.",
            "sample": len(cases), "evidence_counts": dict(Counter(r["evidence"] for r in cases)),
            "registered_changes": 0, "cases": cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    report = audit(args.root, args.download)
    output = args.root / "reports/pilot-delistings.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(report["evidence_counts"])
    return 2 if "unresolved" in report["evidence_counts"] or report["sample"] != 10 else 0


if __name__ == "__main__":
    raise SystemExit(main())
