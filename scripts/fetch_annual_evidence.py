"""Collect the missing 2023/2025 calendar and independent ETF price evidence."""
from datetime import date, timedelta
from pathlib import Path
import socket
import sys

import baostock as bs
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid_quant.etf_data import CODES
from hybrid_quant.market_inputs import save, sha
from hybrid_quant.annual import catalog, WINDOWS
from hybrid_quant.dividends import verify_pdf


def collect(root):
    root.mkdir(parents=True, exist_ok=True)
    socket.setdefaulttimeout(20)
    for year, start in WINDOWS.items():
        if year == 2024:
            continue  # Reuse the original pilot sources.
        end = f"{year}-12-31"
        for code in CODES:
            path = root / f"{year}_{code}.qq"
            if path.exists():
                continue
            url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh{code},day,{start},{end},500,"
            resp = requests.get(url, timeout=(8, 25), allow_redirects=False)
            resp.raise_for_status()
            rows = resp.json()["data"]["sh" + code]["day"]
            if not rows or rows[0][0] < start or not rows[-1][0].startswith(f"{year}-12-"):
                raise ValueError("Invalid ETF range")
            with path.open("xb") as handle:
                handle.write(resp.content)
            print(path.name, len(rows), rows[0][0], rows[-1][0], sha(path), flush=True)
    (root / "pdf").mkdir(exist_ok=True)
    for row in catalog():
        path = root / "pdf" / (row["sha256"] + ".pdf")
        if path.exists():
            verify_pdf(row, path.read_bytes())
            continue
        resp = requests.get(row["source_url"], timeout=(8, 25), allow_redirects=False)
        resp.raise_for_status()
        verify_pdf(row, resp.content)
        with path.open("xb") as handle:
            handle.write(resp.content)
    if (root / "calendar.json").exists():
        return
    if bs.login().error_code != "0":
        raise RuntimeError("Could not retrieve calendar")
    try:
        start, end = date(2022, 9, 23), date(2025, 12, 31)
        query = bs.query_trade_dates(start_date=str(start), end_date=str(end))
        calendar = []
        while query.error_code == "0" and query.next():
            calendar.append(dict(zip(query.fields, query.get_row_data(), strict=True)))
        if (query.error_code != "0" or len(calendar) != (end-start).days+1
                or any(row["calendar_date"] != str(start + timedelta(days=i))
                       or row["is_trading_day"] not in ("0", "1") for i, row in enumerate(calendar))):
            raise ValueError("Incomplete BaoStock calendar")
        save(root / "calendar.json", calendar)
        print("Calendar dates", len(calendar))
    finally:
        bs.logout()


if __name__ == "__main__":
    collect(Path("data/research/annual"))
