"""Reproduce one 000545 Q1 correction. No factors or registered rows are written."""
import argparse
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "scripts")]
from scripts.build_daily_window import checked, require

FOLDER = "data/external/pilot_vintages/000545_2023Q1"
CONFIG = "config/pilot-vintages.json"
CODE, PERIOD = "000545", "2023-03-31"
LABEL = "归属于上市公司股东的净利润"
Q1 = "本报告期上年同期本报告期比上年同期增减"
ANNUAL = "分季度主要会计数据单位：元第一季度第二季度第三季度第四季度"


def evidence(path, download, fetch, validate):
    """Cache only validated responses. Never overwrite earlier evidence."""
    if not path.exists() and download:
        data = fetch()
        validate(data)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(data)
    data = path.read_bytes()
    validate(data)
    return data


def publication_day(body, spec):
    from fetch_financial_originals import STATIC, publication
    row, = [r for r in json.loads(body)["announcements"]
            if r["announcementId"] == Path(spec["url"]).stem]
    require(row["secCode"] == CODE and row["orgId"] == "gssz0000545"
            and row["announcementTime"] == spec["announcement_time_ms"]
            and row["announcementTitle"] == spec["title"]
            and STATIC + row["adjunctUrl"] == spec["url"], "Unexpected announcement identity")
    return date.fromisoformat(publication(row)["publication_date"])


def document(root, spec, download):
    import pymupdf
    import requests
    from fetch_financial_originals import QUERY
    _, day, doc_id = re.fullmatch(
        r"(https://static\.cninfo\.com\.cn)/finalpage/(\d{4}-\d\d-\d\d)/(\d+)\.PDF", spec["url"]
    ).groups()
    folder = (root / FOLDER).resolve()
    require(folder.is_relative_to(root), "Invalid cache path")

    def request(url, **kwargs):
        response = requests.request("POST" if kwargs else "GET", url, timeout=(8, 30),
                                    headers={"Referer": "https://www.cninfo.com.cn/",
                                             "User-Agent": "Mozilla/5.0"}, **kwargs)
        response.raise_for_status()
        return response.content

    form = dict(stock="000545,gssz0000545", tabName="fulltext", pageSize=30, pageNum=1,
                column="szse", seDate=f"{day}~{day}", sortName="time", sortType="asc", isHLtitle="false")
    body = evidence(folder / f"{day}.body", download, lambda: request(QUERY, data=form),
                    lambda data: publication_day(data, spec))
    pdf = evidence(folder / f"{doc_id}.pdf", download, lambda: request(spec["url"]),
                   lambda data: require(sha256(data).hexdigest() == spec["sha256"], "PDF changed"))
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        cover = re.sub(r"\s+", "", doc[0].get_text())
        require(f"证券代码：{CODE}证券简称：金浦钛业" in cover, "Wrong issuer")
        pages = [doc[n - 1].get_text() for n in spec["pages"]]
    return publication_day(body, spec), cover, pages


def amount(page, section="", annual=False):
    """Only the first column under the reviewed header, with explicit CNY units."""
    page = re.sub(r"\s+", "", page)
    header = ANNUAL if annual else Q1
    require(page.count(header) == 1, "Missing or ambiguous column header")
    prefix, table = page.split(header)
    require(section in prefix, "Wrong correction section")
    label = LABEL if annual else LABEL + "（元）"
    require(table.count(label) == 1, "Missing or ambiguous attributable income")
    cell = table.split(label)[1]
    match = re.match(r"-?\d{1,3}(?:,\d{3})*\.\d{2}", cell)
    require(match is not None, "Missing first-column amount")
    return Decimal(match.group().replace(",", ""))


def reconcile(docs):
    first, cover, (original,) = docs["first"]
    change, notice, (before, after) = docs["change"]
    revised, revision, (updated,) = docs["revised"]
    year, summary, (breakdown,) = docs["year"]
    require(first < change == revised < year, "Invalid disclosure chronology")
    require("2023年第一季度报告" in cover and "更正" not in cover
            and "关于2023年第一季度报告的更正公告" in notice
            and f"{first.year}年{first.month}月{first.day}日披露了《2023年第一季度报告》" in notice
            and "2023年第一季度报告（更正后）" in revision
            and "2023年年度报告摘要" in summary, "Report identity or date mismatch")
    old, new = amount(original), amount(updated)
    require(old == amount(before, "1、更正前") and new == amount(after, "2、更正后")
            and new == amount(breakdown, annual=True) and old != new, "Conflicting correction")
    return [(first, old), (change, new)]


def known_on(versions, day):
    """Date-only disclosures are excluded for the entire publication day."""
    return next((value for published, value in reversed(versions) if published < day), None)


def snapshot(root, versions):
    import pyarrow.parquet as pq
    from io import BytesIO
    from hybrid_quant.snapshot_series import _inside, _entry_path

    datasets = json.loads((root / "config/datasets.json").read_bytes())["datasets"]

    def rows(key, digest, symbol=None):
        manifest = _inside(root, Path(datasets[key]["manifest"]))
        entry, = [e for e in json.loads(manifest.read_bytes())["files"]
                  if not symbol or e["symbol"] == symbol]
        raw = checked(root, _entry_path(manifest, entry), entry[digest])
        return pq.read_table(BytesIO(raw)).to_pylist()

    first, old = versions[0]
    _, new = versions[1]
    row, = [r for r in rows("financials", "output_sha256", CODE)
            if r["SECURITY_CODE"] == CODE and str(r["REPORT_DATE"])[:10] == PERIOD]
    timeline = rows("financial_availability_rows", "sha256")
    status, = [r for r in timeline if r["symbol"] == CODE and str(r["report_date"]) == PERIOD]
    require(str(row["NOTICE_DATE"])[:10] == str(status["available_at"]) == first.isoformat()
            and str(row["UPDATE_DATE"])[:10] == str(status["provider_update_date"]),
            "Snapshot dates disagree")
    require(status["update_classification"] == "snapshot_unverified",
            "Check the registered treatment of corrected reports")
    stored = Decimal(str(row["PARENTNETPROFIT"]))
    return dict(notice_date=first.isoformat(), update_date=str(status["provider_update_date"]),
                observed_update=status["observed_update"], classification=status["update_classification"],
                matches_original=stored == old, matches_revision=stored == new,
                classification_counts=dict(Counter(r["update_classification"] for r in timeline)),
                observed_update_counts=dict(Counter(r["observed_update"] for r in timeline)))


def audit(root, download=False):
    config = json.loads(checked(root, CONFIG, sha256((PROJECT / CONFIG).read_bytes()).hexdigest()))
    versions = reconcile({k: document(root, v, download) for k, v in config.items()})
    one_day = timedelta(days=1)
    probes = {str(d): known_on(versions, d) for day, _ in versions for d in (day, day + one_day)}
    return dict(symbol=CODE, period=PERIOD, field="PARENTNETPROFIT", unit="CNY",
                sources=CONFIG, publication_precision="date_only",
                known_from_next_calendar_day=probes, revision_delta=versions[1][1] - versions[0][1],
                snapshot=snapshot(root, versions), complete_revision_history_verified=False,
                professional_api="not_tested", registered_changes=0, backtest_ready=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT)
    parser.add_argument("--download", action="store_true", help="Fetch missing public evidence only")
    args = parser.parse_args()
    root = args.root.resolve()
    report = audit(root, args.download)
    path = root / "reports/pilot-vintages.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8", newline="\n")
    print(report["symbol"], report["period"], report["snapshot"]["classification"])


if __name__ == "__main__":
    main()
