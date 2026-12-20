"""Create, verify or restore a local Stock evidence archive. No network or in-place restore."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import sys
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.register_evidence_dataset import audit_registry, inside

INDEX = "archive-index.json"
LEGACY = "stock.local-evidence.v1"
VERSION = "stock.local-evidence.v2"
FUNDS = "data/etf_2024/cfe09f08c82e"
REPORTS = ("reports/security-reference-audit.json", "reports/missing-retired-prices.json")
TREES = ("data/cninfo", "data/history_2024", "data/normalized", "data/external", "data/research", "reports/research",
         "reports/source-verification")
SUFFIXES = {".parquet", ".json", ".jsonl", ".pdf", ".qq", ".sina", ".body",
            ".html", ".csv", ".xlsx", ".xls", ".md"}


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def safe_name(name):
    # Reject ambiguous paths, Windows device names, alternate streams and traversal.
    parts = name.split("/")
    reserved = getattr(os.path, "isreserved", lambda part: PureWindowsPath(part).is_reserved())
    if (not name.isascii() or "\\" in name or ":" in name or any(
            p in ("", ".", "..") or p.endswith((" ", ".")) or reserved(p)
            or any(ord(c) < 32 or c in '<>"|?*' for c in p) for p in parts)):
        raise ValueError(f"Invalid archive name: {name!r}")
    return name


def source_roots(root, registry):
    """Read historical provenance as text. Never open a directory from a source record."""
    datasets = registry["datasets"]
    quotes = read(inside(datasets["stock_daily"]["manifest"], root))["files"]
    parts = read(inside(datasets["stock_status_reference"]["manifest"], root))["source_partitions"]
    quote = Path(quotes[0]["source"])
    part = Path(parts[0]["path"])
    if not quote.is_absolute() or not part.is_absolute() or quote.parent.name != "stocks":
        raise ValueError("Unexpected historical input layout")
    lab = part.parents[3]
    if lab.name == "ext2005root":
        lab = lab.parents[1]
    return {"project": str(root), "lab": str(lab), "quotes": str(quote.parents[1])}


def local_input(path, original, base, is_quote):
    rel = Path(path).relative_to(original)
    prefixes = (("stocks",),) if is_quote else (("data", "raw"), ("data", "ext2005root", "data", "raw"))
    expected_parent = rel.parts[:-1] if is_quote else rel.parts[:-2]
    if (expected_parent not in prefixes or ".." in rel.parts or rel.suffix != ".parquet"
            or (not is_quote and not rel.parent.name.startswith("year="))):
        raise ValueError(f"Unexpected historical input: {rel}")
    src = base / rel
    if inside(src, base) != src:
        raise ValueError(f"Redirected historical input: {rel}")
    return rel, src


def sources(root, lab, raw, registry, origins):
    for tree in TREES:
        for folder, _, names in os.walk(root / tree, onerror=raise_io):
            for name in sorted(names):
                path = Path(folder) / name
                if path.suffix.lower() in SUFFIXES:
                    yield path.relative_to(root).as_posix(), path, root, None
    for path in sorted((root / "config").glob("*.json")):
        yield path.relative_to(root).as_posix(), path, root, None
    for rel in (*REPORTS, "docs/annual-results.json", "reports/readiness/latest.json"):
        yield rel, root / rel, root, None

    if "first_bar_review" in registry:
        name = "reports/first-bar-review.json"
        yield name, root / name, root, registry["first_bar_review"]["sha256"]

    # Only import the named, previously hashed raw inputs. Never traverse a sibling repository.
    datasets = registry["datasets"]
    for key, field, path_key, hash_key, base, prefix in (
        ("stock_daily", "files", "source", "source_sha256", raw, "quotes"),
        ("stock_status_reference", "source_partitions", "path", "sha256", lab, "lab"),
    ):
        manifest = read(inside(datasets[key]["manifest"], root))
        for item in manifest[field]:
            rel, src = local_input(item[path_key], origins[prefix], base, prefix == "quotes")
            if not item[hash_key]:
                raise ValueError(f"Unexpected raw input: {src}")
            name = ("data/quotes/" if prefix == "quotes" else "") + rel.as_posix()
            yield name, src, base, item[hash_key]
    from hybrid_quant.etf_data import CODES
    for code in CODES:
        for suffix in (".sina", ".qq"):
            rel = f"{FUNDS}/{code}{suffix}"
            yield rel, lab / rel, lab, None
    for file in sorted((lab / FUNDS).iterdir()):
        if file.suffix == ".pdf" or file.name == "sources.json":
            yield file.relative_to(lab).as_posix(), file, lab, None


def raise_io(error):
    raise error


def create(root, lab, raw):
    root, lab, raw = (p.resolve(strict=True) for p in (root, lab, raw))
    path = root / "config/datasets.json"
    initial = path.read_bytes()
    config = json.loads(initial)
    origins = source_roots(root, config)
    manifests = {k: inside(v["manifest"], root) for k, v in config["datasets"].items()}
    before = {p.relative_to(root).as_posix(): file_hash(p) for p in manifests.values()}
    audit = audit_registry(root)
    if not audit["passed"]:
        raise ValueError("Registry failed verification. Run scripts/register_evidence_dataset.py --check-all")
    print(f"Verified {len(manifests)} inventories, {audit['verified_files']} entries", flush=True)
    destination = inside(root / "backups", root)
    destination.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = destination / f"stock-{stamp}-{uuid4().hex[:8]}.zip"
    pending = archive.with_suffix(".partial")
    files = {}
    seen = set()
    with ZipFile(pending, "x") as output:
        for name, src, base, expected in sources(root, lab, raw, config, origins):
            safe_name(name)
            if name.casefold() in seen or inside(src, base) != src:
                raise ValueError(f"Duplicate or redirected source: {name}")
            seen.add(name.casefold())
            body = src.read_bytes()
            current = digest(body)
            if expected is not None and current != expected:
                raise ValueError(f"Source changed: {name}")
            files[name] = current
            output.writestr(name, body)
        if (path.read_bytes() != initial or files["config/datasets.json"] != digest(initial)
                or any(files.get(n) != h or file_hash(root / n) != h for n, h in before.items())):
            raise ValueError("Registration changed during archive creation")
        for p in manifests.values():
            for item in read(p)["files"]:
                f = inside(p.parent / (item.get("path") or item["output"]), root)
                if files.get(f.relative_to(root).as_posix()) != (item.get("sha256") or item["output_sha256"]):
                    raise ValueError(f"Missing or changed registered data: {f}")
        code = {p.relative_to(root).as_posix(): file_hash(p) for p in (root / "hybrid_quant").glob("*")
                if p.suffix in (".py", ".json")}
        index = dict(schema=VERSION, created=stamp, registry_entries=audit["verified_files"],
                     roots=origins,
                     files=files, code=code)
        output.writestr(INDEX, json.dumps(index, ensure_ascii=False, indent=2).encode())
    checksum = file_hash(pending)
    pending.rename(archive)
    with archive.with_suffix(".sha256").open("x", encoding="ascii") as out:
        out.write(checksum + "\n")
    print(archive, len(files), archive.stat().st_size, checksum, flush=True)
    return archive


def unpack(archive, target=None):
    expected = archive.with_suffix(".sha256").read_text(encoding="ascii").strip()
    if file_hash(archive) != expected:
        raise ValueError("Archive SHA-256 mismatch")
    with ZipFile(archive) as bundle:
        index = json.loads(bundle.read(INDEX))
        files = index["files"]
        if index["schema"] not in (LEGACY, VERSION) or not isinstance(files, dict) or not files:
            raise ValueError("Unsupported archive index")
        names = bundle.namelist()
        if len({safe_name(n).casefold() for n in names}) != len(names) or set(names) != {*files, INDEX}:
            raise ValueError("Archive inventory mismatch")
        for name, checksum in files.items():
            body = bundle.read(name)
            if digest(body) != checksum:
                raise ValueError(f"Content changed: {name}")
            if target is not None:
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as fp:
                    fp.write(body)
    return index


def relocate(target, index):
    """Build local copies of the active manifests, preserving the original bytes in the ZIP."""
    roots = index["roots"]
    replacements = [(roots["project"], target), (roots["quotes"], target / "inputs/quotes"),
                    (roots["lab"], target / "inputs/lab")]
    if index["schema"] == VERSION:
        replacements = [(roots["quotes"], target / "data/quotes"), (roots["lab"], target),
                        (roots["project"], target)]
        replacements.sort(key=lambda pair: len(pair[0]), reverse=True)
    config_path = target / "config/datasets.json"
    datasets = read(config_path)["datasets"]
    paths = [inside(entry["manifest"], target) for entry in datasets.values()]
    paths.extend(target / name for name in REPORTS)
    if "security_metadata" in datasets:
        metadata = read(inside(datasets["security_metadata"]["manifest"], target))
        if metadata.get("report"):
            rel = Path(metadata["report"]).relative_to(roots["project"])
            paths.append(inside(rel, target))
    # A digest changes only if the referenced document itself moved or changed.
    # Stale references are never updated by dataset name.
    documents = {}
    for path in paths:
        name = path.relative_to(target).as_posix()
        old = index["files"][name]
        body = path.read_bytes()
        if digest(body) != old:
            raise ValueError(f"Changed before relocation: {name}")
        documents[old] = json.loads(body)
    hashes = {}
    active = set()

    def convert(value):
        if isinstance(value, dict):
            return {convert(k): convert(v) for k, v in value.items()}
        if isinstance(value, list):
            return [convert(v) for v in value]
        if not isinstance(value, str):
            return value
        if value in documents:
            return rewrite(value)[0]
        for source, dest in replacements:
            if value == source or value.startswith(source + os.sep):
                rel = Path(value).relative_to(source)
                if ".." in rel.parts:
                    raise ValueError("Path traversal in manifest")
                return str(dest / rel)
        return value

    def rewrite(old):
        if old in active:
            raise ValueError("Circular manifest dependency")
        if old not in hashes:
            active.add(old)
            body = json.dumps(convert(documents[old]), ensure_ascii=False, indent=2).encode("utf8")
            hashes[old] = (digest(body), body)
            active.remove(old)
        return hashes[old]

    for path in paths:
        old = index["files"][path.relative_to(target).as_posix()]
        path.write_bytes(rewrite(old)[1])
    return {old: new for old, (new, _) in hashes.items()}


def restore(archive, target):
    """Recover into a fresh directory, never merge files or reuse an existing tree."""
    target = target.resolve()
    if target.exists():
        raise FileExistsError("Choose a new restore directory")
    if not archive.is_file() or not archive.with_suffix(".sha256").is_file():
        raise FileNotFoundError("An archive and its .sha256 file are required")
    target.mkdir(parents=True, exist_ok=False)
    index = unpack(archive, target)
    changes = relocate(target, index)
    result = audit_registry(target)
    if not result["passed"] or result["verified_files"] != index["registry_entries"]:
        raise ValueError("Restored inventory failed verification")
    report = dict(archive_sha256=file_hash(archive), original_roots=index["roots"],
                  original_code=index.get("code", {}),
                  relocated_hashes=changes, audit=result, historical_data_admitted=None)
    (target / "restore-result.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return result


def criterion_results(datasets, project):
    """Compare the evidence and failure reasons too, so a missing file cannot mask a known failure."""
    results = {}
    for dataset in datasets:
        for item in dataset["criteria"]:
            key = item["dataset"], item["criterion"]
            if key in results or item["evidence"] == "evaluation error":
                raise ValueError(f"Duplicate or unevaluable criterion: {key}")
            results[key] = (item["passed"], item["detail"].replace(str(project), "<root>"),
                            item["evidence"].replace(str(project), "<root>"))
    return results


def drill(target):
    """Use current Stock code with recovered data. Never import code from an archive."""
    from hybrid_quant import annual
    from hybrid_quant.dashboard_store import DashboardStore
    from hybrid_quant.data_registry import DatasetRegistry
    from hybrid_quant.market_data import StagedMarketData

    target = target.resolve()
    receipt = read(target / "restore-result.json")
    if not receipt["audit"]["passed"] or target == ROOT:
        raise ValueError("A successful restore into a new directory is required")
    if file_hash(target / "config/readiness-policy.json") != file_hash(ROOT / "config/readiness-policy.json"):
        raise ValueError("Readiness policy differs from the recovered copy")
    # The dashboard records its current check. Keep the archived evaluation separate.
    previous = target / "reports/readiness/archived.json"
    if not previous.exists():
        with previous.open("xb") as out:
            out.write((target / "reports/readiness/latest.json").read_bytes())
    expected = read(previous)
    store = DashboardStore(target)
    market = StagedMarketData(DatasetRegistry(target / "config/datasets.json", target))
    last_dates = {}
    for name, symbol in (("stock_daily", "000001"), ("etf_daily", "sh510300")):
        rows = market.preview_bars(name, symbol, 2)["rows"]
        if len(rows) != 2:
            raise ValueError(f"Missing preview: {name}")
        last_dates[symbol] = rows[-1]["trade_date"]
    overview = store.overview()
    if (overview["warnings"] or not overview["annual_research"] or not overview["research_2024"]
            or overview["admission"]["status"] == "unavailable"
            or any(r["status"] != "available" for r in overview["reports"].values())):
        raise ValueError(f"Incomplete dashboard restoration: {overview['warnings']}")
    rows = criterion_results(overview["datasets"], target)
    if not rows or rows != criterion_results(expected["datasets"], receipt["original_roots"]["project"]):
        raise ValueError("Readiness criteria changed after recovery")
    actual = {key: row[0] for key, row in rows.items()}
    print("Recovered dashboard and readiness:", sum(actual.values()), "/", len(actual), flush=True)
    reference = target / "reports/research/annual" / overview["annual_research"]["run_id"]
    original = read(reference / "manifest.json")["outputs"]
    lab = target if (target / "data/raw").is_dir() else target / "inputs/lab"
    replay = annual.run(lab, target / "data/research/annual", lab / FUNDS, target / "drills")
    if (read(replay / "manifest.json")["outputs"] != original
            or read(replay / "summary.json") != read(target / "docs/annual-results.json")):
        raise ValueError("Annual replay differs from archived results")
    code_changes = [name for name, checksum in receipt.get("original_code", {}).items()
                    if not inside(name, ROOT).is_file() or file_hash(inside(name, ROOT)) != checksum]
    result = dict(archive_sha256=receipt["archive_sha256"], registered=receipt["audit"]["verified_files"],
                  changed_code=code_changes if receipt.get("original_code") else None,
                  latest_dates=last_dates, annual_files_matched=len(original),
                  criteria=len(actual), passed=sum(actual.values()), admission=overview["admission"],
                  failed=[f"{k}.{c}" for (k, c), ok in sorted(actual.items()) if not ok])
    (replay / "drill-result.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("create")
    save.add_argument("--lab-root", type=Path, default=ROOT)
    save.add_argument("--raw-root", type=Path, default=ROOT / "data/quotes")
    check = commands.add_parser("verify")
    check.add_argument("archive", type=Path)
    recover = commands.add_parser("restore")
    recover.add_argument("archive", type=Path)
    recover.add_argument("--to", type=Path, required=True)
    replay = commands.add_parser("drill")
    replay.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            create(ROOT, args.lab_root, args.raw_root)
        elif args.command == "drill":
            drill(args.target)
        elif args.command == "verify":
            index = unpack(args.archive)
            print("Checked files:", len(index["files"]), "registered entries:", index["registry_entries"])
        else:
            report = restore(args.archive, args.to)
            print("Restored and verified:", report["verified_files"], "entries at", args.to)
    except (ValueError, KeyError, OSError, TypeError, BadZipFile) as exc:
        print(f"Archive operation failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
