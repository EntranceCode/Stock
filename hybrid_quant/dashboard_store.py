"""Read-only, evidence-checked dashboard views for the independent system.

Demo account values are engineering fixtures and are never investment results.
The store reads project evidence, demo outputs and frozen research comparisons.
It does not execute scripts or render saved HTML.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import math
from pathlib import Path, PureWindowsPath
import re

from . import annual, research
from .system import SYSTEM_VERSION
from .first_bars import load_reviews
from .data_registry import DataNotReady, DatasetRegistry


RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z_[0-9a-f]{8}\Z")
ANNUAL_SCHEMA = annual.SCHEMA
ANNUAL_SESSIONS = {str(y): count for y, count in annual.COUNTS.items()}
ANNUAL_GROUPS = annual.GROUPS
RECORD_KINDS = ("orders", "fills", "execution_events", "decisions", "dividend_events")
RUN_FILES = frozenset(("config.json", "equity.csv", "report.md", *(f"{kind}.jsonl" for kind in RECORD_KINDS)))
EQUITY_FIELDS = ("trade_date", "cash", "receivables", "nav", "holdings", "stale_symbols", "drawdown", "actual_limit_violations")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field: {key}")
        result[key] = value
    return result


def _finite(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite numeric evidence")
    if isinstance(value, dict):
        for item in value.values():
            _finite(item)
    elif isinstance(value, list):
        for item in value:
            _finite(item)
    return value


def _json(text):
    def invalid_constant(value):
        raise ValueError(f"Non-finite JSON constant: {value}")
    return _finite(json.loads(text, object_pairs_hook=_pairs, parse_constant=invalid_constant))


def _count(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer")
    return value


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Evidence date must be YYYY-MM-DD")
    return value


class DashboardStore:
    def __init__(self, project_root: Path, registry_path: Path | None = None):
        self.project_root = Path(project_root).resolve()
        self.registry_path = self._inside(registry_path or self.project_root / "config/datasets.json")

    def _inside(self, path: Path) -> Path:
        path = Path(path)
        if not path.is_absolute():
            path = self.project_root / path
        resolved = path.resolve()
        if not resolved.is_relative_to(self.project_root):
            raise ValueError("Evidence path must stay inside this independent project")
        return resolved

    def _object(self, path: Path) -> dict:
        result = _json(self._inside(path).read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError(f"Expected a JSON object: {path.name}")
        return result

    def _hash(self, path: Path) -> str:
        return hashlib.sha256(self._inside(path).read_bytes()).hexdigest()

    def _dataset(self, name, entry):
        path = self._inside(self.project_root / entry["manifest"])
        manifest = self._object(path)
        files = manifest.get("files", [])
        if not isinstance(files, list) or any(not isinstance(item, dict) for item in files):
            raise ValueError("Dataset file inventory must be a list of objects")
        rows = manifest.get("normalized_rows", manifest.get("rows"))
        if rows is None:
            rows = sum(_count(item.get("rows", 0), "file rows") for item in files)
        _count(rows, "dataset rows")
        gaps = manifest.get("readiness_gaps", [])
        if not isinstance(gaps, list) or any(not isinstance(item, str) for item in gaps):
            raise ValueError("Readiness gaps must be a list of strings")
        errors = manifest.get("errors", [])
        source_errors = manifest.get("source_download_errors", [])
        if not isinstance(errors, list) or not isinstance(source_errors, list):
            raise ValueError("Dataset errors must be lists")
        result = {"name": name, "manifest": str(path), "file_count": len(files) if "files" in manifest else int((path.parent / "events.parquet").is_file()),
                  "rows": rows, "cutoff": manifest.get("as_of"), "gaps": gaps,
                  "manifest_declares_ready": manifest.get("backtest_ready") is True,
                  "ready": False, "error_count": len(errors) + len(source_errors), "error": None,
                  "criteria": []}
        return result, manifest, path

    def overview(self) -> dict:
        warnings, datasets, manifests, paths = [], [], {}, {}
        criteria_by_dataset: dict = {}
        admission = {"status": "unavailable", "reason": "Registry evidence is unavailable"}
        registry = None
        try:
            config = self._object(self.registry_path)
            registry = DatasetRegistry(self.registry_path, self.project_root)
            if not isinstance(config.get("datasets"), dict):
                raise ValueError("Registry must contain a datasets mapping")
            for name, entry in config["datasets"].items():
                try:
                    dataset, manifest, path = self._dataset(name, entry)
                    datasets.append(dataset)
                    manifests[name], paths[name] = manifest, path
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    error = f"{name}: {exc}"
                    warnings.append(error)
                    datasets.append({"name": name, "manifest": None, "file_count": None, "rows": None,
                                     "cutoff": None, "gaps": ["manifest_unavailable_or_invalid"],
                                     "manifest_declares_ready": False, "ready": False, "error_count": None, "error": error})
            try:
                registry.validate_for_backtest()
                admission = {"status": "admitted", "reason": None}
            except DataNotReady as exc:
                admission = {"status": "blocked", "reason": str(exc)}
            except (ValueError, OSError, KeyError, TypeError) as exc:
                admission = {"status": "unavailable", "reason": f"Invalid registry evidence: {exc}"}
            # Strict dashboard parsing also has to succeed before declaring admission.
            if any(item["error"] for item in datasets):
                admission = {"status": "unavailable", "reason": "One or more registered manifests are invalid or missing"}
            # Per-dataset readiness is the computed §5.1 conjunction (design §5.2):
            # each dataset row carries its criteria and their evidence, so the
            # hand-written flag is only ever shown as a claim, never as the answer.
            try:
                criteria_by_dataset = {item.dataset: item for item in registry.readiness().datasets}
            except (ValueError, OSError, KeyError, TypeError) as exc:
                criteria_by_dataset = {}
                warnings.append(f"Readiness evaluation failed: {exc}")
            for item in datasets:
                dataset_readiness = criteria_by_dataset.get(item["name"])
                if dataset_readiness is None:
                    continue
                item["criteria"] = [criterion.as_dict() for criterion in dataset_readiness.criteria]
                item["ready"] = dataset_readiness.ready
        except (ValueError, OSError, KeyError, TypeError) as exc:
            warnings.append(f"Registry unavailable: {exc}")
            admission["reason"] = str(exc)

        reports, report_values = {}, {}
        for name, filename in (("readiness", "reports/readiness/latest.json"),
                               ("security_audit", "reports/security-reference-audit.json"),
                               ("retired_prices", "reports/missing-retired-prices.json")):
            path = self.project_root / filename
            try:
                value = self._object(path)
                if name == "readiness":
                    # The computed evaluation manifest (design §5.2) replaces the
                    # deprecated hand-written readiness report; it must cover the
                    # currently registered datasets.
                    recorded = value.get("datasets")
                    if not isinstance(recorded, list) or not recorded:
                        raise ValueError("Computed readiness manifest has no dataset results")
                    reported = {item.get("dataset") for item in recorded if isinstance(item, dict)}
                    if not reported <= set(paths):
                        raise ValueError("Computed readiness manifest does not cover the current registered manifests")
                elif name == "security_audit":
                    security = manifests.get("security_metadata")
                    if not security or self._inside(Path(value["output"])) != paths["security_metadata"].parent:
                        raise ValueError("Security audit does not refer to the registered snapshot")
                    if self._hash(path) != security.get("report_sha256"):
                        raise ValueError("Security audit hash does not match the registered evidence")
                else:
                    source_manifests = value.get("source_manifests", [])
                    expected = {paths.get("stock_daily"), paths.get("security_metadata")}
                    if None in expected or len(source_manifests) != 2:
                        raise ValueError("Retired-price report lacks current source manifests")
                    observed = set()
                    for source in source_manifests:
                        source_path = self._inside(Path(source["path"]))
                        if source_path not in expected or self._hash(source_path) != source["sha256"]:
                            raise ValueError("Retired-price report source hash or snapshot differs from registry")
                        observed.add(source_path)
                    if observed != expected:
                        raise ValueError("Retired-price report repeats a source manifest")
                    for key in ("candidate_retired_codes", "missing_local_price_codes"):
                        _count(value[key], key)
                    audit = value["source_audit"]
                    if self._inside(Path(audit["path"])) != self._inside(Path(manifests["security_metadata"]["report"])) or self._hash(Path(audit["path"])) != audit["sha256"]:
                        raise ValueError("Retired-price report audit evidence is invalid")
                report_values[name] = value
                reports[name] = {"status": "available", "path": str(path), "generated_at": value.get("generated_at", value.get("evaluated_at")), "error": None}
            except FileNotFoundError as exc:
                reports[name] = {"status": "missing", "path": str(path), "generated_at": None, "error": str(exc)}
                warnings.append(f"Missing evidence report: {filename}")
            except (ValueError, OSError, KeyError, TypeError) as exc:
                reports[name] = {"status": "invalid", "path": str(path), "generated_at": None, "error": str(exc)}
                warnings.append(f"Invalid evidence report {filename}: {exc}")

        stock_range = {"start": None, "end": None}
        try:
            inventory = manifests.get("stock_daily", {}).get("files", [])
            starts = [_date(item["start"]) for item in inventory if item.get("start")]
            ends = [_date(item["end"]) for item in inventory if item.get("end")]
            stock_range = {"start": min(starts) if starts else None, "end": max(ends) if ends else None}
        except (ValueError, TypeError) as exc:
            warnings.append(f"Stock date range is invalid: {exc}")

        retired = report_values.get("retired_prices")
        retired_summary = {"status": reports["retired_prices"]["status"], "candidate_codes": None,
                           "missing_codes": None, "research_window": None, "scope": None}
        if retired is not None:
            retired_summary.update(candidate_codes=retired["candidate_retired_codes"], missing_codes=retired["missing_local_price_codes"],
                                   research_window=retired.get("research_window_candidate"), scope=retired.get("scope"))
        coverage = manifests.get("security_metadata", {}).get("coverage")
        if registry and isinstance(coverage, dict) and "first_bar_review" in registry.config:
            try:
                reviews = load_reviews(registry)
                coverage = {**coverage, "first_bar_review": {
                    "symbols": len(reviews),
                    "pre_listing_rows": sum(len(r["pre_listing_dates"]) for r in reviews.values()),
                    "withheld_rows": sum(r["withheld_local_rows"] for r in reviews.values()),
                }}
            except (ValueError, KeyError, TypeError, OSError) as exc:
                warnings.append(f"First-bar review unavailable: {exc}")
        runs = self.runs()["items"]
        valid_runs = [item for item in runs if item["valid"]]
        invalid_runs = [item for item in runs if not item["valid"]]
        if invalid_runs:
            warnings.append(f"{len(invalid_runs)} demo runs contain invalid evidence")
        history_gaps = list(dict.fromkeys(gap for item in datasets for gap in item["gaps"]))
        # The noun-style gap list is deprecated (design §11): the admission
        # answer comes from the computed criteria, so the gap surface lists the
        # failing criterion ids next to the manifests' informational labels.
        for dataset_readiness in criteria_by_dataset.values():
            for failure in dataset_readiness.failures:
                label = f"{dataset_readiness.dataset}.{failure.criterion}"
                if label not in history_gaps:
                    history_gaps.append(label)
        return {"project": {"name": "独立混合量化投资系统", "root": str(self.project_root), "system_version": SYSTEM_VERSION, "independent_system": True},
                "system_version": SYSTEM_VERSION, "historical_data_admitted": admission["status"] == "admitted", "admission": admission,
                "datasets": datasets, "warnings": warnings, "history_gaps": history_gaps, "stock_date_range": stock_range,
                "retired_prices": retired_summary, "security_coverage": coverage, "reports": reports,
                "latest_run": valid_runs[0] if valid_runs else None,
                "research_2024": self._latest_research(),
                "annual_research": self._latest_research(annual=True)}

    def _latest_research(self, *, annual=False) -> dict | None:
        """A damaged or still-being-written comparison cannot affect admission or demos."""
        root = self.project_root / "reports/research"
        if annual:
            root = root / "annual"
        try:
            if self._inside(root) != root or not root.is_dir():
                return None
            candidates = sorted((p for p in root.iterdir() if RUN_ID.fullmatch(p.name)), reverse=True)
        except (OSError, ValueError, RuntimeError):
            return None
        for folder in candidates:
            try:
                datetime.strptime(folder.name[:16], "%Y%m%dT%H%M%SZ")
                return self._annual_summary(folder) if annual else self._research_summary(folder)
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RuntimeError):
                continue
        return None

    def _evidence(self, path: Path) -> bytes:
        if self._inside(path) != path:
            raise ValueError("Research files must stay at their declared paths")
        return path.read_bytes()

    def _annual_summary(self, folder: Path) -> dict:
        manifest = _json(self._evidence(folder / "manifest.json"))
        if manifest["schema"] != ANNUAL_SCHEMA or manifest["backtest_ready"] is not False:
            raise ValueError("Unsupported annual archive")
        outputs = manifest["outputs"]
        required = {"summary.json", "config.json", "inputs.json"}
        required.update(f"{year}/{kind}.json" for year in ANNUAL_SESSIONS for kind in ("signals", "risk", "actions"))
        required.update(f"{year}/{group}_{kind}.json" for year in ANNUAL_SESSIONS for group in ANNUAL_GROUPS
                        for kind in ("equity", "orders", "fills", "decisions", "events", "pending"))
        if not isinstance(outputs, dict) or set(outputs) != required:
            raise ValueError("Unexpected annual comparison inventory")
        results = {}
        for name, expected in outputs.items():
            body = self._evidence(folder / name)
            if hashlib.sha256(body).hexdigest() != expected:
                raise ValueError("Annual output checksum mismatch")
            if name.endswith(("_equity.json", "_fills.json")) or name == "summary.json":
                results[name] = _json(body)
        summary = results["summary.json"]
        if (summary["schema"] != ANNUAL_SCHEMA or summary["backtest_ready"] is not False
                or summary["investment_verdict"] != "not_evaluated" or summary["capital"] != 20000
                or summary["reinitialize_each_year"] is not True or _count(summary["sealed_sessions"], "sealed") != 0
                or set(summary["years"]) != set(ANNUAL_SESSIONS)):
            raise ValueError("Invalid annual study scope")
        years = {}
        for year, count in ANNUAL_SESSIONS.items():
            data = summary["years"][year]
            if data["sessions"] != count or set(data["groups"]) != set(ANNUAL_GROUPS):
                raise ValueError("Mismatched annual groups or calendar")
            dates = [_date(item["date"]) for item in results[f"{year}/mixed_equity.json"]]
            if len(dates) != count or dates != sorted(set(dates)) or any(d[:4] != year for d in dates):
                raise ValueError("Unexpected annual trading dates")
            execution_dates = set(dates[1:])
            groups = {}
            for name in ANNUAL_GROUPS:
                stats = data["groups"][name]
                equity = results[f"{year}/{name}_equity.json"]
                fills = results[f"{year}/{name}_fills.json"]
                if (not isinstance(equity, list) or [row["date"] for row in equity] != dates
                        or not isinstance(fills, list) or len(fills) != _count(stats["fills"], "fills")
                        or any(f["date"] not in execution_dates or Decimal(str(f["fee"])) < 0 for f in fills)
                        or sum((Decimal(str(f["fee"])) for f in fills), Decimal(0)) != Decimal(str(stats["fees"]))):
                    raise ValueError("Annual journals disagree with summary")
                peak, worst = Decimal(summary["capital"]), 0.0
                if Decimal(str(equity[0]["nav"])) != peak:
                    raise ValueError("Annual book must start with the same capital every year")
                for row in equity:
                    nav = Decimal(str(row["nav"]))
                    if not math.isfinite(nav) or nav <= 0 or row.get("stale_codes"):
                        raise ValueError("Invalid annual account value")
                    peak = max(peak, nav)
                    drawdown = float(nav / peak - 1)
                    if not math.isclose(drawdown, row["drawdown"], rel_tol=0, abs_tol=1e-12):
                        raise ValueError("Annual drawdown disagrees with account values")
                    worst = min(worst, drawdown)
                if (nav != Decimal(str(stats["closing_nav"]))
                        or not math.isclose(worst, stats["max_drawdown"], rel_tol=0, abs_tol=1e-12)):
                    raise ValueError("Annual summary disagrees with account values")
                groups[name] = {"closing_nav": float(nav), "max_drawdown": worst, "fills": len(fills)}
            years[year] = {"sessions": count, "groups": groups}
        return {"run_id": folder.name, "capital": summary["capital"], "backtest_ready": False, "years": years}

    def _research_summary(self, folder: Path) -> dict:
        manifest = _json(self._evidence(folder / "manifest.json"))
        if manifest["schema"] != research.SCHEMA or manifest["backtest_ready"] is not False:
            raise ValueError("Unsupported research archive")
        outputs = manifest["outputs"]
        required = {"summary.json", "config.json", "coverage.json", "actions.json", "signals.json"}
        required.update(f"{name}_{kind}.json" for name in research.GROUPS
                        for kind in ("equity", "orders", "fills", "events", "pending", "decisions", "exposure"))
        if not isinstance(outputs, dict) or set(outputs) not in (required, required | {"daily_coverage.json"}):
            raise ValueError("Unexpected research inventory")
        results = {}
        for name, digest in outputs.items():
            body = self._evidence(folder / name)
            if hashlib.sha256(body).hexdigest() != digest:
                raise ValueError("Research output checksum mismatch")
            if name.endswith(("_equity.json", "_fills.json")) or name in ("summary.json", "config.json"):
                results[name] = _json(body)
        config, summary = results["config.json"], results["summary.json"]
        fingerprint = config["snapshot_sha256"]
        if (config["schema"] != research.SCHEMA or config["backtest_ready"] is not False
                or config["trading_sha256"] != research.TRADING_DIGEST
                or config["groups"] != {key: list(weights) for key, weights in research.GROUPS.items()}
                or config["capital"] != 20000 or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)):
            raise ValueError("Unexpected research parameters")
        content = self._evidence(self.project_root / "data/research" / f"{fingerprint}.json")
        if hashlib.sha256(content).hexdigest() != fingerprint:
            raise ValueError("Research snapshot checksum mismatch")
        snapshot = _json(content)
        research.validate_contract(snapshot)
        if any(config[key] != value for key, value in snapshot["inputs"].items()):
            raise ValueError("Research snapshot provenance differs from run config")
        days = sorted(snapshot["stocks"])
        if (summary["backtest_ready"] is not False or summary["investment_verdict"] != "not_evaluated"
                or summary["sessions"] != len(days) or len(days) != 242
                or set(summary["groups"]) != set(research.GROUPS)):
            raise ValueError("Expected the limited four-way 2024 comparison")
        groups = {}
        for name in research.GROUPS:
            stats = summary["groups"][name]
            equity = results[f"{name}_equity.json"]
            fills = _count(stats["fills"], "fills")
            nav, drawdown = float(stats["closing_nav"]), stats["metrics"]["max_drawdown"]
            transactions = results[f"{name}_fills.json"]
            if (stats["issues"] != [] or stats["metrics"]["withheld"] is not False
                    or not isinstance(equity, list) or [item["date"] for item in equity] != days
                    or not isinstance(transactions, list) or len(transactions) != fills
                    or not math.isfinite(nav) or nav <= 0 or nav != float(equity[-1]["nav"])
                    or type(drawdown) not in (float, int) or not -1 <= drawdown <= 0
                    or drawdown != min(item["drawdown"] for item in equity)):
                raise ValueError("Inconsistent research totals")
            groups[name] = {"closing_nav": nav, "max_drawdown": drawdown, "fills": fills}
        return {"run_id": folder.name, "snapshot_sha256": fingerprint, "backtest_ready": False,
                "sessions": len(days), "capital": config["capital"], "groups": groups}

    def _run_dir(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid run ID")
        datetime.strptime(run_id[:16], "%Y%m%dT%H%M%SZ")
        path = self._inside(self.project_root / "reports/demo" / run_id)
        if not path.is_dir():
            raise FileNotFoundError("Demo run was not found")
        return path

    def _read_run(self, run_id: str) -> dict:
        run_dir = self._run_dir(run_id)
        manifest = self._object(run_dir / "manifest.json")
        if manifest.get("run_id") != run_id:
            raise ValueError("Run ID differs from its manifest")
        if manifest.get("purpose") != "synthetic_engineering_demo" or manifest.get("validation_only") is not True or manifest.get("investment_performance") is not False:
            raise ValueError("Run lacks the required synthetic engineering labels")
        generated = datetime.fromisoformat(manifest["generated_at"])
        if generated.tzinfo is None:
            raise ValueError("Run timestamp must include a timezone")
        files = manifest.get("files")
        if not isinstance(files, list) or len(files) != len(RUN_FILES):
            raise ValueError("Run must inventory all eight expected output files")
        bodies = {}
        for entry in files:
            file_path = Path(entry["path"])
            # Legacy Windows reports carry an absolute producer path. Accept only
            # the original run layout, then read the local file, never that path.
            legacy = PureWindowsPath(entry["path"])
            if legacy.is_absolute() and legacy.parent.parts[-3:] == ("reports", "demo", run_id):
                if ".." in legacy.parts or legacy.name not in RUN_FILES:
                    raise ValueError("Invalid archived run file")
                file_path = run_dir / legacy.name
            elif not file_path.is_absolute():
                if entry["path"] not in RUN_FILES:
                    raise ValueError("Invalid relative run file")
                file_path = run_dir / file_path
            path = self._inside(file_path)
            if path != file_path or path.parent != run_dir or path.name not in RUN_FILES or path.name in bodies:
                raise ValueError("Run file path must uniquely identify an expected file in the run directory")
            body = path.read_bytes()
            if hashlib.sha256(body).hexdigest() != entry["sha256"]:
                raise ValueError(f"Run output hash mismatch: {path.name}")
            bodies[path.name] = body
        if set(bodies) != RUN_FILES:
            raise ValueError("Run file inventory is incomplete")
        config = _json(bodies["config.json"].decode("utf-8"))
        if not isinstance(config, dict) or config.get("purpose") != "synthetic_engineering_demo":
            raise ValueError("Run config must identify the synthetic engineering demo")
        records = {}
        for kind in RECORD_KINDS:
            items = []
            for line_number, line in enumerate(bodies[f"{kind}.jsonl"].decode("utf-8").splitlines(), 1):
                if not line.strip():
                    raise ValueError(f"Empty record in {kind} at line {line_number}")
                record = _json(line)
                if not isinstance(record, dict):
                    raise ValueError(f"Expected an object in {kind} at line {line_number}")
                items.append(record)
            records[kind] = items
        reader = csv.DictReader(io.StringIO(bodies["equity.csv"].decode("utf-8"), newline=""))
        if reader.fieldnames != list(EQUITY_FIELDS):
            raise ValueError("Equity CSV has an unexpected schema")
        equity = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("Equity CSV has malformed cells")
            record = {"trade_date": _date(row["trade_date"])}
            if equity and record["trade_date"] <= equity[-1]["trade_date"]:
                raise ValueError("Equity dates must be strictly increasing")
            for field in ("cash", "receivables", "nav", "drawdown"):
                value = float(row[field])
                if not math.isfinite(value):
                    raise ValueError(f"Non-finite equity field: {field}")
                record[field] = value
            for field in ("holdings", "stale_symbols", "actual_limit_violations"):
                record[field] = _json(row[field])
            if not isinstance(record["holdings"], dict):
                raise ValueError("Holdings must be a JSON object")
            for symbol, quantity in record["holdings"].items():
                if not isinstance(symbol, str) or not symbol:
                    raise ValueError("Holding symbols must be nonempty strings")
                _count(quantity, "holding quantity")
            if not isinstance(record["stale_symbols"], list) or any(not isinstance(item, str) for item in record["stale_symbols"]):
                raise ValueError("Stale symbols must be a string list")
            if not isinstance(record["actual_limit_violations"], list) or any(not isinstance(item, dict) for item in record["actual_limit_violations"]):
                raise ValueError("Actual limit violations must be an object list")
            equity.append(record)
        if not equity:
            raise ValueError("Demo equity has no account records")
        for field, actual in (("evaluation_sessions", len(equity)), ("orders", len(records["orders"])), ("fills", len(records["fills"]))):
            if _count(manifest[field], field) != actual:
                raise ValueError(f"Manifest record count differs from output: {field}")
        summary = {"start_date": equity[0]["trade_date"], "end_date": equity[-1]["trade_date"],
                   "initial_nav": equity[0]["nav"], "final_nav": equity[-1]["nav"], "final_cash": equity[-1]["cash"],
                   "max_drawdown": max(item["drawdown"] for item in equity), "holding_count": len(equity[-1]["holdings"])}
        return {"run_id": run_id, "valid": True, "error": None, "manifest": manifest, "config": config, "equity": equity,
                "records": records, "summary": summary, "generated_at": generated.astimezone(timezone.utc).isoformat(),
                "validation_only": True, "investment_performance": False, "synthetic": True}

    def runs(self) -> dict:
        items = []
        try:
            root = self._inside(self.project_root / "reports/demo")
            if not root.exists():
                return {"items": []}
            candidates = sorted(root.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            return {"items": [{"run_id": None, "valid": False, "error": str(exc), "generated_at": None}]}
        for directory in candidates:
            if not directory.is_dir():
                continue
            run_id = directory.name
            try:
                result = self._read_run(run_id)
                manifest = result["manifest"]
                item = {"run_id": run_id, "valid": True, "error": None, "generated_at": result["generated_at"],
                        "system_version": manifest.get("system_version"), "purpose": manifest["purpose"],
                        "validation_only": True, "investment_performance": False, "synthetic": True,
                        "evaluation_sessions": manifest["evaluation_sessions"], "orders": manifest["orders"], "fills": manifest["fills"], "summary": result["summary"]}
            except (ValueError, OSError, KeyError, TypeError, UnicodeError) as exc:
                item = {"run_id": run_id, "valid": False, "error": str(exc), "generated_at": None,
                        "purpose": None, "validation_only": None, "investment_performance": None, "summary": None}
            items.append(item)
        items.sort(key=lambda item: (item.get("generated_at") or "", item.get("run_id") or ""), reverse=True)
        return {"items": items}

    def run_detail(self, run_id: str) -> dict:
        result = self._read_run(run_id)
        decisions = result.pop("records")["decisions"]
        result["latest_decision"] = decisions[-1] if decisions else None
        result["final_holdings"] = result["equity"][-1]["holdings"]
        return result

    def run_records(self, run_id: str, kind: str, offset=0, limit=50) -> dict:
        if kind not in RECORD_KINDS:
            raise ValueError("Unsupported record kind")
        if type(offset) is not int or offset < 0:
            raise ValueError("Offset must be a nonnegative integer")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Limit must be between 1 and 200")
        records = self._read_run(run_id)["records"][kind]
        return {"items": records[offset:offset + limit], "total": len(records), "offset": offset, "limit": limit}
