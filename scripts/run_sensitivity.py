"""Replay single execution shocks against the frozen seven-group study, offline."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import FunctionType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hybrid_quant import annual
from hybrid_quant.accounting import Account, money
from hybrid_quant.market_inputs import safe
from hybrid_quant.replay import D, Fees, Ledger
from hybrid_quant.server import EQUAL_SHA, SENSITIVITY_SHA
from scripts.run_study import check_run, read, reference
from verify.audit_sensitivity import audit_book, require

REPORT = ROOT / "reports/execution-sensitivity.html"
EQUAL_REPORT = ROOT / "reports/equal-weight.html"
JOURNALS = ("orders", "decisions", "fills", "equity", "pending", "events")


@dataclass(frozen=True)
class Scenario:
    id: str
    label: str
    bps: int = 0
    minimum: int = 5
    commission: Decimal = D("0.0003")
    missed: tuple[str, str, str] | None = None

    def __post_init__(self):
        require(type(self.bps) is int and 0 <= self.bps < 10000
                and type(self.minimum) is int and self.minimum >= 0
                and self.commission.is_finite() and self.commission >= 0, "Invalid cost parameters")
        if self.missed is not None:
            require(len(self.missed) == 3 and self.missed[2] in ("buy", "sell") and not self.bps
                    and self.minimum == 5 and self.commission == D(".0003"), "Invalid single-open shock")


# One-variable cases plus a combined stress. All values are modeling assumptions.
COSTS = (
    Scenario("baseline", "冻结基线"),
    Scenario("low_minimum", "无最低佣金", minimum=0),
    Scenario("high_minimum", "每笔最低 10 元", minimum=10),
    Scenario("double_rate", "佣金万六", commission=D(".0006")),
    Scenario("slip_5", "滑点 5 基点", bps=5),
    Scenario("slip_10", "滑点 10 基点", bps=10),
    Scenario("slip_20", "滑点 20 基点", bps=20),
    Scenario("combined", "最低 10 元和滑点 10 基点", bps=10, minimum=10),
)


@dataclass(frozen=True)
class CostSchedule(Fees):
    bps: int = 0

    def charge(self, notional, side):
        # Execution shortfall is a cash cost, not a fictional intraday print.
        return super().charge(notional, side) + money(notional * self.bps / 10000)


class CostAccount(Account):
    def __init__(self, capital, schedule):
        super().__init__(capital, {})
        self.schedule = schedule

    def affordable_buy(self, requested, price, lot, rate, minimum, *, round_to_cents=False):
        # Start from the existing upper bound. A minimum fee is charged *in addition*
        # to shortfall, so increasing the commission rate alone would undercharge.
        qty = super().affordable_buy(requested, price, lot, rate, minimum, round_to_cents=round_to_cents)
        while qty:
            gross = money(price * qty)
            if gross + self.schedule.charge(gross, "buy") <= self.cash_balance:
                break
            qty -= lot
        return qty


class ScenarioLedger(Ledger):
    def __init__(self, capital, *, fee_overrides, case):
        require(set(fee_overrides) == annual.FUND, "Changed annual ETF sleeve")

        def schedule(source):
            return CostSchedule(case.commission, D(case.minimum), source.sell_tax, case.bps)

        super().__init__(capital, fees=schedule(Fees()),
                         fee_overrides={c: schedule(f) for c, f in fee_overrides.items()})
        self.account = CostAccount(capital, self.fees)
        self.missed = case.missed

    def execute_open(self, day, bars):
        # Only expose the shock at the matching opening. The original quote is
        # still used for closing decisions, valuations and subsequent sessions.
        if self.missed and day == self.missed[0]:
            _, code, side = self.missed
            bars = {**bars, code: {**bars[code], "_miss_side": side}}
        super().execute_open(day, bars)

    @staticmethod
    def execution_reason(bar, side, blocked):
        reason = Ledger.execution_reason(bar, side, blocked)
        if not reason and bar.get("_miss_side") == side:
            return "scenario_missed_open"
        return reason


def scenario_books(case, sessions, actions, targets, signals):
    """Bind only the ledger constructor, without mutating the frozen modules."""
    def factory(*args, **kwargs):
        return ScenarioLedger(*args, **kwargs, case=case)

    def bind(fn):
        # The audited callables are top-level functions without captured state.
        return FunctionType(fn.__code__, {**fn.__globals__, "Ledger": factory}, fn.__name__, fn.__defaults__)

    simulate = bind(annual.simulate)
    inputs = sessions, actions, targets
    books = {"stocks_cash": simulate(*inputs, {}, .5, 0), "mixed": simulate(*inputs, signals, .5, .5)}
    books["dynamic"], risk = bind(annual.dynamic)(*inputs, signals)
    for symbol in annual.CODES:
        hold = {min(sessions): {"chosen": "sh." + symbol}}
        books["hold_" + symbol] = simulate(*inputs, hold, .5, .5)
    return books, risk


def baseline_check(run, year, data, books, risk):
    """Refuse to perturb a mismatched baseline, including intra-year journals."""
    sessions, actions, targets, signals, proof = data
    directory = run / str(year)
    expected = read(run / "summary.json")["years"][str(year)]
    require(safe(proof) == read(run / "inputs.json")["years"][str(year)]
            and safe(signals) == read(directory / "signals.json")
            and safe([asdict(a) for a in actions]) == read(directory / "actions.json")
            and safe(risk) == read(directory / "risk.json"), "Changed annual inputs or decisions")
    require(tuple(books) == annual.GROUPS and len(sessions) == expected["sessions"], "Incomplete year")
    for group, book in books.items():
        for kind in JOURNALS:
            require(safe(getattr(book, kind)) == read(directory / f"{group}_{kind}.json"),
                    f"Baseline mismatch in {year}/{group}/{kind}")
        require(safe(annual.summarize(book)) == expected["groups"][group], "Baseline summary mismatch")


def shocks(books):
    """One common date/security/direction per counterfactual across all books."""
    hits = {}
    for group, book in books.items():
        for fill in book.fills:
            key = fill["date"], fill["code"], fill["side"]
            members = hits.setdefault(key, set())
            require(group not in members, "More than one fill at the same open for one group and side")
            members.add(group)
    return hits


def ranks(groups):
    for row in groups.values():
        row["rank"] = 1 + sum(other["nav"] > row["nav"] for other in groups.values())


def evaluate(case, books, data, baseline, affected):
    sessions, actions = data[:2]
    groups, missed = {}, None
    if case.missed:
        day, code, side = case.missed
        missed = dict(date=day, code=code, side=side, initial=day == sorted(sessions)[1],
                      asset="etf" if code in annual.FUND else "stock")
        require(affected, "Shock has no matching baseline trade")
    for group, book in books.items():
        hit = group in affected
        result = audit_book(book, sessions, actions, funds=annual.FUND, slippage_bps=case.bps,
                            minimum=case.minimum, commission=case.commission, missed=case.missed if hit else None)
        require(result["closing_nav"] == book.nav(), "Inconsistent final assets")
        if missed and not hit:
            require(all(getattr(book, k) == getattr(baseline[group], k) for k in JOURNALS),
                    "Unrelated group changed")
        if missed and hit:
            previously = [r for r in baseline[group].equity if r["date"] < day]
            require(book.equity[:len(previously)] == previously, "Shock affected earlier decisions")
            require([r for r in book.decisions if r["date"] < day] ==
                    [r for r in baseline[group].decisions if r["date"] < day], "Prior orders changed")
        for row, cash in zip(book.equity, books["stocks_cash"].equity, strict=True):
            stocks = {c: p for c, p in row["holdings"].items() if c not in annual.FUND}
            require(stocks == cash["holdings"], "Different individual-stock holdings across groups")
        groups[group] = dict(nav=money(book.nav()), drawdown=abs(result["max_drawdown"]),
                             fees=result["fees"], slippage=result["slippage"],
                             fills=result["fills"], pending=len(book.pending), misses=int(hit))
    for group, book in books.items():
        pnl = sum(leg["net"] for leg in annual.etf_pnl(book).values())
        require(pnl == groups[group]["nav"] - groups["stocks_cash"]["nav"], "ETF P&L mismatch")
    ranks(groups)
    return {**asdict(case), "missed": missed, "groups": groups}


def equal_book(case, sessions, actions, targets):
    """Split only the ETF sleeve once, leaving rounding residuals in cash."""
    first = min(sessions)
    require(set(targets) == {first} and len(annual.FUND) == 4, "Expected one annual basket and four ETFs")
    weights = {c: D(w) * D(".5") for c, w in targets[first].items()}
    weights.update({c: D(".5") / len(annual.FUND) for c in sorted(annual.FUND)})
    book = ScenarioLedger(D(annual.CAPITAL), fee_overrides={c: annual.ETF_FEES for c in annual.FUND}, case=case)
    for day, bars in sorted(sessions.items()):
        book.start_session(day, bars, actions)
        book.execute_open(day, bars)
        book.mark_close(day, bars)
        if day == first:
            book.plan_close(day, bars, weights)
    return book


def allocation(books):
    book = books["equal"]
    trades = [f for f in book.fills if f["code"] in annual.FUND]
    return dict(shares={c: sum(f["shares"] for f in trades if f["code"] == c) for c in sorted(annual.FUND)},
                notional=money(sum((D(f["notional"]) for f in trades), D(0))),
                dividends=money(sum(leg["dividends"] for leg in annual.etf_pnl(book).values())),
                weights={k: annual.summarize(books[k])["mean_etf_weight"] for k in ("equal", "mixed", "dynamic")})


def experiment(*, equal=False):
    baseline, receipt = reference()
    if not (ROOT / "data/research/annual/calendar.json").is_file():
        raise ValueError("缺少年度原始数据，请先按 docs/evidence-archive.md 恢复")
    sys.path.insert(0, str(ROOT / "eval"))
    from annual_selection import select

    require(select(ROOT) == read(ROOT / "hybrid_quant/annual_selection.json"), "Changed selection")
    sources = ROOT, ROOT / "data/research/annual", ROOT / "data/etf_2024/cfe09f08c82e"
    staging = (ROOT / ".test-tmp").resolve()
    require(staging.is_relative_to(ROOT), "Invalid temporary directory")
    staging.mkdir(exist_ok=True)
    years, prepared = {}, {}
    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        run = annual.run(*sources, Path(tmp))
        check_run(run, baseline, receipt)
        for year, *data in annual.inputs(*sources):
            books, risk = scenario_books(COSTS[0], *data[:4])
            baseline_check(run, year, data, books, risk)
            prepared[year] = data, books

    require(set(prepared) == set(annual.WINDOWS), "Incomplete annual baseline")
    print(f"Verified {len(baseline['outputs'])} frozen outputs and all baseline journals", flush=True)
    for year, (data, original) in prepared.items():
        years[str(year)] = []
        if equal:
            original["equal"] = equal_book(COSTS[0], *data[:3])
        hits = shocks(original)
        require(sum(map(len, hits.values())) == sum(len(b.fills) for b in original.values()),
                "Incomplete fill coverage")
        cases = [*COSTS, *(Scenario("_".join(k), "错过一次开盘", missed=k) for k in sorted(hits))]
        for case in cases:
            books = original
            if case is not COSTS[0]:
                books, _ = scenario_books(case, *data[:4])
                if equal:
                    books["equal"] = equal_book(case, *data[:3])
            result = evaluate(case, books, data, original, hits.get(case.missed, set()))
            if equal:
                result["allocation"] = allocation(books)
            years[str(year)].append(result)
        print(year, len(COSTS), "cost settings including baseline,", len(hits), "missed opens", flush=True)
    return safe(dict(schema="stock.equal.v1" if equal else "stock.sensitivity.v1", backtest_ready=False, years=years,
                     initial_cash=annual.CAPITAL, frozen_outputs=len(baseline["outputs"]),
                     account_days=sum(annual.COUNTS[y] * (len(annual.GROUPS) + int(equal)) * len(years[str(y)]) for y in prepared)))


def render(result):
    web = ROOT / "hybrid_quant/web"
    template = (web / "sensitivity.html").read_text(encoding="utf-8")
    script = (web / "sensitivity.js").read_text(encoding="utf-8")
    template = template.replace('<script src="/sensitivity.js">', "<script>\n" + script)
    require(template.count("__REPORT_JSON__") == 1, "Missing report slot")
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    expected = EQUAL_SHA if result["schema"] == "stock.equal.v1" else SENSITIVITY_SHA
    require(sha256(payload.encode()).hexdigest() == expected, "Replayed scenarios differ from reviewed results")
    return template.replace("__REPORT_JSON__", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the published HTML without replacing it")
    parser.add_argument("--equal-weight", action="store_true", help="Include a buy-and-hold ETF basket")
    args = parser.parse_args()
    output = EQUAL_REPORT if args.equal_weight else REPORT
    try:
        report = render(experiment(equal=args.equal_weight))
        if args.check:
            require(output.read_text(encoding="utf-8") == report, "Published sensitivity report differs")
        else:
            require(output.resolve().is_relative_to(ROOT), "Output must remain inside Stock")
            output.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=output.parent) as temp:
                path = Path(temp) / output.name
                path.write_text(report, encoding="utf-8", newline="\n")
                path.replace(output)
        print(output)
    except (ValueError, OSError, ImportError, KeyError, ArithmeticError, subprocess.CalledProcessError) as exc:
        sys.exit(f"敏感性核验未通过，未发布结果。{exc}")


if __name__ == "__main__":
    main()
