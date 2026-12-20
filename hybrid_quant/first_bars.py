"""Read a pinned first-bar review. It can only restrict historical observations."""
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

SOURCES = "config/first-bar-sources.json"
REVIEW = "reports/first-bar-review.json"


def checked(root, path, expected):
    path = (root / path).resolve()
    if not path.is_relative_to(root):
        raise ValueError("First-bar evidence outside project")
    body = path.read_bytes()
    if sha256(body).hexdigest() != expected:
        raise ValueError(f"First-bar evidence hash mismatch: {path.name}")
    return body


def load_reviews(registry):
    """Return only reviews for this exact exchange and stock batch, including after relocation."""
    if "first_bar_review" not in registry.config:
        return {}
    root = registry.project_root
    review = json.loads(checked(root, REVIEW, registry.config["first_bar_review"]["sha256"]))
    pins = json.loads(checked(root, SOURCES, review["sources_sha256"]))
    _, meta = registry._manifest("security_metadata")
    _, daily = registry._manifest("stock_daily")
    _, basic = registry._manifest("etf_universe")
    audit = json.loads(checked(root, meta["report"], meta["report_sha256"]))
    listing, = [f for f in meta["files"] if f["dataset"] == "listing_candidates"]
    provider, = [f for f in basic["files"] if Path(f["path"]).name == "query_stock_basic.json"]
    if (review["schema"] != 1 or review["backtest_ready"] is not False
            or not review["as_of"] == registry.config["as_of"] == meta["as_of"] == audit["as_of"]
            or review["metadata_run"] != Path(meta["output"]).name or review["stock_run"] != daily["run_id"]
            or review["listing_sha256"] != listing["sha256"] or review["provider_sha256"] != provider["sha256"]
            or review["exchange_inventory_sha256"] != audit["source_manifest_sha256"]):
        raise ValueError("Stale first-bar evidence")
    checked(root, listing["path"], listing["sha256"])
    checked(root, provider["path"], provider["sha256"])
    files = {entry["symbol"]: entry for entry in daily["files"]}
    cases = review["cases"]
    conflicts = {r["symbol"]: r for r in audit["date_conflicts"]}
    if (len(conflicts) != len(audit["date_conflicts"]) or set(conflicts) != set(cases)
            or len(cases) != meta["coverage"]["listing_date_conflicts"]):
        raise ValueError("Incomplete first-bar review")
    folder = root / pins["directory"]
    paths = {}
    for stock in pins["stocks"].values():
        for key in ("tencent", "sohu", "document"):
            ref = stock[key]
            paths[ref["file"]] = ref["sha256"]
    for ref in pins["disclosures"]:
        paths[ref["file"]] = ref["sha256"]
    for name, digest in paths.items():
        checked(root, folder / name, digest)
    for code, peer in review["local_comparisons"].items():
        if any(peer[k] != files[code][k] for k in ("output_sha256", "source_sha256")):
            raise ValueError(f"Peer evidence mismatch: {code}")
        checked(root, files[code]["output"], peer["output_sha256"])
        checked(root, f"data/quotes/stocks/{code}_daily.parquet", peer["source_sha256"])
    for code, record in cases.items():
        entry, conflict = files[code], conflicts[code]
        source = pins["stocks"][code]
        if (record["source_sha256"] != entry["source_sha256"]
                or record["output_sha256"] != entry["output_sha256"]
                or record["exchange"] != source["exchange"]
                or not record["local_first"] == conflict["local_first"] == entry["start"]
                or not record["listed_on"] == source["listed_on"] == conflict["source_listing"]
                or not record["local_first"] < record["listed_on"] <= record["checked_until"] <= review["as_of"]
                or conflict["source_termination"] is not None):
            raise ValueError(f"First-bar source mismatch: {code}")
        checked(root, entry["output"], record["output_sha256"])
        checked(root, f"data/quotes/stocks/{code}_daily.parquet", record["source_sha256"])
        early = record["pre_listing_dates"]
        differences = [day for dates in record["differences"].values() for day in dates]
        if (not early or early != sorted(set(early)) or early[0] != entry["start"]
                or early[-1] >= record["listed_on"]
                or any(not record["listed_on"] <= d <= record["checked_until"] for d in differences)
                or record["quarantine_through"] != max(early + differences)
                or record["withheld_local_rows"] < len(early)):
            raise ValueError(f"Invalid first-bar quarantine: {code}")
        date.fromisoformat(record["quarantine_through"])
    return cases


def overlaps(record, first_bar):
    """Inclusive. Never skip a bad bar and silently backfill from an earlier session."""
    return first_bar <= date.fromisoformat(record["quarantine_through"])
