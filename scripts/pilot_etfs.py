"""Replay an isolated 2024 ETF sample. Supply --capture to save a new local batch."""
from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import socket
import sys
from time import sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_etf_adjustment_evidence import reconcile
from scripts.fetch_baostock_history import FIELDS, normalize_rows, now, save_once


def read(path):
    return json.loads(path.read_bytes())


def digest(directory, codes):
    tree = hashlib.sha256()
    for code in codes:
        for extension in (".json", ".qq", ".html"):
            tree.update(hashlib.sha256((directory / (code + extension)).read_bytes()).digest())
    return tree.hexdigest()


def capture(directory, cfg):
    import baostock as bs
    import requests

    directory.mkdir(parents=True)
    socket.setdefaulttimeout(30)
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock login failed")
    try:
        for code in cfg["codes"]:
            result = bs.query_history_k_data_plus(code, FIELDS, start_date=cfg["start"],
                                                  end_date=cfg["end"], frequency="d", adjustflag="3")
            rows = []
            while result.error_code == "0" and result.next():
                rows.append(result.get_row_data())
            if result.error_code != "0" or not rows:
                raise ValueError("No usable reply for " + code)
            normalize_rows(result.fields, rows, code, cfg["start"], cfg["end"])
            save_once(directory / (code + ".json"), dict(code=code, retrieved_at=now(),
                      version=bs.__version__, fields=result.fields, rows=rows))
            sleep(.25)
    finally:
        bs.logout()
    for ext, endpoint in cfg["http"].items():
        for code in cfg["codes"]:
            url = endpoint.format(symbol=code[3:], ticker=code.replace(".", ""))
            response = requests.get(url, timeout=12)
            response.raise_for_status()
            (directory / (code + "." + ext)).write_bytes(response.content)
            sleep(.45)


def actions(html, symbol, cfg):
    from bs4 import BeautifulSoup
    from scripts.normalize_action_samples import cash_per_unit, split_multiplier

    page = BeautifulSoup(html, "html.parser")
    if not page.title or "(" + symbol + ")" not in page.title.text:
        raise ValueError("Wrong fund page")
    events, proofs = [], {}
    for field, missing in (("除息日", "暂无分红信息"), ("拆分折算日", "暂无拆分信息")):
        table, = [t for t in page.find_all("table") if field in t.get_text() and t.get_text(strip=True).startswith("年份")]
        header, *rows = [[c.get_text(strip=True) for c in r.select("th, td")] for r in table.select("tr")]
        if not rows:
            raise ValueError("Missing fund table body")
        if len(rows) == 1 and len(rows[0]) == 1 and rows[0][0].startswith(missing):
            continue
        for cells in rows:
            row = dict(zip(header, cells, strict=True))
            day = date.fromisoformat(row[field])
            if not cfg["start"] < str(day) <= cfg["end"]:
                continue
            split = field == "拆分折算日"
            ratio = split_multiplier(row["拆分折算比例"]) if split else 1.0
            cash = 0 if split else cash_per_unit(row["每10份分红"])
            if split:
                proof = cfg["split"]
                if (symbol, str(day), ratio) != (proof["symbol"], proof["effective_date"], proof["shares_multiplier"]):
                    raise ValueError("Unverified split")
                proofs[symbol, day] = proof
            events.append(dict(event_type="split" if split else "distribution", symbol=symbol, ex_date=day,
                               source_event_date=day, shares_multiplier=ratio, cash_per_old_unit_gross=cash))
    return events, proofs


