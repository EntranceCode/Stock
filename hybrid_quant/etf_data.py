"""Small fixed Shanghai equity ETF panel for the 2024 pilot."""
from datetime import date, timedelta, datetime, timezone
from decimal import ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from .replay import Action, D

CODES = ("510050", "510300", "510500", "512100")
START, END = "2023-09-01", "2024-12-31"
TICK = D(".001")
# SSE implementation notices, gross CNY per unit. Includes the signal warm-up.
TERMS = (
    ("510050_20231120_P91K", "2023-11-24", "2023-11-27", "2023-11-30", ".039",
     "5ef40140eea8a962f2b0cae163f8662686a4efe33c2a10e2a4d103eb3106eb7b"),
    ("510300_20240111_QQFV", "2024-01-17", "2024-01-18", "2024-01-23", ".069",
     "165ddaec9b36480ff4cbc738227043db7b7acc4f80ac31bedaa0e4f5c4001f4b"),
    ("510500_20240510_LM77", "2024-05-16", "2024-05-17", "2024-05-22", ".087",
     "fd5097c1f298d22c5605a4116f57ff8d747392d51c6e0ff85da36102eeb67e45"),
    ("510050_20241125_J74G", "2024-11-29", "2024-12-02", "2024-12-05", ".055",
     "f25798dfe763fb53821983b5e31f7152271949cbaa85d5d793f956bf6ef7e528"),
)


def sources():
    for code in CODES:
        yield code + ".qq", ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                             f"?param=sh{code},day,{START},{END},500,")
        yield code + ".sina", ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                               f"CN_MarketData.getKLineData?symbol=sh{code}&scale=240&ma=no&datalen=1023")
    for name, *_ in TERMS:
        day = date.fromisoformat(name.split("_")[1])
        yield name + ".pdf", f"https://www.sse.com.cn/disclosure/fund/announcement/c/new/{day}/{name}.pdf"


def fetch(root):
    import requests
    folder = root / "data/etf_2024" / uuid4().hex[:12]
    folder.mkdir(parents=True)
    files = {}
    for name, url in sources():
        response = requests.get(url, timeout=(8, 25), allow_redirects=False)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code} fetching {name}")
        body = response.content
        (folder / name).write_bytes(body)
        files[name] = dict(url=url, sha256=hashlib.sha256(body).hexdigest(),
                           retrieved=datetime.now(timezone.utc).isoformat())
    (folder / "sources.json").write_text(json.dumps(files, indent=2), encoding="utf-8")
    print(folder)
    return folder


def checked_rows(qq, sina, days, *, start=START, end=END):
    a = [(r[0], *r[1:6]) for r in qq]
    b = [(r["day"], r["open"], r["close"], r["high"], r["low"], r["volume"])
         for r in sina if start <= r["day"] <= end]
    if not days or [x[0] for x in a] != days or [x[0] for x in b] != days:
        raise ValueError("ETF history has missing, duplicate or unexpected sessions")
    for first, second in zip(a, b, strict=True):
        prices = [D(x) for x in first[1:5]]
        if (prices != [D(x) for x in second[1:5]]
                or any(not x.is_finite() or x <= 0 or x % TICK for x in prices)
                or min(prices) != prices[3] or max(prices) != prices[2]
                or any(not D(x[-1]).is_finite() or D(x[-1]) <= 0 for x in (first, second))):
            raise ValueError("Disputed or invalid ETF bar on " + first[0])
        yield first[0], prices


def load_panel(folder, days):
    files = json.loads((folder / "sources.json").read_bytes())
    bodies = {}
    for name, url in sources():
        data = (folder / name).read_bytes()
        if files[name]["url"] != url or hashlib.sha256(data).hexdigest() != files[name]["sha256"]:
            raise ValueError("Source evidence changed: " + name)
        bodies[name] = data
    previous = dict(zip(days[1:], days))
    distributions, actions = {}, []
    for name, record, ex, pay, amount, digest in TERMS:
        if files[name + ".pdf"]["sha256"] != digest or previous.get(ex) != record or pay not in days:
            raise ValueError("Disputed ETF notice or inconsistent calendar: " + name)
        code = "sh." + name[:6]
        available = date.fromisoformat(name.split("_")[1]) + timedelta(days=1)
        distributions[code, ex] = D(amount)
        actions.append(Action(code, ex, str(available), D(amount), pay_date=pay))
    return price_panel(bodies, days, distributions), actions, files


def price_panel(bodies, days, distributions, *, start=START, end=END):
    """Reconcile independent raw closes before deriving total returns and price bands."""
    panel = {day: {} for day in days}
    for digits in CODES:
        qq = json.loads(bodies[digits + ".qq"])["data"]["sh" + digits]["day"]
        sina = json.loads(bodies[digits + ".sina"])
        last, level = None, D(1)
        code = "sh." + digits
        for day, (opening, close, high, low) in checked_rows(qq, sina, days, start=start, end=end):
            dividend = distributions.get((code, day), D(0))
            up = down = None
            if last is not None:
                level *= (close + dividend) / last
                up, down = [((last - dividend) * rate).quantize(TICK, rounding=ROUND_HALF_UP)
                            for rate in (D("1.10"), D(".90"))]
                if high > up or low < down:
                    raise ValueError(f"ETF outside assumed band: {code} {day}")
            panel[day][code] = dict(open=opening, close=close, limit_up=up, limit_down=down,
                                    adj_ratio=1., tradestatus=1, is_st=0, total_return=level)
            last = close
    return panel
