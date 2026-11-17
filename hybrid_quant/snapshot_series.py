"""Build candidate point-in-time snapshot bundles from registered staging evidence.

A snapshot series is one bundle per trading session: a bundle manifest plus a
JSON payload carrying every field the engine contract requires. The builder
reads only registered datasets (daily prices, security metadata, the exchange
calendar) plus two explicitly named derivative products (adjusted prices and
enriched daily bars), because ``DailyBar`` demands turnover, publication time,
tradability flags and an adjusted close that the registered daily files do not
yet carry.

Honesty rules, in order of importance:

* A symbol enters the series only when every contract-mandated field can be
  produced from evidence. Everything else is excluded with a recorded reason
  and count; exclusion is a normal outcome, not an error.
* Values the sources do not provide are never invented silently. The few
  derivations that are unavoidable are declared *assumptions*: each one adds a
  readiness gap to every bundle, and a bundle with any gap is refused by
  ``StagedMarketData.load_snapshot`` until the underlying evidence exists.
  Assumptions therefore keep the pipeline exercisable without ever making a
  bundle admissible.
* Unverified security metadata stays explicitly unverified, so the engine
  excludes those securities instead of trading on a guess.
* ``DailyBar.volume`` is filled from the registered ``stock_daily`` product's
  ``volume_shares_reported`` (decision **D3**, caliber fixed as shares). The ETF
  side has no verified provider and keeps an explicit null; that asymmetry is
  recorded as a gap (``daily_bar_volume_pending_decision_D3``).
* ``tradable`` / ``buyable`` / ``sellable`` are derived by **D4** v1 from the
  registered halt flag, listing window and price-limit columns. Missing or
  inapplicable evidence fails closed, and every bundle declares
  ``tradability_scope_partial_v1`` for the dimensions T2 leaves unmodelled.
* No admission bypass exists here. The series records the registry admission
  state at build time and stops; loading a series still requires the registry
  gate to pass on its own evidence.

Bundle layout (all inside the project)::

    data/external/snapshot_series/<series_id>/series.json
    data/external/snapshot_series/<series_id>/sessions/<YYYYMMDD>/manifest.json
    data/external/snapshot_series/<series_id>/sessions/<YYYYMMDD>/payload.json

``series.json`` indexes every session with both hashes; each session directory
is a self-contained bundle whose manifest names its payload relatively, as the
snapshot contract requires.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from uuid import uuid4

from . import __version__
from .data_registry import DataNotReady, DatasetRegistry
from .market_data import _use_vendored_parquet
from .models import (ENGINE_TRAILING_WINDOW_SESSIONS, AssetType, DailyBar,
                     DataSnapshot, Security, StockFactorObservation)
from .tradability import (BarEvidence, complete_long_holiday_limit,
                          derive_tradability, reason_class)

CHINA_TIME = timezone(timedelta(hours=8))
SCHEMA_VERSION = "1.0"
SOURCE_KIND = "verified_history"

# Dataset-provided asset types mapped onto the engine enum. An unmapped value
# excludes the symbol: guessing equity versus debt changes which risk cap
# applies, so it must come from the source.
_ASSET_TYPES = {
    "stock": AssetType.STOCK,
    "equity_etf": AssetType.EQUITY_ETF,
    "government_bond_etf": AssetType.BOND_ETF,
    "bond_etf": AssetType.BOND_ETF,
}

# Declared derivations. Each key is accepted on the command line; the tuple
# explains the derivation and names the readiness gap it adds to every bundle.
ASSUMPTIONS = {
    # D1-a decided 2026-11-10: a recorded project convention, not an
    # unverified assumption. The CLI key and gap token are retained verbatim so
    # already-archived manifests keep a comparable gap vocabulary; every new
    # bundle names the decision explicitly (see ``availability_decision``).
    "session_close_availability": (
        "D1-a: bar available_at is the session decision time (16:30+08:00), "
        "a recorded project convention",
        "bar_available_at_assumed_session_close",
    ),
    # D4 v1 derives the three flags independently. This CLI key and its gap
    # token are kept only so archived --assume invocations and their manifests
    # still parse; the derivation no longer consults it.
    "buy_sell_equal_to_tradable": (
        "retained for archived manifests; D4 v1 derives buyable/sellable independently",
        "buy_sell_eligibility_assumed_equal_to_tradable",
    ),
    "turnover_provider_reported": (
        "provider-reported turnover accepted as DailyBar.turnover",
        "turnover_provider_reported_unverified",
    ),
    "lot_size_conventional_default": (
        "buy_lot_size assumed 100 shares per lot",
        "buy_lot_size_assumed_100",
    ),
    "settlement_conventional_default": (
        "settlement_sessions assumed 1 session",
        "settlement_assumed_t_plus_1",
    ),
}
FACTOR_GAP = "factor_observations_not_yet_constructed"
FACTOR_VERSION_GAP = "factor_original_versions_unverified"
LISTING_GAP = "listing_date_from_candidate_unverified"
ADMISSION_GAP = "registry_admission_not_granted"
# D3 (2026-11-10) fixed the caliber as shares. The gap token is kept verbatim
# so archived manifests and their gap vocabularies stay comparable; it now
# means "no verified volume source for this symbol" (the ETF side), not an
# undecided unit.
VOLUME_GAP = "daily_bar_volume_pending_decision_D3"
# D4 v1 decides only the dimensions with registered evidence: provider halt,
# the listing window, and price-limit touches (T+1 stays in the engine). IPO /
# relisting first-day exemptions, historical ST status and historical trading
# permissions are explicitly not modelled, so every bundle declares the T2
# scope limitation instead of implying a complete tradability model.
TRADABILITY_SCOPE_GAP = "tradability_scope_partial_v1"
# Post-holiday limits are derived in the series layer from a cross-checked
# provider preclose. The enriched evidence product itself is left untouched;
# every bundle declares this derivation instead of implying the product changed.
LIMIT_COMPLETION_GAP = "post_holiday_limits_derived_v1"


class SeriesError(ValueError):
    """Raised for unusable inputs; never for honest exclusions."""


@dataclass(frozen=True)
class SeriesRequest:
    """Everything needed to build one series; no field is guessed."""

    start: date
    end: date
    adjusted_dir: Path
    enriched_dir: Path
    calendar_path: Path | None = None
    symbols: tuple[str, ...] = ()
    max_symbols: int | None = None
    assume: tuple[str, ...] = ()
    decision_time: time = time(16, 30)
    verify_hashes: bool = True
    trailing_window: int = ENGINE_TRAILING_WINDOW_SESSIONS
    factors_dir: Path | None = None
    etf_dir: Path | None = None
    etf_listing_verification: Path | None = None
    etf_index_verification: Path | None = None
    stock_listing_verification: Path | None = None

    def __post_init__(self):
        if self.start > self.end:
            raise SeriesError("start must not follow end")
        unknown = sorted(set(self.assume) - set(ASSUMPTIONS))
        if unknown:
            raise SeriesError("unknown assumptions: " + ", ".join(unknown))
        if not 121 <= self.trailing_window:
            raise SeriesError("trailing_window must be at least 121 sessions")


@dataclass(frozen=True)
class SymbolSource:
    """One symbol's registered daily evidence plus its resolved asset type."""

    symbol: str
    dataset: str
    asset_type: AssetType | None
    rows: tuple[dict, ...]
    source_path: Path
    exchange: str | None = None
    provider_listed_on: date | None = None
    provider_delist_date: date | None = None
    provider_tracking_index: str | None = None


