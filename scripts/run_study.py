"""Rebuild, independently reconcile, then publish the frozen annual study in Stock."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def read(path):
    return json.loads(path.read_bytes())


def reference():
    receipt = read(ROOT / "docs/annual-audit.json")
    baseline = read(ROOT / "docs/annual-reference.json")
    published = ROOT / "docs/annual-results.json"
    if (baseline["code"] != receipt["code"] or baseline["backtest_ready"] is not False
            or baseline["schema"] != receipt["schema"]
            or len(baseline["outputs"]) != receipt["output_count"]
            or sha256(published.read_bytes()).hexdigest() != receipt["published_summary_sha256"]):
        raise ValueError("Annual reference and reviewed receipt disagree")
    for name, expected in receipt["checks"].items():
        body = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        if sha256(body).hexdigest() != expected:
            raise ValueError("Reviewed check changed: " + name)
    return baseline, receipt


def check_run(run, baseline, receipt):
    # The auditor runs in an isolated interpreter without importing the trading engine.
    command = [sys.executable, "-I", "-B", str(ROOT / "verify/audit_annual.py"),
               "--run", str(run), "--stock-root", str(ROOT), "--lab-root", str(ROOT)]
    audit = json.loads(subprocess.check_output(command, cwd=ROOT))
    for key in ("years", "signals", "scores", "account_days", "fills", "notices_sha256", "backtest_ready"):
        if audit[key] != receipt[key]:
            raise ValueError("Independent audit differs: " + key)
    current = read(run / "manifest.json")
    if current != baseline:
        changes = sorted(k for k, value in baseline["outputs"].items()
                         if current["outputs"].get(k) != value)
        raise ValueError("Frozen manifest differs: " + ", ".join(changes[:5] or ["code or metadata"]))
    if read(run / "summary.json") != read(ROOT / "docs/annual-results.json"):
        raise ValueError("Published summary differs")
    return {key: audit[key] for key in ("signals", "scores", "account_days", "fills", "backtest_ready")}


def main():
    baseline, receipt = reference()
    required = ("data/raw", "data/research/annual/calendar.json", "data/etf_2024/cfe09f08c82e")
    missing = [name for name in required if not (ROOT / name).exists()]
    if missing:
        raise ValueError("缺少本地输入 " + ", ".join(missing) + "。恢复说明见 docs/evidence-archive.md")
    sys.path.insert(0, str(ROOT / "eval"))
    from annual_selection import select
    from hybrid_quant import annual

    if select(ROOT) != read(ROOT / "hybrid_quant/annual_selection.json"):
        raise ValueError("Annual selections or stock partitions changed")
    print("Selection matched. Replaying 2023-2025...", flush=True)
    staging = (ROOT / ".test-tmp").resolve()
    output = (ROOT / "reports/research/annual").resolve()
    if not all(p.is_relative_to(ROOT) for p in (staging, output)):
        raise ValueError("Study output must stay in Stock")
    staging.mkdir(exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as temp:
        run = annual.run(ROOT, ROOT / "data/research/annual", ROOT / "data/etf_2024/cfe09f08c82e", Path(temp))
        result = check_run(run, baseline, receipt)
        destination = output / run.name
        if run.resolve().parent != Path(temp).resolve() or destination.exists():
            raise ValueError("Unsafe or duplicate publication path")
        run.rename(destination)
    print(json.dumps(dict(run=str(destination), matched=len(baseline["outputs"]), **result)))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, subprocess.CalledProcessError, KeyError) as exc:
        sys.exit(f"年度复核未通过，未发布结果。{exc}")
