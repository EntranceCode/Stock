"""Register an already-archived evidence run into the dataset config.

Design §5.2 computes admission from registered evidence. Several runs built
between 2026-10-11 and 2026-10-19 (SZSE calendar, ETF universe, enriched
daily bars, stock status reference, adjusted prices) were archived with full
per-file hash inventories but never registered, so their criteria could not
even be evaluated - the gate was refusing on registration, not on data.

This script verifies the run's own inventory first - every registered file
exists, its SHA-256 matches, and its row count matches - then adds the dataset
entry to config/datasets.json. It refuses when anything disagrees; a dataset
whose manifest lacks a file inventory is refused with that reason. Already
registered datasets are reported and left untouched.

Usage:
    python -B scripts/register_evidence_dataset.py --dataset szse_calendar --run <run_dir> --check
    python -B scripts/register_evidence_dataset.py --dataset szse_calendar --run <run_dir>
    python -B scripts/register_evidence_dataset.py --list
    python -B scripts/register_evidence_dataset.py --check-all
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inside(path: Path, project_root: Path) -> Path:
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = Path(project_root) / resolved
    resolved = resolved.resolve()
    if not resolved.is_relative_to(Path(project_root).resolve()):
        raise ValueError(f"Registered evidence must stay inside the project: {path}")
    return resolved


def count_records(path: Path) -> int | None:
    """Row count of a registered evidence file, or None when not countable."""
    import pyarrow.parquet as pq

    if path.suffix == ".parquet":
        return pq.read_metadata(path).num_rows
    if path.suffix == ".jsonl":
        with path.open(encoding="utf-8") as stream:
            count = 0
            for line in stream:
                if not isinstance(json.loads(line), dict):
                    raise ValueError(f"Invalid JSONL record in {path}")
                count += 1
            return count
    if path.suffix == ".json":
        value = json.loads(path.read_text(encoding="utf-8"))
        rows = value.get("rows") if isinstance(value, dict) else value
        if isinstance(rows, list):
            return len(rows)
    return None


def verify_run(manifest_path: Path, project_root: Path) -> list[str]:
    """Recompute every registered file hash and row count; return problems."""
    manifest_path = inside(manifest_path, project_root)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    entries = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(entries, list) or not entries:
        return [f"manifest at {manifest_path} registers no file inventory"]
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("invalid file inventory entry")
            continue
        name = entry.get("path") or entry.get("output")
        digest = entry.get("sha256") or entry.get("output_sha256")
        count = entry.get("rows")
        if not isinstance(name, str) or not name or not digest or type(count) is not int or count < 0:
            problems.append("inventory item requires a path, digest and row count")
            continue
        path = inside(manifest_path.parent / name, project_root)
        if path in seen:
            problems.append(f"duplicate inventory file: {path}")
            continue
        seen.add(path)
        if not path.is_file():
            problems.append(f"registered file is missing: {path}")
            continue
        if sha256(path) != digest:
            problems.append(f"hash mismatch: {path}")
            continue
        rows = count_records(path)
        if rows != count:
            problems.append(f"row count mismatch: {path} ({count} registered, {rows} actual)")
    return problems


def register_dataset(project_root: Path, dataset: str, manifest_path: Path,
                     purpose: str | None = None, *, replace: bool = False) -> Path:
    """Add a verified run to the dataset config; refuse anything that disagrees.

    With ``replace`` the entry for an already registered dataset is repointed
    at the new run after it verifies; the older run directory is never touched,
    so the archive keeps both and the config records which one answers now.
    """
    project_root = Path(project_root)
    config_path = project_root / "config/datasets.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if dataset in config["datasets"] and not replace:
        return config_path
    manifest_path = inside(manifest_path, project_root)
    problems = verify_run(manifest_path, project_root)
    if problems:
        raise ValueError(f"{dataset}: run verification failed: " + "; ".join(problems))
    config["datasets"][dataset] = {
        "manifest": manifest_path.relative_to(project_root.resolve()).as_posix(),
        "purpose": purpose or f"registered evidence run {manifest_path.parent.name}",
    }
    config["updated_on"] = datetime.now(timezone.utc).date().isoformat()
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile("w", encoding="utf-8", dir=config_path.parent, delete=False, newline="\n") as stream:
        json.dump(config, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    Path(stream.name).replace(config_path)
    return config_path


def audit_registry(project_root: Path) -> dict:
    """Check each inventory independently, even if another dataset is unusable."""
    config = json.loads((project_root / "config/datasets.json").read_text(encoding="utf-8"))
    datasets = {}
    for name, entry in sorted(config["datasets"].items()):
        files = []
        try:
            path = inside(entry["manifest"], project_root)
            before = sha256(path)
            problems = verify_run(path, project_root)
            if not problems:
                files = json.loads(path.read_text(encoding="utf-8"))["files"]
                if sha256(path) != before:
                    problems.append("manifest changed during verification")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems = [str(exc)]
        datasets[name] = {"verified_files": len(files) if not problems else 0,
                          "problems": problems}
    return {"passed": bool(datasets) and not any(d["problems"] for d in datasets.values()),
            "verified_files": sum(d["verified_files"] for d in datasets.values()),
            "datasets": datasets}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", help="dataset name to register")
    parser.add_argument("--run", help="run directory inside data/external/<owner>/")
    parser.add_argument("--purpose", help="purpose note recorded in the config entry")
    parser.add_argument("--replace", action="store_true",
                        help="repoint an already registered dataset at a newer verified run")
    parser.add_argument("--check", action="store_true", help="verify only; do not write the config")
    parser.add_argument("--list", action="store_true", help="list registered datasets and exit")
    parser.add_argument("--check-all", action="store_true",
                        help="verify all registered file inventories without changing them")
    args = parser.parse_args()
    if args.check_all:
        if args.dataset or args.run or args.replace or args.list or args.check:
            parser.error("--check-all is a standalone, read-only check")
        audit = audit_registry(PROJECT)
        print(json.dumps(audit, ensure_ascii=False, indent=2))
        return 0 if audit["passed"] else 2

    config_path = PROJECT / "config/datasets.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if args.list:
        for name, entry in sorted(config["datasets"].items()):
            print(f"{name:24s} {entry.get('manifest')}")
        return 0
    if not args.dataset or not args.run:
        parser.error("--dataset and --run are required")
    if args.dataset in config["datasets"] and not args.replace and not args.check:
        print(f"{args.dataset} is already registered at {config['datasets'][args.dataset]['manifest']}; "
              f"config left unchanged (use --replace to repoint it).")
        return 0

    run_dir = Path(args.run)
    if not run_dir.is_absolute():
        candidate = PROJECT / "data/external" / run_dir
        run_dir = candidate if candidate.is_dir() else PROJECT / run_dir
    manifest_path = inside(run_dir / "manifest.json", PROJECT)
    if not manifest_path.is_file():
        print(f"No manifest at {manifest_path}")
        return 2
    problems = verify_run(manifest_path, PROJECT)
    if problems:
        print(f"{args.dataset}: run verification failed; config left untouched:")
        for problem in problems:
            print(" -", problem)
        return 2
    if args.check:
        print(f"{args.dataset}: run verified; registering would add {manifest_path}.")
        return 0
    register_dataset(PROJECT, args.dataset, manifest_path, args.purpose, replace=args.replace)
    print(f"Registered {args.dataset} -> {manifest_path.relative_to(PROJECT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