def compare(rows, reference, sessions):
    if len(sessions) < 2 or sessions != sorted(set(sessions)) or not rows or rows[0]["provider_trade_status"] != 1:
        raise ValueError("Invalid sessions or no active anchor")
    bars = {row[0]: list(map(Decimal, row[1:5])) for row in reference}
    if any(len(p) != 4 or not all(v.is_finite() and v > 0 for v in p) for p in bars.values()):
        raise ValueError("Invalid Tencent OHLC")
    if len(bars) != len(reference) or not bars.keys() <= set(sessions[1:]):
        raise ValueError("Duplicate or off-calendar Tencent quote")
    if [str(r["trade_date"]) for r in rows] != sessions:
        raise ValueError("Incomplete provider status observations")
    notes = {key: [] for key in ("zero_active", "halted", "missing_quote", "price_conflict",
                                 "turnover_outside_range", "difference_above_half_yuan")}
    for r in rows[1:]:
        day = str(r["trade_date"])
        if not r["provider_trade_status"]:
            notes["halted"].append(day)
            if day in bars:
                notes["price_conflict"].append(day)
            continue
        prices = [Decimal(str(r[k])) for k in ("open", "close", "high", "low")]
        if day not in bars:
            notes["missing_quote"].append(day)
        elif prices != bars[day]:
            notes["price_conflict"].append(day)
        volume, amount = r["volume_shares_reported"], Decimal(str(r["turnover_cny_reported"]))
        if not volume or not amount:
            notes["zero_active"].append(day)
        delta = max(prices[3] * volume - amount, amount - prices[2] * volume)
        if delta > 0:
            notes["turnover_outside_range"].append(day)
        if delta > Decimal("0.50"):
            notes["difference_above_half_yuan"].append(day)
    return notes


def verify_panel(expected, actual, fields):
    """Reject duplicate days, wrong prices, and extra quotes on zero-turnover dates."""
    by_day = {r[0]: tuple(Decimal(str(x)) for x in r[1:]) for r in actual}
    if len(by_day) != len(actual) or by_day.keys() != expected.keys():
        raise ValueError("Supplemental ETF sessions differ")
    for day, row in expected.items():
        if by_day[day][:len(fields)] != tuple(Decimal(str(row[k])) for k in fields):
            raise ValueError("Supplemental ETF disagreement on " + day)
    return by_day


def supplement(directory, symbol, rows, cfg):
    """Only the original snapshot has independently pinned exchange and media responses."""
    checks = cfg["supplement"]
    expected = {str(r["trade_date"]): r for r in rows[1:] if r["provider_trade_status"]
                and r["volume_shares_reported"] and r["turnover_cny_reported"]}

    def load(ext):
        name = symbol + "." + ext
        body = (directory.parent / "supplement" / name).read_bytes()
        if hashlib.sha256(body).hexdigest() != checks["sha256"][name]:
            raise ValueError("Changed ETF supplement " + name)
        return body

    prices = ["open", "high", "low", "close"]
    if symbol == "159901":
        # The historical window did not respond to date or size parameters.
        replies = [load(k + ".body") for k in ("szse", "dates", "length", "count")]
        quote = json.loads(replies[0])["data"]
        if len(set(replies)) != 1 or quote["code"] != symbol:
            raise ValueError("Reassess SZSE window")
        days = [r[0] for r in quote["picupdata"]]
        if not days or days != sorted(set(days)) or any(d.startswith("2024-") for d in days):
            raise ValueError("Reassess SZSE coverage")
        counts = {"szse_probe_sessions": len(days), "szse_probe_2024": 0}
    else:
        counts = check_sse(json.loads(load("sse.body")), symbol, expected, len(rows) - 1)
    if symbol in checks["media"]:
        sina = [(r["day"], *(r[k] for k in prices + ["volume"]))
                for r in json.loads(load("sina")) if r["day"].startswith("2024-")]
        verify_panel(expected, sina, prices + ["volume_shares_reported"])
        counts["sina_ohlcv_equal"] = len(sina)
    if symbol in checks["media"] or symbol == "159901":
        text = load("sohu.body").decode("gb18030").strip()
        result, = json.loads(text.removeprefix("historySearchHandler(").removesuffix(")"))
        if result["code"] != "cn_" + symbol or result["status"] != 0:
            raise ValueError("Invalid Sohu quote")
        sohu = verify_panel(expected, [(r[0], r[1], r[6], r[5], r[2], r[8]) for r in result["hq"]], prices)
        diffs = [abs(sohu[d][-1] * 10000 - Decimal(str(r["turnover_cny_reported"])))
                 for d, r in expected.items()]
        prefix = "sz_probe_" if symbol == "159901" else "sh_"
        counts.update({prefix + "sohu_ohlc_equal": len(sohu), prefix + "sohu_exact": diffs.count(0),
                       prefix + "sohu_above_5_cny": sum(x > 5 for x in diffs)})
    return counts


