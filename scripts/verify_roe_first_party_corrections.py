"""Check first-party CNINFO filings for a corrected 2018H1 report of 600265.

The snapshot's ROEJQ (-55.28) and the single original interim report (-54.74)
disagree, and prior third-source work could not arbitrate it. This queries the
official CNINFO disclosure archive with the *symbol-specific* orgId recovered
from an already-captured first-party query (never guessed), enumerates every
interim-report version and every correction/revision/update filing in a bounded
window, and records whether a company-issued corrected filing exists.

Every HTTP response body and its metadata is captured with sha256. The orgId is
provenance-checked against the cached evidence. No snapshot, comparison, or gate
is modified; absence of a filing is bounded to CNINFO as of retrieval time.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

import requests

from fetch_http_reference import new_snapshot_directory, save_json_once

PROJECT = Path(__file__).resolve().parents[1]
CHINA = timezone(timedelta(hours=8))
QUERY = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC = "https://static.cninfo.com.cn/"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.cninfo.com.cn/"}
# The orgId is taken from a first-party query that already succeeded and was
# archived with its request form. It is validated against the symbol below.
DEFAULT_ORG_ID_EVIDENCE = (
    PROJECT / "data/external/financial_originals/20261012T125432Z_56b69c82"
    / "raw/600265_reports_001.http.json")
INTERIM_CATEGORY = "category_bndbg_szsh"
INTERIM_PATTERN = re.compile(r"(20\d{2})\s*年?\s*(半年度|半年报|中期报告)")
CORRECTION_MARK = re.compile(r"更正|修订|更新|补充|重新披露")
MENTIONS_INTERIM = re.compile(r"半年度|半年报|中期报告")


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def clean_title(title: str) -> str:
    return re.sub(r"<[^>]+>", "", title or "").strip()


def publication(row):
    """Verify the epoch date against the official attachment directory path."""
    epoch = row.get("announcementTime")
    if type(epoch) is not int or epoch < 0:
        raise ValueError("Missing announcement epoch")
    day = datetime.fromtimestamp(epoch / 1000, CHINA).date().isoformat()
    path_match = re.search(r"finalpage/(\d{4}-\d{2}-\d{2})/", row.get("adjunctUrl", ""))
    if not path_match or path_match[1] != day:
        raise ValueError("Publication date differs from official attachment directory")
    return day, "https://static.cninfo.com.cn/" + row["adjunctUrl"]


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
    return org_id, {
        "path": str(path), "sha256": sha(path), "stock_field": stock,
        "archived_response_body_sha256": doc.get("response_body_sha256"),
        "archived_url": doc.get("url"),
    }


def is_target_interim(title: str, year: int) -> bool:
    match = INTERIM_PATTERN.search(clean_title(title))
    return bool(match and match.group(1) == str(year))


def has_correction_mark(title: str) -> bool:
    return bool(CORRECTION_MARK.search(clean_title(title)))


def classify_filings(rows, year: int):
    """Split first-party filings into target interim versions and candidates."""
    interim, correction_candidates, unrelated_corrections = [], [], []
    for row in rows:
        title = clean_title(row.get("title", ""))
        item = {
            "announcement_id": row.get("announcement_id"),
            "title": title,
            "publication_date": row.get("publication_date"),
            "url": row.get("url"),
        }
        marked = has_correction_mark(title)
        if is_target_interim(title, year):
            item["is_correction_marked"] = marked
            interim.append(item)
            if marked:
                correction_candidates.append(item)
        elif marked and MENTIONS_INTERIM.search(title):
            # A standalone correction may not restate the report year in its
            # title; flag it rather than silently excluding it.
            correction_candidates.append(item)
        elif marked:
            unrelated_corrections.append(item)
    return {
        "target_interim_versions": interim,
        "correction_candidates": correction_candidates,
        "unrelated_corrections": unrelated_corrections,
    }


def decide(classification):
    """Fail-closed: only a found first-party filing can allow re-arbitration."""
    if classification["correction_candidates"]:
        return "first_party_correction_candidate_found_manual_review_required"
    if not classification["target_interim_versions"]:
        return "no_first_party_interim_filing_found_cannot_conclude"
    return "no_first_party_corrected_filing_for_target_period"


class Capture:
    def __init__(self, output: Path):
        self.output = output
        (output / "raw").mkdir()

    def request(self, key, form):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError("Invalid response evidence key")
        response = requests.post(QUERY, data=form, headers=HEADERS, timeout=(15, 50))
        body = self.output / "raw" / (key + ".body")
        with body.open("xb") as stream:
            stream.write(response.content)
        evidence = {
            "method": "POST", "url": QUERY, "response_url": response.url,
            "request_form": form, "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "status_code": response.status_code, "response_headers": dict(response.headers),
            "response_body_path": str(body), "response_body_sha256": sha(body),
            "response_body_bytes": len(response.content),
        }
        path = self.output / "raw" / (key + ".http.json")
        save_json_once(path, evidence)
        response.raise_for_status()
        return response.json(), {"path": str(path), "sha256": sha(path), **evidence}


def collect_pages(capture, symbol, org_id, column, start, end, query_name, extra):
    result, seen, page, advertised = [], set(), 1, None
    while True:
        form = {
            "stock": f"{symbol},{org_id}", "tabName": "fulltext", "pageSize": 30,
            "pageNum": page, "column": column, "seDate": f"{start}~{end}",
            "sortName": "time", "sortType": "asc", "isHLtitle": "false",
        }
        form.update(extra)
        payload, evidence = capture.request(f"{query_name}_{page:03}", form)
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
            day, url = publication(row)
            result.append({
                "announcement_id": aid,
                "title": clean_title(row.get("announcementTitle", "")),
                "publication_date": day,
                "url": url,
                "announcement_time_raw_ms": row.get("announcementTime"),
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
    parser.add_argument("--year", type=int, default=2018)
    parser.add_argument("--period", default="2018-06-30")
    parser.add_argument("--snapshot-roe", type=float, default=-55.28)
    parser.add_argument("--original-roe", type=float, default=-54.74)
    parser.add_argument("--start", default="2018-01-01")
    parser.add_argument("--end", default="2020-12-31")
    parser.add_argument("--org-id-evidence", type=Path, default=DEFAULT_ORG_ID_EVIDENCE)
    parser.add_argument("--out", type=Path, default=PROJECT / "reports/roe-first-party-checks")
    args = parser.parse_args(argv)

    org_id, provenance = resolve_org_id(args.org_id_evidence, args.symbol)
    column = "szse" if args.symbol.startswith(("0", "3")) else "sse"
    output = new_snapshot_directory(args.out)
    capture = Capture(output)

    queries = {
        "interim_reports": {"category": INTERIM_CATEGORY},
        "corrections": {"searchkey": "更正"},
        "revisions": {"searchkey": "修订"},
        "updates": {"searchkey": "更新"},
    }
    all_rows, query_info = [], []
    for name, extra in queries.items():
        rows, info = collect_pages(capture, args.symbol, org_id, column,
                                   args.start, args.end, name, extra)
        all_rows.extend(rows)
        query_info.append(info)
        print(name, info["rows"], flush=True)

    # announcementId is globally unique on CNINFO; de-duplicate across queries.
    by_id = {}
    for row in all_rows:
        by_id.setdefault(row["announcement_id"], row)
    classification = classify_filings(by_id.values(), args.year)
    decision = decide(classification)

    if decision == "no_first_party_corrected_filing_for_target_period":
        resolution = (
            "no_company_corrected_filing_exists_for_target_period; "
            "the only first-party version prints the original ROE; "
            "provider value is not a company corrected figure; "
            "maintain_differs_review_required")
    elif decision == "first_party_correction_candidate_found_manual_review_required":
        resolution = (
            "first_party_correction_candidate_found; download_and_reextract_roe_before_arbitrating; "
            "maintain_differs_review_required")
    else:
        resolution = "no_first_party_interim_filing_found; cannot_conclude; maintain_differs_review_required"

    report = {
        "run_id": output.name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": args.symbol,
        "period": args.period,
        "snapshot_roe_same_definition": args.snapshot_roe,
        "original_report_roe_same_definition": args.original_roe,
        "source": "CNINFO official disclosure archive (first-party)",
        "org_id": org_id,
        "org_id_provenance": provenance,
        "query_window": {"start": args.start, "end": args.end, "column": column},
        "queries": query_info,
        "distinct_filings": len(by_id),
        "classification": classification,
        "decision": decision,
        "resolution": resolution,
        "absence_scope": ("Bounded to CNINFO public disclosure directory for this symbol "
                          "and window as of retrieved_at; not a claim that no other channel exists."),
        "readiness_gaps": [
            "provider_value_origin_not_established_by_first_party_filings",
            "first_party_absence_does_not_explain_the_roe_difference",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "snapshot_changed": False,
    }
    save_json_once(output / "check.json", report)
    print(json.dumps({"output": str(output), "decision": decision,
                      "distinct_filings": len(by_id)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
