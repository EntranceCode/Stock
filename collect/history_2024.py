"""Collect calendar and dated stock rosters separately from the frozen market cache."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import socket
from uuid import uuid4

import baostock as bs

ROOT = Path(__file__).resolve().parents[1]
START, END = "2023-09-01", "2024-12-31"
STOCK = re.compile(r"^(sh\.(60|68)|sz\.(00|30))\d{4}$")


def rows(query):
    seen = 0
    while query.error_code == "0" and query.next():
        seen += 1
        if seen > 30000:
            raise ValueError("Unexpected roster pagination")
        yield dict(zip(query.fields, query.get_row_data(), strict=True))
    if query.error_code != "0" or len(query.data) == int(query.per_page_count):
        raise ValueError(query.error_msg)


def collect(root):
    socket.setdefaulttimeout(25)
    folder = root / "data/history_2024" / uuid4().hex[:12]
    folder.mkdir(parents=True)
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock login failed")
    try:
        days = list(rows(bs.query_trade_dates(start_date=START, end_date=END)))
        if [x["calendar_date"] for x in days] != [
                str(date.fromisoformat(START) + timedelta(days=i))
                for i in range((date.fromisoformat(END) - date.fromisoformat(START)).days + 1)]:
            raise ValueError("Incomplete calendar")
        sessions = [x["calendar_date"] for x in days if x["is_trading_day"] == "1"]
        if any(x["is_trading_day"] not in ("0", "1") for x in days):
            raise ValueError("Unknown trading day")
        anchors = [next(d for d in sessions if d.startswith(f"2024-{month:02d}")) for month in (1, 4, 7, 10)]
        snapshots = {}
        (folder / "calendar.json").write_text(json.dumps(dict(source="baostock", sessions=sessions,
            snapshots={}, retrieved=datetime.now(timezone.utc).isoformat())), encoding="utf-8")
        print(folder, flush=True)
        for day in anchors + [END]:
            print("Requesting", day, flush=True)
            records = [r for r in rows(bs.query_all_stock(day=day)) if STOCK.fullmatch(r["code"])]
            if not records or len({x["code"] for x in records}) != len(records):
                raise ValueError("Missing or duplicated roster on " + day)
            snapshots[day] = {r["code"]: r["tradeStatus"] for r in records}
            (folder / (day + ".json")).write_text(json.dumps(snapshots[day]), encoding="utf-8")
            print(day, len(records), flush=True)
        payload = dict(source="baostock", retrieved=datetime.now(timezone.utc).isoformat(),
                       sessions=sessions, snapshots=snapshots)
        (folder / "history.json").write_text(json.dumps(payload), encoding="utf-8")
        print(folder)
    finally:
        bs.logout()


if __name__ == "__main__":
    collect(ROOT)