def _parquet_module():
    try:
        import pyarrow.parquet as pq
    except ImportError:
        _use_vendored_parquet(Path(__file__).resolve().parents[1] / ".deps" / "parquet")
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise SeriesError("Parquet reading dependency is unavailable") from exc
    return pq


def _read_rows(path: Path, columns: Sequence[str]) -> list[dict]:
    return _parquet_module().read_table(path, columns=list(columns)).to_pylist()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(root: Path, path: Path) -> Path:
    resolved = path if path.is_absolute() else root / path
    resolved = resolved.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise SeriesError("Series evidence must stay inside the project")
    return resolved


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _write_once(path: Path, body: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(body)


def _iso(value: date | datetime) -> str:
    return value.isoformat()


def _entry_path(manifest_path: Path, entry: Mapping) -> Path:
    path = Path(entry.get("path") or entry.get("output") or "")
    if not path.is_absolute():
        path = manifest_path.parent / path
    return path


class _DerivativeIndex:
    """Adjusted-price, enriched-bar and ETF-evidence products, by symbol."""

    def __init__(self, adjusted_dir: Path, enriched_dir: Path, etf_dir: Path | None = None):
        self.adjusted_dir = Path(adjusted_dir)
        self.enriched_dir = Path(enriched_dir)
        self.etf_dir = Path(etf_dir) if etf_dir is not None else None
        self._adjusted: dict[str, dict[str, float]] = {}
        self._enriched: dict[str, dict[str, dict]] = {}
        self._etf: dict[str, dict[str, dict]] = {}
        self.etf_manifest: dict = {}
        self.limit_completions = 0

    def _load(self, directory: Path, target: dict, columns: Sequence[str],
              optional: Sequence[str] = ()) -> None:
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            raise SeriesError(f"Derivative product manifest not found: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest.get("files")
        if not isinstance(entries, list) or not entries:
            raise SeriesError(f"Derivative product has no file inventory: {manifest_path}")
        for entry in entries:
            symbol = entry.get("symbol")
            if not isinstance(symbol, str):
                raise SeriesError("Derivative inventory item lacks a symbol")
            path = _entry_path(manifest_path, entry)
            if not path.is_file():
                raise SeriesError(f"Derivative file not found: {path}")
            # An older product may not carry a newly required column. Projecting
            # a missing column would raise from pyarrow; instead take the schema
            # intersection and fill the optional fields with None so the caller
            # can fail closed with a precise reason.
            available = set(_parquet_module().read_schema(path).names)
            selected = [name for name in columns if name in available]
            table: dict[str, dict] = {}
            for row in _read_rows(path, selected):
                for name in optional:
                    row.setdefault(name, None)
                day = row.get("trade_date")
                day = day.date() if isinstance(day, datetime) else day
                if not isinstance(day, date):
                    raise SeriesError(f"Derivative row lacks a trade_date: {path.name}")
                table[day.isoformat()] = row
            target[symbol] = table

    def load(self) -> None:
        self._load(self.adjusted_dir, self._adjusted, ("trade_date", "close_adjusted"))
        # D4 v1 needs the registered price-limit columns; older enriched
        # products may lack them, in which case every bar fails closed. The
        # preclose/ratio/tick columns are the evidence for the post-holiday
        # completion below and stay optional for archived products.
        self._load(self.enriched_dir, self._enriched,
                   ("trade_date", "close", "high", "low", "preclose", "limit_ratio",
                    "price_tick", "turnover_cny_reported", "provider_trade_status",
                    "limit_up", "limit_down", "limit_model_applicable"),
                   optional=("close", "high", "low", "preclose", "limit_ratio",
                             "price_tick", "limit_up", "limit_down",
                             "limit_model_applicable"))
        self._complete_holiday_limits()
        if self.etf_dir is not None:
            manifest_path = self.etf_dir / "manifest.json"
            if not manifest_path.is_file():
                raise SeriesError(f"ETF evidence manifest not found: {manifest_path}")
            self.etf_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self._load(self.etf_dir, self._etf,
                       ("trade_date", "open", "high", "low", "close", "turnover",
                        "trade_status", "adjusted_close"))

    def _complete_holiday_limits(self) -> int:
        """Derive ordinary limits for post-holiday bars left undecidable.

        The enriched product treats any gap longer than seven days as a
        resumption and emits no limits. For an exchange holiday the ordinary
        band does apply, and the provider preclose can be cross-checked against
        the previous observed close. Rows without that evidence (IPO first bar,
        ex-rights or relisting disagreements) stay undecidable and still fail
        closed. The evidence product on disk is never modified.
        """
        completed = 0
        for table in self._enriched.values():
            previous_close = None
            for _, row in sorted(table.items()):
                if row.get("limit_model_applicable") is not True and previous_close is not None:
                    completion = complete_long_holiday_limit(
                        row.get("preclose"), previous_close,
                        row.get("limit_ratio"), row.get("price_tick"),
                        row.get("high"), row.get("low"))
                    if completion is not None:
                        row["limit_up"] = completion.limit_up
                        row["limit_down"] = completion.limit_down
                        row["limit_model_applicable"] = True
                        row["limit_completion_basis"] = completion.basis
                        completed += 1
                previous_close = row.get("close")
        self.limit_completions = completed
        return completed

    def etf_asset_types(self) -> dict[str, AssetType]:
        types: dict[str, AssetType] = {}
        for entry in self.etf_manifest.get("files", []):
            symbol, value = entry.get("symbol"), entry.get("asset_type")
            if isinstance(symbol, str) and value in _ASSET_TYPES:
                types[symbol] = _ASSET_TYPES[value]
        return types

    def adjusted_close(self, symbol: str, day: str) -> float | None:
        row = self._adjusted.get(symbol, {}).get(day)
        value = row.get("close_adjusted") if row else None
        return float(value) if value is not None else None

    def enriched(self, symbol: str, day: str) -> dict | None:
        return self._enriched.get(symbol, {}).get(day)

    def etf_bar(self, symbol: str, day: str) -> dict | None:
        return self._etf.get(symbol, {}).get(day)

    def etf_bar_table(self, symbol: str) -> dict[str, dict]:
        return self._etf.get(symbol, {})

    def etf_manifest_symbols(self) -> list[str]:
        return [entry["symbol"] for entry in self.etf_manifest.get("files", [])
                if isinstance(entry.get("symbol"), str)]


def _load_registry(project_root: Path, registry_path: Path) -> DatasetRegistry:
    registry = DatasetRegistry(_inside(project_root, registry_path), project_root)
    for name in ("stock_daily", "etf_daily", "security_metadata", "sse_calendar"):
        if name not in registry.config["datasets"]:
            raise SeriesError(f"Registry does not register {name}")
    return registry


def _manifest_files(registry: DatasetRegistry, name: str) -> tuple[Path, dict]:
    entry = registry.config["datasets"][name]
    path = registry._inside(registry.project_root / entry["manifest"])
    return path, json.loads(path.read_text(encoding="utf-8"))


def _load_listing_candidates(registry: DatasetRegistry) -> dict[str, dict]:
    path, manifest = _manifest_files(registry, "security_metadata")
    candidates: dict[str, dict] = {}
    for entry in manifest.get("files", []):
        file_path = _entry_path(path, entry)
        if "listing" not in file_path.name:
            continue
        for row in _read_rows(file_path, ("symbol", "exchange", "source_listing_date",
                                          "source_termination_date")):
            symbol = row.get("symbol")
            listed_on = row.get("source_listing_date")
            terminated_on = row.get("source_termination_date")
            if isinstance(terminated_on, datetime):
                terminated_on = terminated_on.date()
            if isinstance(symbol, str) and isinstance(listed_on, date):
                candidates[symbol] = {"listed_on": listed_on, "exchange": row.get("exchange"),
                                      "delist_date": terminated_on if isinstance(terminated_on, date) else None}
    if not candidates:
        raise SeriesError("Security metadata registers no listing candidates")
    return candidates


def _load_calendar(registry: DatasetRegistry, calendar_path: Path | None) -> tuple[list[date], Path, frozenset[str]]:
    if calendar_path is not None:
        path = _inside(registry.project_root, calendar_path)
    else:
        manifest_path, manifest = _manifest_files(registry, "sse_calendar")
        entry = manifest.get("files", [{}])[0]
        path = registry._inside(_entry_path(manifest_path, entry))
    rows = _read_rows(path, ("calendar_date", "exchange", "is_scheduled_open"))
    open_dates = sorted({row["calendar_date"] for row in rows if row.get("is_scheduled_open")})
    if not open_dates:
        raise SeriesError("Calendar contains no scheduled open day")
    exchanges = frozenset(str(row.get("exchange")) for row in rows if row.get("exchange"))
    return open_dates, path, exchanges


def _load_symbol_sources(registry: DatasetRegistry, request: SeriesRequest,
                         *, etf_evidence_symbols: frozenset[str] = frozenset()
                         ) -> tuple[list[SymbolSource], list[dict]]:
    """Read registered daily files for the requested symbols.

    Selection is deterministic: entries from both datasets are merged and
    sorted by symbol before the optional cap applies, so a capped run never
    depends on dataset order.

    An ETF evidence product is authoritative for the symbols it covers: it
    carries the adjusted close and the asset type, while the registry also
    lists several ETF codes under ``stock_daily``. Keeping that registered
    entry would mislabel the fund as a stock and then exclude it for lacking
    an adjusted price in the stock-only adjusted product. Such entries are
    dropped here with a recorded reason instead of being silently merged.
    """
    collected: list[tuple[str, str, Path, Mapping]] = []
    for dataset in ("stock_daily", "etf_daily"):
        manifest_path, manifest = _manifest_files(registry, dataset)
        for entry in manifest.get("files", []):
            symbol = entry.get("symbol")
            if isinstance(symbol, str):
                collected.append((symbol, dataset, manifest_path, entry))
    collected.sort(key=lambda item: item[0])
    if request.symbols:
        wanted = set(request.symbols)
        collected = [item for item in collected if item[0] in wanted]
    if request.max_symbols is not None:
        collected = collected[:request.max_symbols]

    sources: list[SymbolSource] = []
    skipped: list[dict] = []
    if etf_evidence_symbols:
        retained = []
        for item in collected:
            if item[0] in etf_evidence_symbols:
                skipped.append({"symbol": item[0],
                                "reason": "registered_source_superseded_by_etf_evidence",
                                "dataset": item[1]})
            else:
                retained.append(item)
        collected = retained
    for symbol, dataset, manifest_path, entry in collected:
        path = registry._inside(_entry_path(manifest_path, entry))
        digest = entry.get("sha256") or entry.get("output_sha256")
        if request.verify_hashes:
            if not isinstance(digest, str) or _sha256(path) != digest:
                skipped.append({"symbol": symbol, "reason": "registered_hash_mismatch_or_missing"})
                continue
        available_columns = set(_parquet_module().read_schema(path).names)
        if dataset == "etf_daily" and "asset_type" not in available_columns:
            # Older etf_daily archives were normalised with the stock schema and
            # carry no asset_type column. Missing type evidence must exclude the
            # symbol with a stated reason, never raise from column projection.
            skipped.append({"symbol": symbol, "reason": "etf_asset_type_column_missing"})
            continue
        columns = ["trade_date", "open", "high", "low", "close"]
        if dataset == "etf_daily":
            columns.append("asset_type")
        elif dataset == "stock_daily":
            # D3 (2026-11-10): the registered stock daily is the verified
            # share-volume source. Older archived products may lack the column;
            # a missing one must surface as an explicit exclusion rather than
            # an exception from pyarrow's column projection.
            if "volume_shares_reported" in available_columns:
                columns.append("volume_shares_reported")
        rows = []
        for row in _read_rows(path, columns):
            day = row.get("trade_date")
            day = day.date() if isinstance(day, datetime) else day
            if not isinstance(day, date):
                skipped.append({"symbol": symbol, "reason": "row_without_trade_date"})
                continue
            volume = row.get("volume_shares_reported")
            if volume is not None and not isinstance(volume, int):
                raise SeriesError(f"provider share volume is not integral for {symbol}")
            rows.append({"trade_date": day, "open": float(row["open"]), "high": float(row["high"]),
                         "low": float(row["low"]), "close": float(row["close"]),
                         "asset_type": row.get("asset_type"),
                         "volume_shares_reported": volume})
        rows.sort(key=lambda item: item["trade_date"])
        asset_value = rows[0]["asset_type"] if dataset == "etf_daily" and rows else "stock"
        sources.append(SymbolSource(symbol, dataset, _ASSET_TYPES.get(str(asset_value)),
                                    tuple(rows), path))
    return sources, skipped


def _etf_sources(derivatives: _DerivativeIndex, request: SeriesRequest
                 ) -> tuple[list[SymbolSource], list[dict]]:
    """ETF symbols from the ETF evidence product, with provider listing dates."""
    sources: list[SymbolSource] = []
    skipped: list[dict] = []
    types = derivatives.etf_asset_types()
    entries = {entry.get("symbol"): entry for entry in derivatives.etf_manifest.get("files", [])}
    for symbol in sorted(derivatives.etf_manifest_symbols()):
        if request.symbols and symbol not in set(request.symbols):
            continue
        entry = entries.get(symbol, {})
        asset_type = types.get(symbol)
        if asset_type is None:
            skipped.append({"symbol": symbol, "reason": "asset_type_unmapped"})
            continue
        listed_on = entry.get("listed_on")
        if isinstance(listed_on, datetime):
            listed_on = listed_on.date()
        elif isinstance(listed_on, str):
            try:
                listed_on = date.fromisoformat(listed_on)
            except ValueError:
                listed_on = None
        if not isinstance(listed_on, date):
            skipped.append({"symbol": symbol, "reason": "provider_listing_date_missing"})
            continue
        terminated_on = entry.get("terminated_on")
        if isinstance(terminated_on, str):
            try:
                terminated_on = date.fromisoformat(terminated_on)
            except ValueError:
                terminated_on = None
        exchange = entry.get("exchange")
        rows = []
        for day, row in sorted(derivatives.etf_bar_table(symbol).items()):
            rows.append({"trade_date": date.fromisoformat(day), "open": row.get("open"),
                         "high": row.get("high"), "low": row.get("low"), "close": row.get("close"),
                         "asset_type": None})
        if not rows:
            skipped.append({"symbol": symbol, "reason": "no_bars_in_product"})
            continue
        tracking_index = entry.get("tracking_index")
        sources.append(SymbolSource(symbol, "etf_evidence", asset_type, tuple(rows),
                                    Path(entry.get("path", "")),
                                    exchange=exchange if isinstance(exchange, str) else None,
                                    provider_listed_on=listed_on,
                                    provider_delist_date=terminated_on if isinstance(terminated_on, date) else None,
                                    provider_tracking_index=tracking_index if isinstance(tracking_index, str) else None))
    return sources, skipped


def _validate_symbol(source: SymbolSource, derivatives: _DerivativeIndex, assume: frozenset[str],
                     since: date, through: date) -> str | None:
    """Prove every bar that can reach a payload is contract-valid.

    Only the range ``[since, through]`` is checked: ``since`` is the oldest bar
    the earliest session's trailing window can still contain, so evidence older
    than the series window never enters a payload and its coverage gaps do not
    block the symbol. Validating this whole range is what makes the per-session
    build safe: every session window is a subset of it.
    """
    if "turnover_provider_reported" not in assume:
        return "turnover_assumption_not_granted"
    if "session_close_availability" not in assume:
        return "available_at_assumption_not_granted"
    for row in source.rows:
        if row["trade_date"] > through or row["trade_date"] < since:
            continue
        key = row["trade_date"].isoformat()
        if source.dataset == "etf_evidence":
            bar = derivatives.etf_bar(source.symbol, key)
            if bar is None:
                return "etf_coverage_missing"
            if bar.get("turnover") is None:
                return "turnover_unavailable"
            if bar.get("trade_status") is None:
                return "tradability_unavailable"
            if bar.get("adjusted_close") is None:
                return "adjusted_close_unavailable"
            continue
        enriched = derivatives.enriched(source.symbol, key)
        if enriched is None:
            return "enriched_coverage_missing"
        if enriched.get("turnover_cny_reported") is None:
            return "turnover_unavailable"
        if enriched.get("provider_trade_status") is None:
            return "tradability_unavailable"
        if derivatives.adjusted_close(source.symbol, key) is None:
            return "adjusted_close_unavailable"
        # D3: an archived stock product without a verified share-volume column
        # must fail closed. Never back-fill from turnover, tick volume or a lot
        # estimate; the symbol is excluded with a precise reason instead.
        if source.dataset == "stock_daily" and row.get("volume_shares_reported") is None:
            return "volume_unavailable"
    return None


def _window_floor(source: SymbolSource, earliest: date, trailing_window: int) -> date:
    """Oldest bar the earliest session's trailing window can still contain."""
    observable = bisect_right(source.rows, earliest, key=lambda row: row["trade_date"])
    window = source.rows[max(0, observable - trailing_window):observable]
    return window[0]["trade_date"] if window else earliest


def _log_reasons(log: dict[str, int] | None, reasons) -> None:
    if log is not None:
        for reason in reasons:
            log[reason] = log.get(reason, 0) + 1


def _session_bars(source: SymbolSource, session: date, derivatives: _DerivativeIndex,
                  decision_time: time, security: Security | None = None,
                  reason_log: dict[str, int] | None = None,
                  completion_log: dict[str, int] | None = None) -> list[DailyBar]:
    """Trailing window of contract-valid bars for one symbol at one session.

    The window is taken from the bars observable at this session, not from the
    end of the file: a session early in the window must still see its own full
    trailing history.
    """
    decision_at = datetime.combine(session, decision_time, CHINA_TIME)
    observable = bisect_right(source.rows, session, key=lambda row: row["trade_date"])
    window = source.rows[max(0, observable - ENGINE_TRAILING_WINDOW_SESSIONS):observable]
    bars: list[DailyBar] = []
    for row in window:
        key = row["trade_date"].isoformat()
        if source.dataset == "etf_evidence":
            # The ETF evidence product carries prices, turnover, trade status and
            # the adjusted close in one file, but no registered price-limit
            # columns. D4 v1 cannot decide its buy/sell sides, so this side stays
            # degraded; the bundle declares TRADABILITY_SCOPE_GAP (T2).
            bar = derivatives.etf_bar(source.symbol, key)
            tradable = bool(int(bar["trade_status"]) == 1)
            _log_reasons(reason_log, () if tradable else ("provider_trade_status_halt",))
            bars.append(DailyBar(
                symbol=source.symbol, trade_date=row["trade_date"],
                open=row["open"], high=row["high"], low=row["low"], close=row["close"],
                turnover=float(bar["turnover"]),
                available_at=decision_at,
                adjusted_close=float(bar["adjusted_close"]),
                volume=None,
                tradable=tradable,
                buyable=tradable,
                sellable=tradable,
            ))
            continue
        enriched = derivatives.enriched(source.symbol, key)
        if completion_log is not None and enriched.get("limit_completion_basis"):
            completion_log["applied"] = completion_log.get("applied", 0) + 1
        verdict = derive_tradability(BarEvidence(
            trade_date=row["trade_date"], high=row["high"], low=row["low"],
            provider_trade_status=enriched.get("provider_trade_status"),
            limit_up=enriched.get("limit_up"),
            limit_down=enriched.get("limit_down"),
            limit_model_applicable=enriched.get("limit_model_applicable"),
            listed_on=security.listed_on if security is not None else None,
            delist_date=security.delist_date if security is not None else None,
            listing_verified=(bool(security.historical_metadata_verified)
                              if security is not None else False),
        ))
        _log_reasons(reason_log, verdict.reasons)
        # D3 fixed the caliber as shares. Only the registered stock_daily product
        # is a verified source; every ETF bar keeps volume=None (never inferred).
        volume = row.get("volume_shares_reported") if source.dataset == "stock_daily" else None
        bars.append(DailyBar(
            symbol=source.symbol, trade_date=row["trade_date"],
            open=row["open"], high=row["high"], low=row["low"], close=row["close"],
            turnover=float(enriched["turnover_cny_reported"]),
            available_at=decision_at,
            adjusted_close=derivatives.adjusted_close(source.symbol, key),
            volume=volume,
            tradable=verdict.tradable,
            buyable=verdict.buyable,
            sellable=verdict.sellable,
        ))
    return bars


def _load_verified_listing_symbols(path: Path | None) -> frozenset[str]:
    """Symbols whose listing date was cross-checked against an official list.

    Supplying a report is an explicit act: an empty or malformed report must
    never silently leave the gate in its fail-closed state under the appearance
    of having been checked.
    """
    if path is None:
        return frozenset()
    report_path = Path(path)
    if not report_path.is_file():
        raise SeriesError(f"listing verification report not found: {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    verified = frozenset(
        str(item["symbol"]) for item in report.get("comparisons", [])
        if item.get("verified") is True and item.get("outcome") == "match")
    if not verified:
        raise SeriesError(f"listing verification has no matched symbols: {report_path}")
    return verified


def _load_verified_stock_symbols(path: Path | None) -> frozenset[str]:
    """Stocks whose listing date agrees across two independent providers.

    Uses the same strict rule as the ETF report: explicit supply, exact match,
    and a refusal on an empty/malformed report so a silent fail-closed cannot
    masquerade as a completed cross-check.
    """
    return _load_verified_listing_symbols(path)


def _load_official_index_map(path: Path | None) -> dict[str, str]:
    """Official tracking-index names keyed by symbol, from a verification report.

    Only rows explicitly recorded as replaceable contribute. Supplying a report
    is an explicit act: an empty or malformed report must never silently fall
    back to name-derived values under the appearance of having been checked.
    """
    if path is None:
        return {}
    report_path = Path(path)
    if not report_path.is_file():
        raise SeriesError(f"index verification report not found: {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    index_map: dict[str, str] = {}
    for item in report.get("comparisons", []):
        symbol, official = item.get("symbol"), item.get("replacement_index")
        if (item.get("replace_with_official") is True
                and isinstance(symbol, str) and isinstance(official, str)
                and official.strip()):
            index_map[symbol] = official
    if not index_map:
        raise SeriesError(f"index verification has no replacements: {report_path}")
    return index_map


def _build_securities(eligible: Sequence[SymbolSource], candidates: Mapping[str, dict],
                      assume: frozenset[str],
                      verified_listing: frozenset[str] = frozenset(),
                      official_index: Mapping[str, str] | None = None,
                      verified_stock_listing: frozenset[str] = frozenset()
                      ) -> tuple[dict[str, Security], list[dict]]:
    securities: dict[str, Security] = {}
    excluded: list[dict] = []
    official_index = official_index or {}
    for source in eligible:
        if source.dataset == "etf_evidence":
            listed_on, delist_date, exchange = (source.provider_listed_on, source.provider_delist_date,
                                                source.exchange)
        else:
            candidate = candidates.get(source.symbol)
            if candidate is None:
                excluded.append({"symbol": source.symbol, "reason": "listing_date_candidate_missing"})
                continue
            listed_on, delist_date = candidate["listed_on"], candidate.get("delist_date")
            exchange = candidate.get("exchange")
        if not isinstance(exchange, str) or not exchange:
            excluded.append({"symbol": source.symbol, "reason": "exchange_unavailable"})
            continue
        if "lot_size_conventional_default" not in assume:
            excluded.append({"symbol": source.symbol, "reason": "buy_lot_size_assumption_not_granted"})
            continue
        if "settlement_conventional_default" not in assume:
            excluded.append({"symbol": source.symbol, "reason": "settlement_assumption_not_granted"})
            continue
        # Identity gate opens only on an exact two-provider cross-check: an ETF
        # against the official exchange fund list, or a stock against the second
        # provider (BaoStock ipoDate) with the official exchange snapshot. Every
        # other symbol stays fail-closed, and no verification boolean other than
        # the two identity flags is inferred. Lifecycle intervals, delisting
        # boundaries, financial vintages and industry lookthrough stay closed.
        if source.dataset == "etf_evidence":
            listing_cross_checked = source.symbol in verified_listing
        else:
            listing_cross_checked = source.symbol in verified_stock_listing
        # An official exchange index name, when explicitly supplied and verified,
        # replaces the provider's name-derived value. This changes only the index
        # identity used for ETF deduplication; it never opens a gate or marks any
        # other field verified. Stocks keep None until a source exists.
        tracking_index = source.provider_tracking_index
        if source.dataset == "etf_evidence" and source.symbol in official_index:
            tracking_index = official_index[source.symbol]
        try:
            securities[source.symbol] = Security(
                symbol=source.symbol,
                asset_type=source.asset_type,
                listed_on=listed_on,
                exchange=exchange,
                delist_date=delist_date,
                buy_lot_size=100,
                settlement_sessions=1,
                industry_exposure={},
                tracking_index=tracking_index,
                historical_metadata_verified=listing_cross_checked,
                lookthrough_verified=False,
                eligible_for_new_positions=listing_cross_checked,
            )
        except ValueError as exc:
            # A contradictory security master (e.g. termination before listing)
            # excludes the symbol with the contract's own reason, never a guess.
            excluded.append({"symbol": source.symbol, "reason": "security_master_invalid",
                             "detail": str(exc)})
    return securities, excluded


def _tally(excluded: Iterable[Mapping[str, str]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in excluded:
        counts[item["reason"]] = counts.get(item["reason"], 0) + 1
    return dict(sorted(counts.items()))


def build_series(project_root: Path, request: SeriesRequest, output_root: Path,
                 registry_path: Path | None = None) -> dict:
    """Build one candidate series and return its index document.

    Exclusions and declared assumptions are reported, never hidden. The result
    is written under ``output_root/<series_id>`` and re-read from disk before
    the index claims success.
    """
    project_root = Path(project_root).resolve()
    output_root = _inside(project_root, Path(output_root))
    registry = _load_registry(project_root, Path(registry_path or project_root / "config/datasets.json"))

    try:
        registry.validate_for_backtest()
        admission = {"status": "admitted", "reason": None}
    except DataNotReady as exc:
        admission = {"status": "blocked", "reason": str(exc)}
    except (ValueError, OSError, KeyError, TypeError) as exc:
        admission = {"status": "unavailable", "reason": f"Invalid registry evidence: {exc}"}

    candidates = _load_listing_candidates(registry)
    open_dates, calendar_path, calendar_exchanges = _load_calendar(registry, request.calendar_path)
    open_date_set = set(open_dates)
    derivatives = _DerivativeIndex(request.adjusted_dir, request.enriched_dir, request.etf_dir)
    derivatives.load()
    etf_sources: list[SymbolSource] = []
    etf_skipped: list[dict] = []
    if request.etf_dir is not None:
        etf_sources, etf_skipped = _etf_sources(derivatives, request)
    # ETF evidence is the only backtest-ready source for these codes: it has
    # the adjusted close and asset type. Resolve it first so registered daily
    # entries for the same symbols are dropped with a stated reason, then put
    # evidence ahead of any remaining sources before the duplicate check.
    evidence_symbols = frozenset(source.symbol for source in etf_sources)
    sources, skipped = _load_symbol_sources(registry, request,
                                            etf_evidence_symbols=evidence_symbols)
    sources = etf_sources + sources
    skipped.extend(etf_skipped)
    # Two bar sources for one symbol would duplicate rows, so any surviving
    # duplicate is recorded and dropped rather than silently merged.
    unique: list[SymbolSource] = []
    seen: set[str] = set()
    for source in sources:
        if source.symbol in seen:
            skipped.append({"symbol": source.symbol, "reason": "duplicate_symbol_source",
                            "dataset": source.dataset})
            continue
        seen.add(source.symbol)
        unique.append(source)
    sources = unique

    assume = frozenset(request.assume)
    gaps = {LISTING_GAP, TRADABILITY_SCOPE_GAP}
    if derivatives.limit_completions:
        gaps.add(LIMIT_COMPLETION_GAP)
    # D3 fixed the volume caliber as shares. A supply gap remains only when the
    # series actually contains symbols without a verified share-volume source
    # (ETF products); a pure stock series no longer carries a pending-decision gap.
    if any(source.dataset != "stock_daily" for source in sources):
        gaps.add(VOLUME_GAP)
    factor_index: dict[str, dict[str, dict]] = {}
    if request.factors_dir is not None:
        from .factors import load_factor_index
        factor_index = load_factor_index(request.factors_dir)
        # The factor product keeps original_version_verified=false for every
        # observation, which is the gap that keeps stock selection empty.
        gaps.add(FACTOR_VERSION_GAP)
    else:
        gaps.add(FACTOR_GAP)
    if admission["status"] != "admitted":
        gaps.add(ADMISSION_GAP)
    for name in request.assume:
        gaps.add(ASSUMPTIONS[name][1])

    excluded: list[dict] = list(skipped)
    # Candidate sessions come from every source, not only eligible ones, so the
    # validation floor below is known before any symbol is accepted.
    candidate_dates = sorted({row["trade_date"] for source in sources for row in source.rows
                              if request.start <= row["trade_date"] <= request.end
                              and row["trade_date"] in open_date_set})
    earliest = candidate_dates[0] if candidate_dates else request.start

    eligible: list[SymbolSource] = []
    for source in sources:
        if source.asset_type is None:
            excluded.append({"symbol": source.symbol, "reason": "asset_type_unmapped"})
            continue
        if not any(request.start <= row["trade_date"] <= request.end for row in source.rows):
            excluded.append({"symbol": source.symbol, "reason": "no_bars_in_window"})
            continue
        since = _window_floor(source, earliest, request.trailing_window)
        reason = _validate_symbol(source, derivatives, assume, since, request.end)
        if reason is not None:
            excluded.append({"symbol": source.symbol, "reason": reason})
            continue
        eligible.append(source)

    verified_listing = _load_verified_listing_symbols(request.etf_listing_verification)
    official_index = _load_official_index_map(request.etf_index_verification)
    verified_stock_listing = _load_verified_stock_symbols(request.stock_listing_verification)
    securities, security_exclusions = _build_securities(eligible, candidates, assume,
                                                         verified_listing, official_index,
                                                         verified_stock_listing)
    excluded.extend(security_exclusions)
    included = [source for source in eligible if source.symbol in securities]

    # A price history that starts before its listing candidate is a documented
    # discrepancy; such a symbol cannot receive a nonnegative listing age.
    for source in list(included):
        first_bar = source.rows[0]["trade_date"]
        if first_bar < securities[source.symbol].listed_on:
            excluded.append({"symbol": source.symbol, "reason": "price_precedes_listing_candidate"})
            included.remove(source)
            del securities[source.symbol]

    # The registered calendar is a single exchange's planned sessions. Using it
    # for another exchange's securities is recorded as a gap, not assumed away:
    # the independent SZSE calendar exists but is not registered yet (§8.5).
    for symbol in sorted(securities):
        exchange = str(candidates.get(symbol, {}).get("exchange") or "")
        if exchange and calendar_exchanges and exchange not in calendar_exchanges:
            gaps.add(f"calendar_exchange_unverified:{exchange}")

    session_dates = sorted({row["trade_date"] for source in included for row in source.rows
                            if request.start <= row["trade_date"] <= request.end
                            and row["trade_date"] in open_date_set})
    # An empty series is a diagnostic, not a failure: the index then carries the
    # exclusion tally that says exactly which contract field blocked each
    # symbol. Input problems still raise before this point.

    series_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    series_dir = output_root / series_id
    (series_dir / "sessions").mkdir(parents=True)

    sessions_index = []
    reason_totals: dict[str, int] = {}
    applied_total = 0
    for session in session_dates:
        decision_at = datetime.combine(session, request.decision_time, CHINA_TIME)
        bars: list[DailyBar] = []
        session_reasons: dict[str, int] = {}
        completion_log: dict[str, int] = {}
        for source in sorted(included, key=lambda item: item.symbol):
            bars.extend(_session_bars(source, session, derivatives,
                                      request.decision_time, securities.get(source.symbol),
                                      reason_log=session_reasons,
                                      completion_log=completion_log))
        session_applied = completion_log.get("applied", 0)
        applied_total += session_applied
        for reason, count in session_reasons.items():
            reason_totals[reason] = reason_totals.get(reason, 0) + count
        if not bars:
            continue
        factors = []
        for symbol in sorted(securities):
            for report_date, row in sorted(factor_index.get(symbol, {}).items()):
                available_at = row.get("available_at")
                if isinstance(available_at, datetime) and available_at <= decision_at:
                    factors.append({"symbol": symbol,
                                    "quality": row.get("quality"),
                                    "value": row.get("value"),
                                    "available_at": _iso(available_at),
                                    "original_version_verified": bool(row.get("original_version_verified"))})
        payload = {
            "schema_version": SCHEMA_VERSION,
            "source_kind": SOURCE_KIND,
            "decision_at": _iso(decision_at),
            "securities": [{
                "symbol": security.symbol,
                "exchange": security.exchange,
                "asset_type": security.asset_type.value,
                "listed_on": _iso(security.listed_on),
                "delist_date": _iso(security.delist_date) if security.delist_date else None,
                "buy_lot_size": security.buy_lot_size,
                "settlement_sessions": security.settlement_sessions,
                "industry_exposure": dict(security.industry_exposure),
                "tracking_index": security.tracking_index,
                "historical_metadata_verified": security.historical_metadata_verified,
                "lookthrough_verified": security.lookthrough_verified,
                "eligible_for_new_positions": security.eligible_for_new_positions,
            } for security in securities.values()],
            "bars": [{
                "symbol": bar.symbol, "trade_date": _iso(bar.trade_date),
                "open": bar.open, "high": bar.high, "low": bar.low, "close": bar.close,
                "turnover": bar.turnover, "available_at": _iso(bar.available_at),
                "adjusted_close": bar.adjusted_close, "volume": bar.volume,
                "tradable": bar.tradable, "buyable": bar.buyable, "sellable": bar.sellable,
            } for bar in bars],
            "tradability_reasons": dict(sorted(session_reasons.items())),
            "post_holiday_limits_applied": session_applied,
            "factors": factors,
            "listing_age_sessions": {
                symbol: max(0, bisect_right(open_dates, session) - bisect_left(open_dates, security.listed_on))
                for symbol, security in securities.items()
            },
        }
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "source_kind": SOURCE_KIND,
            "readiness_gaps": sorted(gaps),
            "payload": "payload.json",
            "payload_sha256": hashlib.sha256(_json_bytes(payload)).hexdigest(),
            "purpose": "candidate_snapshot_series",
            "series_id": series_id,
            "trade_date": _iso(session),
            "decision_at": _iso(decision_at),
            "availability_basis": "session_close" if "session_close_availability" in assume else "none",
            "availability_decision": "D1-a" if "session_close_availability" in assume else None,
            "securities": len(payload["securities"]),
            "bars": len(payload["bars"]),
            "tradability_reasons": dict(sorted(session_reasons.items())),
            "post_holiday_limits_applied": session_applied,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        session_dir = series_dir / "sessions" / session.strftime("%Y%m%d")
        session_dir.mkdir()
        _write_once(session_dir / "payload.json", _json_bytes(payload))
        manifest_bytes = _json_bytes(manifest)
        _write_once(session_dir / "manifest.json", manifest_bytes)
        sessions_index.append({
            "trade_date": _iso(session),
            "manifest": f"sessions/{session.strftime('%Y%m%d')}/manifest.json",
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "payload_sha256": manifest["payload_sha256"],
            "securities": manifest["securities"],
            "bars": manifest["bars"],
        })

    off_calendar = sorted({_iso(row["trade_date"]) for source in included for row in source.rows
                           if request.start <= row["trade_date"] <= request.end
                           and row["trade_date"] not in open_date_set})
    reason_classes: dict[str, int] = {}
    for reason, count in reason_totals.items():
        name = reason_class(reason)
        reason_classes[name] = reason_classes.get(name, 0) + count
    index = {
        "series_id": series_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "system_version": __version__,
        "purpose": "candidate_snapshot_series",
        "synthetic": False,
        "historical_data_admitted": admission["status"] == "admitted",
        "registry_admission_at_build": admission,
        "window": {"start": _iso(request.start), "end": _iso(request.end)},
        "decision_time": request.decision_time.isoformat(),
        "timezone": "+08:00",
        "trailing_window_sessions": request.trailing_window,
        "assumptions": [{"name": name, "derivation": ASSUMPTIONS[name][0],
                         "readiness_gap": ASSUMPTIONS[name][1]} for name in sorted(request.assume)],
        "readiness_gaps": sorted(gaps),
        "tradability_reasons": dict(sorted(reason_totals.items())),
        "tradability_reason_classes": dict(sorted(reason_classes.items())),
        # The loaded product may cover thousands of symbols even when the
        # series uses a handful; keep the two scopes separate so a report never
        # implies all derived bars were actually consumed.
        "post_holiday_limits_completed_in_product": derivatives.limit_completions,
        "post_holiday_limits_applied_in_series": applied_total,
        "sources": {
            "registry": str(registry.registry_path),
            "calendar": str(calendar_path),
            "calendar_exchanges": sorted(calendar_exchanges),
            "adjusted_prices": str(Path(request.adjusted_dir).resolve()),
            "enriched_daily_bars": str(Path(request.enriched_dir).resolve()),
            "factors": str(Path(request.factors_dir).resolve()) if request.factors_dir else None,
            "etf": str(Path(request.etf_dir).resolve()) if request.etf_dir else None,
            "etf_listing_verification":
                str(Path(request.etf_listing_verification).resolve())
                if request.etf_listing_verification else None,
            "verified_listing_symbols_opened":
                sum(1 for security in securities.values()
                    if security.eligible_for_new_positions),
            "etf_index_verification":
                str(Path(request.etf_index_verification).resolve())
                if request.etf_index_verification else None,
            "official_tracking_indices_applied":
                sum(1 for source in included
                    if source.dataset == "etf_evidence" and source.symbol in official_index),
            "stock_listing_verification":
                str(Path(request.stock_listing_verification).resolve())
                if request.stock_listing_verification else None,
            "verified_stock_symbols_opened":
                sum(1 for security in securities.values()
                    if security.asset_type in (AssetType.STOCK,)
                    and security.eligible_for_new_positions),
        },
        "symbols": {
            "requested": list(request.symbols),
            "included": sorted(securities),
            "excluded_count": len(excluded),
            "excluded_reasons": _tally(excluded),
        },
        "sessions": sessions_index,
        "bars_on_non_calendar_days": off_calendar,
        "notes": [
            "Bundles carry declared assumptions as readiness gaps and are refused by load_snapshot until the underlying evidence exists.",
            "Security metadata stays explicitly unverified, so the engine excludes these securities from new positions.",
            "Factors carry original_version_verified=false until original announcement vintages exist, so stock selection stays empty by design.",
        ],
    }
    index["self_check"] = _verify_series(series_dir, index)
    _write_once(series_dir / "series.json", _json_bytes(index))
    return index


def _verify_series(series_dir: Path, index: Mapping) -> dict:
    """Re-read every bundle from disk and reconstruct the engine snapshot."""
    reconstructed = 0
    for entry in index["sessions"]:
        manifest_path = series_dir / entry["manifest"]
        payload_path = manifest_path.parent / "payload.json"
        if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != entry["manifest_sha256"]:
            raise SeriesError(f"Manifest hash mismatch: {entry['trade_date']}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if hashlib.sha256(payload_path.read_bytes()).hexdigest() != manifest["payload_sha256"]:
            raise SeriesError(f"Payload hash mismatch: {entry['trade_date']}")
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        securities = {}
        for record in payload["securities"]:
            security = Security(**{**record, "asset_type": AssetType(record["asset_type"]),
                                    "listed_on": date.fromisoformat(record["listed_on"]),
                                    "delist_date": (date.fromisoformat(record["delist_date"])
                                                    if record.get("delist_date") else None)})
            securities[security.symbol] = security
        histories: dict[str, list[DailyBar]] = {symbol: [] for symbol in securities}
        for record in payload["bars"]:
            histories[record["symbol"]].append(DailyBar(
                symbol=record["symbol"], trade_date=date.fromisoformat(record["trade_date"]),
                open=record["open"], high=record["high"], low=record["low"], close=record["close"],
                turnover=record["turnover"],
                available_at=datetime.fromisoformat(record["available_at"]),
                adjusted_close=record["adjusted_close"], volume=record.get("volume"),
                tradable=record["tradable"],
                buyable=record["buyable"], sellable=record["sellable"]))
        stock_factors: dict[str, list] = {symbol: [] for symbol in securities}
        for record in payload["factors"]:
            stock_factors[record["symbol"]].append(StockFactorObservation(
                symbol=record["symbol"], quality=record["quality"], value=record["value"],
                available_at=datetime.fromisoformat(record["available_at"]),
                original_version_verified=record["original_version_verified"]))
        DataSnapshot(datetime.fromisoformat(payload["decision_at"]), securities,
                     {symbol: tuple(items) for symbol, items in histories.items()},
                     {symbol: tuple(items) for symbol, items in stock_factors.items()},
                     payload["listing_age_sessions"])
        reconstructed += 1
    return {"bundles_reconstructed": reconstructed,
            "payload_hashes_verified": reconstructed,
            "engine_compatible": bool(index["sessions"]) and reconstructed == len(index["sessions"])}
