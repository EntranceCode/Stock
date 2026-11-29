"""Search first-party CNINFO filings for 600265 restatement special announcements.

The weighted-ROE difference (-54.74 printed vs -55.28 stored) and its deducted
twin (-103.64 vs -67.46) both match the later 2019H1 report's prior-year
column, which is candidate evidence of a restatement - but the accounting
nature was never established. This queries the official CNINFO archive with
the symbol-specific orgId recovered from archived first-party evidence for
special-announcement keywords (accounting policy change, prior-period error,
retrospective adjustment, new standards) in a bounded window, downloads each
candidate PDF, and records whether the snapshot figures are printed inside.

A hit records that the issuer printed the snapshot figure in a policy-change
context; it never asserts that a restatement happened or explains why. Every
HTTP response and PDF is captured with sha256. No snapshot, comparison, or
gate is modified; absence is bounded to CNINFO as of retrieval time.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlparse

PROJECT = Path(__file__).resolve().parents[1]
CHINA = timezone(timedelta(hours=8))
QUERY = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC = "https://static.cninfo.com.cn/"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.cninfo.com.cn/"}
DEFAULT_ORG_ID_EVIDENCE = (
    PROJECT / "data/external/financial_originals/20261012T125432Z_56b69c82"
    / "raw/600265_reports_001.http.json")
# Titles that mark an accounting-basis special announcement.
SPECIAL_MARK = re.compile(
    r"会计政策变更|会计差错|前期差错|追溯(调整|重述)|会计准则"
    r"|(新)?(金融工具|收入|租赁)准则|准则(切换|转换)")
# Values whose appearance inside a candidate would tie it to the disputed
# 2018H1 figures (printed originals, snapshot restated values, deducted pair).
DISPUTED_VALUES = ("-54.74", "-55.28", "-103.64", "-67.46")


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def clean_title(title: str) -> str:
    return re.sub(r"<[^>]+>", "", title or "").strip()


def is_special_title(title: str) -> bool:
    return bool(SPECIAL_MARK.search(clean_title(title)))


def publication(row):
    """Verify the epoch date against the official attachment directory path."""
    epoch = row.get("announcementTime")
    if type(epoch) is not int or epoch < 0:
        raise ValueError("Missing announcement epoch")
    day = datetime.fromtimestamp(epoch / 1000, CHINA).date().isoformat()
    path_match = re.search(r"finalpage/(\d{4}-\d{2}-\d{2})/", row.get("adjunctUrl", ""))
    if not path_match or path_match[1] != day:
        raise ValueError("Publication date differs from official attachment directory")
    return day


def resolve_org_id(evidence_path: Path, symbol: str):
    """Recover orgId only from archived first-party request form; never guess."""
    path = Path(evidence_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    stock = (doc.get("request_form") or {}).get("stock")
    if not isinstance(stock, str) or "," not in stock:
        raise ValueError("Archived evidence has no stock=CODE,ORGID request form")
    code, org_id = stock.split(",", 1)
    if code != symbol or not re.fullmatch(r"[A-Za-z0-9_-]+", org_id):
        raise ValueError("Archived orgId does not match the requested symbol; refuse to guess")
    return org_id, {"path": str(path), "sha256": sha(path), "stock_field": stock}


def value_hits(text: str):
    """Which disputed values appear in the extracted text, with context."""
    hits = []
    for value in DISPUTED_VALUES:
        bare = value.lstrip("-").rstrip("%")
        for match in re.finditer(r"-?" + re.escape(bare), text):
            start, end = max(0, match.start() - 40), min(len(text), match.end() + 40)
            hits.append({"value": value, "printed": match.group(0),
                         "context": re.sub(r"\s+", "", text[start:end])})
            break
    return hits


def decide(candidates, pdf_reports):
    """Fail-closed classification; never claims a restatement happened."""
    if not candidates:
        return "no_special_announcement_in_window"
    if not pdf_reports:
        return "candidates_found_but_no_pdf_extracted_manual_review_required"
    if any(report["value_hits"] for report in pdf_reports):
        return "special_announcement_prints_disputed_values_manual_review_required"
    return "special_announcements_found_values_not_printed_manual_review_required"


class Capture:
    def __init__(self, output: Path):
        self.output = output
        (output / "raw").mkdir()
        (output / "pdf").mkdir()

    def save_evidence(self, key, method, url, *, form=None, response=None,
                      destination=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError("Invalid response evidence key")
        evidence = {
            "method": method, "url": url, "request_form": form,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }
        if response is not None:
            body = self.output / "raw" / (key + ".body")
            with body.open("xb") as stream:
                stream.write(response.content)
            evidence.update({
                "response_url": response.url, "status_code": response.status_code,
                "response_headers": dict(response.headers),
                "response_body_path": str(body),
                "response_body_sha256": sha(body),
                "response_body_bytes": len(response.content)})
        if destination is not None:
            evidence.update({"pdf_path": str(destination), "pdf_sha256": sha(destination),
                             "pdf_bytes": destination.stat().st_size})
        path = self.output / "raw" / (key + ".http.json")
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"path": str(path), "sha256": sha(path), **evidence}

    def query(self, key, form):
        import requests
        response = requests.post(QUERY, data=form, headers=HEADERS, timeout=(15, 50))
        evidence = self.save_evidence(key, "POST", QUERY, form=form, response=response)
        response.raise_for_status()
        return response.json(), evidence

    def download(self, key, url):
        import requests
        if urlparse(url).hostname != "static.cninfo.com.cn":
            raise ValueError("Attachment origin differs")
        response = requests.get(url, headers=HEADERS, timeout=(15, 90))
        if not response.content.startswith(b"%PDF-"):
            raise ValueError("Attachment response is not PDF bytes")
        destination = self.output / "pdf" / (key + ".pdf")
        with destination.open("xb") as stream:
            stream.write(response.content)
        return response, self.save_evidence(key, "GET", url, response=response,
                                            destination=destination)


def collect_pages(capture, symbol, org_id, column, start, end, query_name, extra):
    result, seen, page, advertised = [], set(), 1, None
    while True:
        form = {
            "stock": f"{symbol},{org_id}", "tabName": "fulltext", "pageSize": 30,
            "pageNum": page, "column": column, "seDate": f"{start}~{end}",
            "sortName": "time", "sortType": "asc", "isHLtitle": "false",
        }
        form.update(extra)
        payload, evidence = capture.query(f"{query_name}_{page:03}", form)
        total = payload.get("totalAnnouncement")
        if type(total) is not int or total < 0 or total > 10000:
            raise ValueError("Invalid announcement total; refuse unbounded acquisition")
        if advertised is not None and advertised != total:
            raise ValueError("Directory changed during pagination; recapture in a new run")
        advertised = total
        rows = payload.get("announcements") or []
        for row in rows:
            if row.get("secCode") != symbol:
                raise ValueError("Directory includes an unrequested security")
            aid = row.get("announcementId")
            if not isinstance(aid, str) or not aid.isdigit() or aid in seen:
                raise ValueError("Missing or duplicated announcement ID")
            seen.add(aid)
            result.append({
                "announcement_id": aid,
                "title": clean_title(row.get("announcementTitle", "")),
                "publication_date": publication(row),
                "adjunct_url": row.get("adjunctUrl", ""),
                "directory_evidence": {"path": evidence["path"], "sha256": evidence["sha256"]},
            })
        if not payload.get("hasMore"):
            break
        if not rows or page >= 400:
            raise ValueError("Pagination has not completed")
        page += 1
    if len(result) != advertised:
        raise ValueError("Captured rows differ from full announcement count")
    return result, {"query": query_name, "rows": len(result), "pages": page,
                    "advertised_total": advertised, "complete_directory_query": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="600265")
    parser.add_argument("--start", default="2018-01-01")
    parser.add_argument("--end", default="2020-12-31")
    parser.add_argument("--org-id-evidence", type=Path, default=DEFAULT_ORG_ID_EVIDENCE)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/roe-restatement-special-announcements")
    args = parser.parse_args(argv)
    org_id, provenance = resolve_org_id(args.org_id_evidence, args.symbol)
    column = "szse" if args.symbol.startswith(("0", "3")) else "sse"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = args.out / (stamp + "_" + hashlib.sha256(
        (args.symbol + args.start + args.end).encode()).hexdigest()[:8])
    output.mkdir(parents=True)
    capture = Capture(output)

    queries = {
        "policy_change": {"searchkey": "会计政策变更"},
        "error_correction": {"searchkey": "会计差错"},
        "retrospective": {"searchkey": "追溯"},
        "new_standards": {"searchkey": "会计准则"},
    }
    all_rows, query_info = [], []
    for name, extra in queries.items():
        rows, info = collect_pages(capture, args.symbol, org_id, column,
                                   args.start, args.end, name, extra)
        all_rows.extend(rows)
        query_info.append(info)
        print(name, info["rows"], flush=True)

    by_id = {}
    for row in all_rows:
        by_id.setdefault(row["announcement_id"], row)
    candidates = [row for row in by_id.values() if is_special_title(row["title"])]

    pdf_reports = []
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    for row in candidates:
        if not row["adjunct_url"].lower().endswith(".pdf"):
            continue
        key = row["announcement_id"]
        url = urljoin(STATIC, row["adjunct_url"])
        _, evidence = capture.download(key, url)
        pdf_path = Path(evidence["pdf_path"])
        text, pages = "", 0
        with pymupdf.open(pdf_path) as document:
            pages = min(len(document), 30)
            for index in range(pages):
                text += document[index].get_text("text", sort=True)
        pdf_reports.append({
            "announcement_id": key, "title": row["title"],
            "publication_date": row["publication_date"], "url": url,
            "pdf_sha256": evidence["pdf_sha256"],
            "text_pages_scanned": pages,
            "mentions_basis_change": bool(re.search(
                r"追溯|会计政策变更|会计差错|新金融工具准则", text)),
            "value_hits": value_hits(text),
        })

    decision = decide(candidates, pdf_reports)
    report = {
        "run_id": output.name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": args.symbol,
        "disputed_figures": {"weighted_roe_printed_vs_stored": ("-54.74", "-55.28"),
                             "deducted_roe_printed_vs_stored": ("-103.64", "-67.46")},
        "source": "CNINFO official disclosure archive (first-party)",
        "org_id": org_id, "org_id_provenance": provenance,
        "query_window": {"start": args.start, "end": args.end, "column": column},
        "queries": query_info,
        "distinct_filings": len(by_id),
        "special_candidates": candidates,
        "pdf_reports": pdf_reports,
        "decision": decision,
        "resolution": (
            "evidence_recorded_only; the accounting nature of the difference stays "
            "unverified; maintain_differs_review_required"),
        "absence_scope": ("Bounded to CNINFO public disclosure directory for this symbol "
                          "and window as of retrieved_at; not a claim that no other channel exists."),
        "gate_action": "unchanged",
        "backtest_ready": False,
        "snapshot_changed": False,
    }
    (output / "check.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "decision": decision,
                      "candidates": len(candidates),
                      "pdf_reports": len(pdf_reports)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
