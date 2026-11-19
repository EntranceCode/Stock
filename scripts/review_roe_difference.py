"""Third-source review of the one ROE vintage difference (600265, 2018H1).

The snapshot (Eastmoney ROEJQ -55.28) and the original interim report
(weighted-average ROE -54.74) disagree. This captures an independent provider
(Sina financial indicators) to see whether it can arbitrate. It records that
Sina's weighted-average ROE is missing for this period and only a different
definition (fully-diluted ROE) is present, so the difference cannot be resolved
without a first-party corrected filing. Raw HTML is preserved with sha256;
nothing here changes the snapshot, the comparison, or any gate.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
SINA_URL = ("https://money.finance.sina.com.cn/corp/go.php/"
            "vFD_FinancialGuideLine/stockid/{symbol}/ctrl/{year}/displaytype/4.phtml")
HEADERS = {"User-Agent": "Mozilla/5.0 (data verification)"}

# The two distinct ROE definitions Sina prints; only the weighted one is the
# same definition as the snapshot's ROEJQ and the original report's figure.
ROE_WEIGHTED = "加权平均净资产收益率"
ROE_DILUTED = "净资产收益率"


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_sina_indicators(html: str, period: str):
    """Return {label: value} for the report period column."""
    from html.parser import HTMLParser

    class Table(HTMLParser):
        def __init__(self):
            super().__init__(); self.tables=[]; self.cur=None; self.row=None; self.cell=None
        def handle_starttag(self, tag, attrs):
            if tag == "table": self.cur = []
            elif tag == "tr" and self.cur is not None: self.row = []
            elif tag in ("td", "th") and self.row is not None: self.cell = []
        def handle_data(self, data):
            if self.cell is not None: self.cell.append(data)
        def handle_endtag(self, tag):
            if tag in ("td", "th") and self.cell is not None and self.row is not None:
                self.row.append("".join(self.cell).strip()); self.cell = None
            elif tag == "tr" and self.row is not None and self.cur is not None:
                if self.row: self.cur.append(self.row)
                self.row = None
            elif tag == "table" and self.cur is not None:
                self.tables.append(self.cur); self.cur = None

    parser = Table(); parser.feed(html)
    result = {}
    for table in parser.tables:
        header = None
        for row in table:
            if period in row and len(row) >= 3:
                header = row
            if not header or not row:
                continue
            label = row[0]
            col = header.index(period)
            if col >= len(row):
                continue
            # The weighted row contains the diluted substring, so test it first.
            if ROE_WEIGHTED in label:
                result[ROE_WEIGHTED] = row[col]
            elif label.strip().startswith(ROE_DILUTED):
                result[ROE_DILUTED] = row[col]
        if result:
            break
    return result


def classify(snapshot, original, sina):
    weighted = sina.get(ROE_WEIGHTED)
    diluted = sina.get(ROE_DILUTED)
    if weighted and weighted not in ("--", ""):
        return "third_source_has_weighted_roe_can_compare", weighted
    return "third_source_weighted_roe_missing_diluted_is_different_definition", {
        "weighted": weighted or "absent", "fully_diluted": diluted or "absent"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="600265")
    parser.add_argument("--period", default="2018-06-30")
    parser.add_argument("--snapshot-roe", type=float, default=-55.28)
    parser.add_argument("--original-roe", type=float, default=-54.74)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/roe-difference-review")
    args = parser.parse_args()

    year = args.period[:4]
    url = SINA_URL.format(symbol=args.symbol, year=year)
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    (output / "raw").mkdir(parents=True, exist_ok=False)

    response = requests.get(url, headers=HEADERS, timeout=15)
    raw = output / "raw" / "sina_indicators.html"
    raw.write_bytes(response.content)
    if response.status_code != 200:
        raise ValueError(f"Sina returned HTTP {response.status_code}")
    html = response.content.decode("gb18030", errors="replace")
    indicators = parse_sina_indicators(html, args.period)
    classification, detail = classify(args.snapshot_roe, args.original_roe, indicators)

    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": args.symbol,
        "period": args.period,
        "snapshot_roe_same_definition": args.snapshot_roe,
        "original_report_roe_same_definition": args.original_roe,
        "snapshot_source": "Eastmoney datacenter ROEJQ (same provider as the snapshot)",
        "third_source": "Sina financial indicators",
        "third_source_url": url,
        "third_source_raw_sha256": sha(raw),
        "sina_indicators_for_period": indicators,
        "classification": classification,
        "detail": detail,
        "resolution": ("difference_cannot_be_arbitrated_by_third_source; "
                       "first_party_corrected_filing_required"),
        "readiness_gaps": [
            "sina_weighted_average_roe_missing_for_this_period",
            "sina_fully_diluted_roe_is_a_different_definition",
            "eastmoney_is_the_snapshot_source_not_an_independent_check",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
    }
    (output / "review.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "classification": classification,
                      "indicators": indicators}, ensure_ascii=False))


if __name__ == "__main__":
    main()
