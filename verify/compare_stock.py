"""Compare a Stock replay with the reviewed, immutable 2024 lab archive."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from audit_hybrid import ROOT, audit, check, read

BASE = ROOT / "reports/hybrid/20261215T120126Z_3d26f9c0"
REVIEW = "49ccae1dca3878cbb5d0fcb7f72428409ddc1a7bd1c54a688eea7ee271f21cb3"
TRADING = "3f4bea9e2e33d27dbffd26882ebcf1fcbef012cb62eb8b4ddcce4c2525bcaae4"
SCHEMA = "stock.research.2024.v1"


def checked_manifest(folder):
    folder = folder.resolve()
    manifest = read(folder / "manifest.json")
    check(set(manifest["outputs"]) == {p.name for p in folder.glob("*.json")} - {"manifest.json"},
          "Unexpected or missing output in run")
    for name, digest in manifest["outputs"].items():
        path = (folder / name).resolve()
        check(path.parent == folder and path.name == name and sha256(path.read_bytes()).hexdigest() == digest,
              "Invalid output hash or path")
    return manifest


def compare(folder):
    check(sha256((BASE / "manifest.json").read_bytes()).hexdigest() == REVIEW, "Reviewed run changed")
    before, after = checked_manifest(BASE), checked_manifest(folder)
    check(set(before["outputs"]) == set(after["outputs"]), "Inconsistent coverage or missing result")
    check(after.get("schema") == SCHEMA and after.get("backtest_ready") is False, "Invalid research manifest")
    cfg = read(folder / "config.json")
    check(cfg["schema"] == SCHEMA and cfg["backtest_ready"] is False and cfg["trading_sha256"] == TRADING,
          "Invalid research contract")
    for key, old in read(BASE / "config.json").items():
        check(cfg[key] == old, "Different input or scenario: " + key)
    files = sorted(set(before["outputs"]) - {"config.json"})
    for filename in files:
        check(read(folder / filename) == read(BASE / filename), "Result changed: " + filename)
    groups = read(folder / "summary.json")["groups"]
    return dict(baseline=BASE.name, reviewed_manifest=REVIEW, snapshot=cfg["snapshot_sha256"],
                core_version=cfg["core_version"], matched_result_files=len(files),
                account_days=sum(len(read(folder / f"{k}_equity.json")) for k in groups),
                fills=sum(len(read(folder / f"{k}_fills.json")) for k in groups),
                backtest_ready=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "funds", "history"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.run)
    result["source_reconciliation"] = audit(args.run, args.funds, args.history)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
