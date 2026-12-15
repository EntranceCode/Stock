"""Input adapters for research. These do not establish formal data readiness."""
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math


LIMITATIONS = ["fixed_sample_is_not_a_dynamic_historical_universe", "calendar_is_observed_session_union_not_exchange_verified",
               "price_bands_reconstructed_with_unverified_IPO_relisting_and_ST_exceptions", "fee_parameters_are_scenario_assumptions_not_historical_account_rates",
               "historical_industry_unavailable_industry_constraint_not_applied", "original_corporate_action_coverage_unverified",
               "adjusted_price_vintages_and_correction_availability_unverified",
               "gross_dividends_settled_at_close_deferred_dividend_tax_not_modeled"]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def safe(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(key): safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe(item) for item in value]
    return value


def save(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(safe(value), handle, ensure_ascii=False, indent=2, allow_nan=False)


def load_raw(root, end):
    import pandas as pd
    import pyarrow.parquet as pq

    paths = sorted((root / "data/raw").glob("year=*/part-*.parquet"))
    if not paths:
        raise ValueError("No raw year partitions found")
    tables, inventory = [], []
    for path in paths:
        if int(path.parent.name.split("=")[1]) > int(end[:4]):
            continue
        digest = sha(path)
        table = pq.ParquetFile(path).read()
        if sha(path) != digest:
            raise ValueError("Source partition changed while being read")
        inventory.append({"path": str(path.resolve()), "sha256": digest, "rows": table.num_rows})
        tables.append(table.to_pandas())
    raw = pd.concat(tables, ignore_index=True)
    raw = raw.loc[raw["code"].str.match(r"^(sh\.(60|68)|sz\.(00|30))\d{4}$")].copy()
    raw["date"] = pd.to_datetime(raw["date"])
    raw = raw[raw["date"] <= end]
    # Exact repeats can be coalesced with a count. Conflicts cannot keep-last.
    before = len(raw)
    raw = raw.drop_duplicates()
    exact_repeats = before - len(raw)
    if raw.duplicated(["date", "code"]).any():
        raise ValueError("Conflicting duplicate code/date rows require source review")
    return raw, inventory, exact_repeats


def metrics(ledger):
    if not ledger.equity or ledger.issues:
        return {"withheld": True, "reasons": sorted(ledger.issues) or ["empty_account"]}
    import numpy as np

    nav = np.array([float(row["nav"]) for row in ledger.equity])
    previous = np.r_[float(ledger.initial_cash), nav[:-1]]
    returns = nav / previous - 1
    sd = returns.std(ddof=1) if len(returns) > 1 else 0
    return {"withheld": False, "interpretation": "conditional_price_account_scenario_not_investment_evidence",
            "net_change": float(nav[-1] / float(ledger.initial_cash) - 1),
            "annualized": float((nav[-1] / float(ledger.initial_cash)) ** (242 / len(nav)) - 1),
            "sharpe": float(returns.mean() / sd * np.sqrt(242)) if sd > 0 else None,
            "max_drawdown": min(row["drawdown"] for row in ledger.equity)}


def price_limits(code, day, preclose, is_st):
    """Bounded research reconstruction; not verified exchange reference prices.

    Historical ST/IPO/relisting exceptions are not silently called normal.
    Correct the explicit GEM date error in the old collector; exclude ST bands.
    """
    if not math.isfinite(preclose) or preclose <= 0 or is_st != 0:
        return None, None
    digits = code.split(".")[-1]
    if digits.startswith(("688", "689")):
        rate = Decimal("0.20")
    elif digits.startswith(("300", "301", "302")):
        rate = Decimal("0.20") if day >= "2020-08-24" else Decimal("0.10")
    elif digits.startswith(("60", "00")):
        rate = Decimal("0.10")
    else:
        return None, None
    price = Decimal(str(preclose))
    return (float((price * (1 + rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            float((price * (1 - rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)))


def sessions_from_frame(frame, start, end):
    sessions, differences = {}, 0
    for row in frame.loc[(frame["date"] >= start) & (frame["date"] <= end)].to_dict("records"):
        day = row.pop("date").date().isoformat()
        code = row["code"]
        up, down = price_limits(code, day, row["preclose"], row["is_st"])
        if up is not None and (row.get("limit_up") != up or row.get("limit_down") != down):
            differences += 1
        row["limit_up"], row["limit_down"] = up, down
        sessions.setdefault(day, {})[code] = row
    return sessions, differences