def check_sse(sse, symbol, expected, sessions):
    if sse["code"] != symbol:
        raise ValueError("Unexpected SSE code")
    prices = ["open", "high", "low", "close"]
    volume = prices + ["volume_shares_reported"]
    exchange = [(f"{str(day)[:4]}-{str(day)[4:6]}-{str(day)[6:]}", *values)
                for day, *values in sse["kline"] if 20240101 <= day <= 20241231]
    verify_panel(expected, exchange, volume + ["turnover_cny_reported"])
    return {"sse_ohlcv_amount_equal": len(expected), "sse_no_bar": sessions - len(expected)}


def audit(root, cfg, directory, *, pinned=True):
    import pyarrow.parquet as pq

    inventory = digest(directory, cfg["codes"])
    if pinned and inventory != cfg["sha256"]:
        raise ValueError("Changed sample evidence")
    registry = read(root / "config/datasets.json")["datasets"]

    def files(key):
        return read(root / registry[key]["manifest"])["files"]

    def parquet(key):
        item, = [i for i in files(key) if i["path"].endswith(".parquet")]
        path = root / item["path"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("Changed " + key)
        return pq.read_table(path).to_pylist()

    known = {f["symbol"] for f in files("etf_daily")}
    pool = sorted(parquet("etf_universe"), key=lambda r: (r["ipo_date"], r["code"]))
    sample = [r["code"] for p in ("sh", "sz") for r in
              [x for x in pool if x["code"].startswith(p + ".") and x["symbol"] not in known][:10]]
    if len(set(sample)) != 20 or sample != cfg["codes"]:
        raise ValueError("Sample selection changed")
    calendar = {p: [str(r["calendar_date"]) for r in parquet(key) if r["is_scheduled_open"]
                    and cfg["start"] <= str(r["calendar_date"]) <= cfg["end"]]
                for p, key in (("sh", "sse_calendar"), ("sz", "szse_calendar"))}
    funds = []
    extra = {}
    for code in sample:
        raw = read(directory / (code + ".json"))
        rows = normalize_rows(raw["fields"], raw["rows"], code, cfg["start"], cfg["end"])
        quote = read(directory / (code + ".qq"))
        if quote["code"] != 0 or raw["code"] != code:
            raise ValueError("Invalid quote or code")
        reference = quote["data"][code.replace(".", "")]["day"]
        notes = compare(rows, reference, calendar[code[:2]])
        if pinned and (code.startswith("sh.") or code == "sz.159901"):
            for key, count in supplement(directory, code[3:], rows, cfg).items():
                extra[key] = extra.get(key, 0) + count
        events, splits = actions((directory / (code + ".html")).read_text(encoding="utf-8"), code[3:], cfg)
        active = [r for r in rows if r["provider_trade_status"]]
        _, checked, residuals = reconcile(active, events, splits)
        funds.append(dict(code=code, sessions=len(rows) - 1, active=len(active) - 1, quotes=len(reference),
                          issues={k: v for k, v in notes.items() if v}, events=[r["trade_date"] for r in checked],
                          preclose_conflicts=[r["trade_date"] for r in residuals]))
    totals = {key: sum(f[key] for f in funds) for key in ("sessions", "active", "quotes")}
    for key in ("events", "preclose_conflicts"):
        totals[key] = sum(len(f[key]) for f in funds)
    for key in notes:
        totals[key] = sum(len(f["issues"].get(key, [])) for f in funds)
    totals["no_observed_conflicts"] = sum(not f["issues"] and not f["preclose_conflicts"] for f in funds)
    return dict(period="2024", anchor=cfg["start"], selection=cfg["selection"], sha256=inventory,
                backtest_ready=False, registered_changes=0, limits=cfg["limits"], totals=totals, funds=funds,
                supplement=dict(counts=extra, coverage=cfg["supplement"]["coverage"],
                                inventory_sha256=hashlib.sha256(json.dumps(cfg["supplement"]["sha256"],
                                    sort_keys=True).encode()).hexdigest()) if pinned else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--capture", action="store_true", help="Request a separate sample, never replace the original")
    args = parser.parse_args()
    root = args.root.resolve()
    cfg = read(root / "config/pilot-etfs.json")
    directory = root / cfg["cache"]
    target = root / "reports/pilot-etfs.json"
    if args.capture:
        directory = directory.parent / now().replace(":", "-")
        capture(directory, cfg)
        target = directory / "report.json"
    report = audit(root, cfg, directory, pinned=not args.capture)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(target, report["totals"])


if __name__ == "__main__":
    main()
