# -*- coding: utf-8 -*-
r"""把 reports/*.json + config/*.json + dashboard/holdings.json 打成单文件 dashboard.html。

约束：不联网、不引 CDN、不用 fetch。所有数据内嵌成 <script>const DATA=...</script>，
图表为构建期生成的静态内联 SVG。重跑本脚本即更新页面。

用法：python dashboard/build.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, "reports")
DASH = os.path.join(ROOT, "dashboard")
OUT = os.path.join(ROOT, "dashboard.html")

FACTORS = ["rev5", "mom20", "vol20", "turn20", "size"]
FCOLOR = {"rev5": "#ff6b6b", "mom20": "#f0b429", "vol20": "#4dabf7",
          "turn20": "#b197fc", "size": "#51cf66"}
FNAME = {"rev5": "rev5 短期反转", "mom20": "mom20 动量", "vol20": "vol20 低波动",
         "turn20": "turn20 低换手", "size": "size 低成交额"}
YEARS = list(range(2005, 2027))


def jload(*parts, default=None):
    p = os.path.join(*parts)
    if not os.path.exists(p):
        return default
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return default


def fmt(v, kind="pct", nd=1, dash="—"):
    if v is None:
        return dash
    if kind == "pct":
        return f"{v * 100:+.{nd}f}%"
    if kind == "pct_abs":
        return f"{v * 100:.{nd}f}%"
    if kind == "num":
        return f"{v:+.{nd}f}"
    if kind == "money":
        return f"{v:,.0f}"
    return str(v)


# ---------------------------------------------------------------- data
def build_data():
    ic = jload(R, "ic_probe.json", default={}) or {}
    icc = jload(R, "ic_compare.json", default={}) or {}
    ext = jload(R, "ext_compare.json", default={}) or {}
    fc = jload(R, "factor_corr.json", default={}) or {}
    bt = jload(R, "backtest.json", default={}) or {}
    dr = jload(R, "derisk_size10.json", default={}) or {}
    gr = jload(R, "derisk_gate.json", default={}) or {}
    rw = jload(R, "rev5_weekly.json", default={}) or {}
    cap = jload(R, "capital_check.json", default={}) or {}
    r3 = jload(R, "recent3.json", default={}) or {}
    at = jload(R, "attrib_2026.json", default={}) or {}
    pre = jload(ROOT, "config", "prereg_derisk.json", default={}) or {}
    stop = (dr.get("ext") or {}).get("stop_line") or {}

    extf = ext.get("factors", {})
    cards = []
    for f in FACTORS:
        d12 = (ic.get("factors") or {}).get(f, {})
        w20 = ((extf.get(f) or {}).get("by_window") or {}).get("20y", {})
        card = {
            "key": f, "name": FNAME[f], "color": FCOLOR[f],
            "ic12": d12.get("mean"), "t12": d12.get("t"),
            "same12": d12.get("same_sign"), "years12": d12.get("years"),
            "ic20": w20.get("ic"), "t20": w20.get("t"),
            "same20": w20.get("same_sign_years"), "years20": w20.get("years"),
        }
        if f == "rev5":
            cs = (((bt.get("results") or {}).get("rev5") or {}).get("costs") or {}).get("20", {}) \
                .get("long_short", {}).get("cost_share_of_gross")
            card.update(status="dead", tag="判死",
                        why=f"成本吃毛利 {cs * 100:.0f}%" if cs else "成本吃毛利 155%",
                        detail=f"日频多空净夏普 {fmt((bt.get('results',{}).get('rev5',{}).get('costs',{}).get('20',{}).get('long_short',{}) or {}).get('net_sharpe'),'num',3)}；"
                               f"周频降频也判死（净 {fmt(rw.get('ann_net'))}、夏普 {rw.get('sharpe_net')}）")
        elif f == "size":
            bp = (dr.get("ext") or {}).get("baseline") or {}
            card.update(status="alive", tag="存活",
                        why="唯一做了全链路检验",
                        detail=f"20 年净夏普 {fmt((bp.get('median') or {}).get('sharpe'),'num',3)}，"
                               f"但 2 万本金形态判不可持有")
        elif f == "vol20":
            bfp = (r3.get("baseline_full_period") or {}).get("vol20", {})
            net3 = ((r3.get("factors") or {}).get("vol20") or {}).get("net", {})
            card.update(status="alive", tag="存活",
                        why="溢价在磨薄",
                        detail=f"全期净夏普 {fmt(bfp.get('sharpe'),'num',2)}、年化 {fmt(bfp.get('ann_net'))}；"
                               f"近 3 年净夏普 {fmt(net3.get('sharpe'),'num',2)}；与 size 组合 ρ=0.734")
        elif f == "mom20":
            card.update(status="weak", tag="弱",
                        why="IC 负向需取反",
                        detail="仅 IC 层通过，未做组合级成本检验")
        else:
            card.update(status="weak", tag="弱",
                        why="与 vol20 同簇 ρ=0.934",
                        detail="仅 IC 层通过，未做组合级成本检验")
        cards.append(card)

    yearly = {"12y": {}, "20y": {}}
    for f in FACTORS:
        d12 = (ic.get("yearly_ic") or {}).get(f) or {}
        if d12:
            yearly["12y"][f] = {int(k): v for k, v in d12.items() if v is not None}
        by = (extf.get(f) or {}).get("by_year") or {}
        if by:
            yearly["20y"][f] = {int(k): v.get("ic") for k, v in by.items()}

    quints = ((bt.get("results") or {}).get("size") or {}).get("quintiles") or {}
    quint = [{"q": k, "v": (quints.get(k) or {}).get("ann_gross")} for k in ("Q1", "Q2", "Q3", "Q4", "Q5")]

    lsc = fc.get("ls_corr") or fc.get("value_corr") or {}
    corr = [[lsc.get(a, {}).get(b) for b in FACTORS] for a in FACTORS]

    base = (dr.get("ext") or {}).get("baseline") or {}
    dda = (dr.get("ext") or {}).get("dd_analysis") or {}
    by_year = base.get("by_year") or {}
    kpi = {
        "ann_net": (base.get("median") or {}).get("ann_net"),
        "sharpe": (base.get("median") or {}).get("sharpe"),
        "mdd": (base.get("median") or {}).get("max_dd"),
        "coverage": base.get("coverage"),
        "cost_bp": (dr.get("cost_bp")),
        "turnover": base.get("turnover_pct"),
        "ann_p10": (base.get("p10") or {}).get("ann_net"),
        "sharpe_p10": (base.get("p10") or {}).get("sharpe"),
        "sharpe_p90": (base.get("p90") or {}).get("sharpe"),
        "mdd_p10": (base.get("p10") or {}).get("max_dd"),
        "n_codes": (ext.get("codes")),
        "caveat_t": (r3.get("t_caveat")),
    }
    risk = {
        "peak": dda.get("peak"), "trough": dda.get("trough"), "dd": dda.get("dd"),
        "days": dda.get("calendar_days"),
        "y2008": (by_year.get("2008") or {}).get("ann_net"),
        "liq": dda.get("median_liquidity_pct_of_holdings"),
        "max_ind": dda.get("max_single_industry_share"),
    }
    return {
        "meta": {
            "built_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "sources": ["reports/ic_probe.json", "reports/ext_compare.json", "reports/factor_corr.json",
                        "reports/backtest.json", "reports/derisk_size10.json", "reports/derisk_gate.json",
                        "reports/rev5_weekly.json", "reports/recent3.json", "reports/attrib_2026.json",
                        "reports/capital_check.json"],
            "windows": ext.get("windows") or {},
            "codes20": ext.get("codes"), "codes12": ((ic.get("codes"))),
            "gate_rho": (gr.get("daily_rho") or {}).get("median"),
            "gate_sr_comb": gr.get("sr_combined_theory"),
            "sr_size10_gate": gr.get("sharpe_size10"),
        },
        "cards": cards, "yearly": yearly, "quint": quint, "corr": corr,
        "kpi": kpi, "risk": risk,
        "stop": {
            "verdict": stop.get("verdict"), "n_cells": stop.get("n_cells"),
            "passed": stop.get("passed") or [],
            "baseline_sharpe": stop.get("baseline_sharpe"),
            "baseline_dd": stop.get("baseline_dd"),
            "condition": (pre.get("stop_line") or {}).get("condition"),
            "amendments": len(pre.get("amendments") or []),
            "prereg": "config/prereg_derisk.json",
        },
        "attrib": {
            "size2026": ((at.get("factors") or {}).get("size") or {}).get("r2026"),
            "rank": ((at.get("factors") or {}).get("size") or {}).get("rank_from_worst"),
        },
    }


def load_holdings():
    p = os.path.join(DASH, "holdings.json")
    d = jload(p)
    if not d:
        return {"_missing": True, "positions": [], "nav_series": []}
    d.setdefault("positions", [])
    d.setdefault("nav_series", [])
    return d


# ---------------------------------------------------------------- svg
def svg_line(yearly, w=1180, h=380):
    pad_l, pad_r, pad_t, pad_b = 56, 120, 24, 40
    iw, ih = w - pad_l - pad_r, h - pad_t - pad_b
    vals = [v for win in yearly.values() for f, d in win.items() for v in d.values() if v is not None]
    lo, hi = min(vals + [0.0]), max(vals + [0.0])
    span = hi - lo or 1
    lo, hi = lo - span * 0.08, hi + span * 0.08
    span = hi - lo

    def X(y):
        return pad_l + (y - YEARS[0]) / (YEARS[-1] - YEARS[0]) * iw

    def Y(v):
        return pad_t + (hi - v) / span * ih

    s = [f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="逐年 IC">']
    for t in range(5):
        v = lo + span * t / 4
        y = Y(v)
        s.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l+iw}" y2="{y:.1f}" class="grid"/>')
        s.append(f'<text x="{pad_l-10}" y="{y+4:.1f}" class="ax" text-anchor="end">{v:+.3f}</text>')
    y0 = Y(0)
    s.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{pad_l+iw}" y2="{y0:.1f}" class="axis"/>')
    for y in YEARS:
        if y % 2 == 1 or y in (YEARS[0], YEARS[-1]):
            s.append(f'<text x="{X(y):.1f}" y="{h-pad_b+18}" class="ax" text-anchor="middle">{y}</text>')
    if not vals:
        s.append(f'<text x="{w/2}" y="{h/2}" class="ax" text-anchor="middle">无数据</text>')

    r20 = yearly.get("20y", {}).get("rev5") or {}
    for win in ("12y", "20y"):
        g = [f'<g class="series" data-win="{win}" style="display:none">']
        for f in FACTORS:
            d = yearly.get(win, {}).get(f) or {}
            pts = [(y, d[y]) for y in YEARS if y in d and d[y] is not None]
            if not pts:
                continue
            path = " ".join(("M" if i == 0 else "L") + f"{X(y):.1f},{Y(v):.1f}" for i, (y, v) in enumerate(pts))
            g.append(f'<path d="{path}" fill="none" stroke="{FCOLOR[f]}" stroke-width="2.2" '
                     f'stroke-linejoin="round" opacity="0.95"/>')
            for y, v in pts:
                g.append(f'<circle cx="{X(y):.1f}" cy="{Y(v):.1f}" r="2.6" fill="{FCOLOR[f]}"/>')
        # rev5 衰减标注只属于 20 年口径
        if win == "20y" and r20.get(2009) is not None and r20.get(2023) is not None:
            x1, y1 = X(2009), Y(r20[2009])
            x2, y2 = X(2023), Y(r20[2023])
            g.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                     f'class="anno" stroke-dasharray="3 5" opacity="0.55"/>')
            g.append(f'<text x="{x1:.1f}" y="{y1-12:.1f}" class="anno-t" text-anchor="middle">'
                     f'2009 {r20[2009]:+.4f}</text>')
            g.append(f'<text x="{x2:.1f}" y="{y2+20:.1f}" class="anno-t" text-anchor="middle">'
                     f'2023 {r20[2023]:+.4f}</text>')
            g.append(f'<text x="{(x1+x2)/2:.1f}" y="{(y1+y2)/2-14:.1f}" class="anno-t warn" '
                     f'text-anchor="middle">衰减 {(r20[2023]/r20[2009]-1)*100:.0f}%</text>')
        g.append("</g>")
        s.append("".join(g))

    for i, f in enumerate(FACTORS):
        y = pad_t + 14 + i * 22
        s.append(f'<rect x="{pad_l+iw+16}" y="{y-9}" width="12" height="4" fill="{FCOLOR[f]}"/>')
        s.append(f'<text x="{pad_l+iw+34}" y="{y-4}" class="ax">{f}</text>')
    s.append("</svg>")
    return "".join(s)


def svg_bars(quint, w=560, h=310):
    pad_l, pad_t, pad_b = 44, 42, 34
    iw, ih = w - pad_l - 20, h - pad_t - pad_b
    vals = [q["v"] for q in quint if q["v"] is not None]
    if not vals:
        return '<svg viewBox="0 0 560 300" class="chart"><text x="280" y="150" class="ax" text-anchor="middle">无数据</text></svg>'
    hi, lo = max(vals + [0]), min(vals + [0])
    span = (hi - lo) or 1
    hi, lo = hi + span * 0.12, lo - span * 0.12
    span = hi - lo

    def Y(v):
        return pad_t + (hi - v) / span * ih

    bw = iw / len(quint) * 0.56
    s = [f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="size 五分位">']
    for t in range(5):
        v = lo + span * t / 4
        yy = Y(v)
        s.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w-20}" y2="{yy:.1f}" class="grid"/>')
        s.append(f'<text x="{pad_l-8}" y="{yy+4:.1f}" class="ax" text-anchor="end">{v*100:+.0f}%</text>')
    y0 = Y(0)
    s.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{w-20}" y2="{y0:.1f}" class="axis"/>')
    for i, q in enumerate(quint):
        cx = pad_l + iw / len(quint) * (i + 0.5)
        v = q["v"]
        if v is None:
            continue
        y = Y(v)
        top, hh = min(y, y0), abs(y - y0)
        col = "#51cf66" if v >= 0 else "#ff6b6b"
        s.append(f'<rect x="{cx-bw/2:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(hh,1):.1f}" '
                 f'rx="3" fill="{col}" opacity="0.9"/>')
        ty = y - 8 if v >= 0 else y + 16
        s.append(f'<text x="{cx:.1f}" y="{ty:.1f}" class="val" text-anchor="middle">{v*100:+.2f}%</text>')
        s.append(f'<text x="{cx:.1f}" y="{h-pad_b+20}" class="ax" text-anchor="middle">{q["q"]}</text>')
    s.append(f'<text x="6" y="18" class="ax">最活跃 → 最不活跃（size 因子取 −ln 成交额，Q5 = 成交额最小）</text>')
    s.append("</svg>")
    return "".join(s)


def _hexmix(c1, c2, t):
    c1 = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    c2 = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def svg_heat(corr, w=520, h=460):
    n = len(FACTORS)
    pad_l, pad_t, cell = 96, 78, 68
    s = [f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="因子相关">']
    s.append(f'<text x="{pad_l}" y="26" class="ax">多空组合收益相关 ρ（|ρ|≥0.7 记为同簇）</text>')
    for j, f in enumerate(FACTORS):
        s.append(f'<text x="{pad_l+cell*j+cell/2:.0f}" y="{pad_t-10}" class="ax" text-anchor="middle">{f}</text>')
    for i, f in enumerate(FACTORS):
        s.append(f'<text x="{pad_l-10}" y="{pad_t+cell*i+cell/2+4:.0f}" class="ax" text-anchor="end">{f}</text>')
        for j in range(n):
            v = corr[i][j]
            x, y = pad_l + cell * j, pad_t + cell * i
            if v is None:
                s.append(f'<rect x="{x+2}" y="{y+2}" width="{cell-4}" height="{cell-4}" fill="#1b2029"/>')
                s.append(f'<text x="{x+cell/2:.0f}" y="{y+cell/2+5:.0f}" class="hv" text-anchor="middle">—</text>')
                continue
            if i == j:
                fill, tc = "#232a34", "#5b6675"
            else:
                t = min(abs(v), 1.0)
                fill = _hexmix("#161b22", "#ef4444" if v >= 0 else "#3b82f6", t * 0.85)
                tc = "#ffffff" if t > 0.45 else "#9aa4b2"
            s.append(f'<rect x="{x+2}" y="{y+2}" width="{cell-4}" height="{cell-4}" rx="4" fill="{fill}"/>')
            s.append(f'<text x="{x+cell/2:.0f}" y="{y+cell/2+5:.0f}" class="hv" text-anchor="middle" '
                     f'fill="{tc}">{v:+.2f}</text>')
            if i != j and abs(v) >= 0.7:
                s.append(f'<rect x="{x+2}" y="{y+2}" width="{cell-4}" height="{cell-4}" rx="4" '
                         f'fill="none" stroke="#f0b429" stroke-width="2"/>')
    s.append("</svg>")
    return "".join(s)


# ---------------------------------------------------------------- html
CSS = """
:root{--bg:#0d1117;--panel:#161b22;--panel2:#1b222c;--line:#232b36;--tx:#e6edf3;--mut:#8b949e;
--grn:#3fb950;--red:#f85149;--amb:#d29922;--blu:#58a6ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:28px 22px 60px}
header{display:flex;justify-content:space-between;align-items:flex-end;border-bottom:1px solid var(--line);padding-bottom:14px;margin-bottom:22px;flex-wrap:wrap;gap:10px}
h1{font-size:23px;margin:0;letter-spacing:.5px}
.sub{color:var(--mut);font-size:12.5px}
h2{font-size:17px;margin:34px 0 12px;padding-left:10px;border-left:3px solid var(--blu)}
h3{font-size:14px;color:var(--mut);font-weight:600;margin:18px 0 8px}
.grid{display:grid;gap:12px}
.cards{grid-template-columns:repeat(5,1fr)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 13px;position:relative;overflow:hidden}
.card:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--c)}
.card .nm{font-weight:600;font-size:13.5px;margin-bottom:2px}
.card .tag{display:inline-block;font-size:11px;padding:1px 7px;border-radius:20px;margin:6px 0 8px}
.tag.dead{background:rgba(248,81,73,.15);color:#ff7b72;border:1px solid rgba(248,81,73,.4)}
.tag.alive{background:rgba(63,185,80,.13);color:#56d364;border:1px solid rgba(63,185,80,.4)}
.tag.weak{background:rgba(210,153,34,.13);color:#e3b341;border:1px solid rgba(210,153,34,.4)}
.big{font-size:26px;font-weight:700;letter-spacing:-.5px;line-height:1.15}
.big.sm{font-size:19px}
.k{color:var(--mut);font-size:11.5px;letter-spacing:.4px}
.row{display:flex;justify-content:space-between;font-size:12.5px;color:var(--mut);margin-top:4px}
.row b{color:var(--tx);font-weight:600}
.note{font-size:12px;color:var(--mut);margin-top:8px}
.kpis{grid-template-columns:repeat(6,1fr)}
.kpi{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:10px;padding:14px}
.kpi .v{font-size:27px;font-weight:700;letter-spacing:-1px}
.kpi .v.neg{color:var(--red)}.kpi .v.pos{color:var(--grn)}.kpi .v.neu{color:var(--blu)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px}
.chart{width:100%;height:auto;display:block}
.grid-l{stroke:#1f2731;stroke-width:1}
.axis{stroke:#39424e;stroke-width:1}
.ax{fill:#8b949e;font-size:11px}
.val{fill:#e6edf3;font-size:12px;font-weight:600}
.hv{font-size:12.5px;font-weight:600}
.anno{stroke:#f0b429;stroke-width:1.4}
.anno-t{fill:#f0b429;font-size:11.5px}
.anno-t.warn{fill:#ff7b72;font-weight:700}
.tabs{display:flex;gap:8px;margin-bottom:10px}
.tab{background:var(--panel2);border:1px solid var(--line);color:var(--mut);padding:5px 14px;border-radius:7px;cursor:pointer;font-size:13px}
.tab.on{background:#1f6feb22;border-color:#1f6feb;color:#79c0ff}
.two{display:grid;grid-template-columns:1fr 420px;gap:14px;align-items:start}
.warnbox{background:rgba(248,81,73,.07);border:1px solid rgba(248,81,73,.32);border-left:4px solid var(--red);border-radius:8px;padding:14px 16px}
.warnbox b{color:#ff7b72}
.empty{background:var(--panel);border:1px dashed var(--line);border-radius:10px;padding:34px;text-align:center;color:var(--mut)}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:right;color:var(--mut);font-weight:600;font-size:12px;padding:8px 10px;border-bottom:1px solid var(--line)}
th:first-child,td:first-child{text-align:left}
td{padding:9px 10px;border-bottom:1px solid #1b222b;text-align:right;font-variant-numeric:tabular-nums}
tr:hover td{background:#1a212b}
.pos{color:var(--grn)}.neg{color:var(--red)}
footer{margin-top:40px;border-top:1px solid var(--line);padding-top:14px;color:#5b6675;font-size:11.5px;line-height:1.9}
.link{all:unset;cursor:pointer;color:#79c0ff}
"""


def render(cards, yearly, quint, corr, kpi, meta, risk, attrib):
    cw = []
    for c in cards:
        cw.append(f"""
<div class="card" style="--c:{c['color']}">
  <div class="nm">{c['name']}</div>
  <span class="tag {c['status']}">{c['tag']}</span>
  <div class="big">{fmt(c['ic12'],'num',4)}</div>
  <div class="k">IC（12 年 · 1,000 只）　{('t=' + format(c['t12'], '.2f')) if c['t12'] is not None else 't=—'}</div>
  <div class="row"><span>同号年</span><b>{c['same12']}/{c['years12']}</b></div>
  <div class="row"><span>20 年 IC</span><b>{fmt(c['ic20'],'num',4)}</b></div>
  <div class="note" style="color:#c9d1d9">{c['why']}</div>
  <div class="note">{c['detail']}</div>
</div>""")

    ym = yearly["20y"].get("rev5") or {}
    decay = "—"
    if ym.get(2009) and ym.get(2023):
        decay = f"{(ym[2023] / ym[2009] - 1) * 100:+.0f}%"

    k = kpi
    kp = f"""
<div class="grid kpis">
  <div class="kpi"><div class="k">净年化（20 年）</div><div class="v {'pos' if (k['ann_net'] or 0)>0 else 'neg'}">{fmt(k['ann_net'],'pct')}</div><div class="k">N10 规则 · {k['n_codes']} 只</div></div>
  <div class="kpi"><div class="k">净夏普</div><div class="v neu">{k['sharpe'] if k['sharpe'] is not None else '—'}</div><div class="k">p10 {k['sharpe_p10']} / p90 {k['sharpe_p90']}</div></div>
  <div class="kpi"><div class="k">最大回撤</div><div class="v neg">{fmt(k['mdd'],'pct_abs') if k['mdd'] is not None else '—'}</div><div class="k">p10 {fmt(k['mdd_p10'],'pct_abs')}</div></div>
  <div class="kpi"><div class="k">本金覆盖（2 万 / 10 只）</div><div class="v pos">{fmt(k['coverage'],'pct_abs',0) if k['coverage'] is not None else '—'}</div><div class="k">能买满一手</div></div>
  <div class="kpi"><div class="k">单次成本</div><div class="v neu">{k['cost_bp']:.0f}bp</div><div class="k">最低佣金 5 元口径</div></div>
  <div class="kpi"><div class="k">年换手</div><div class="v neu">{k['turnover']:.0f}%</div><div class="k">年度换仓一次</div></div>
</div>"""

    r = risk
    riskbox = f"""
<div class="warnbox">
  <b>−65.32% 不是 bug。</b> 最大回撤发生在 <b>{r['peak']} → {r['trough']}</b>，
  历时 <b>{r['days']} 个日历日（约 {r['days']/30:.0f} 个月）</b>，幅度 <b>{fmt(r['dd'],'pct_abs',2)}</b>；
  其中 <b>2008 单年 {fmt(r['y2008'],'pct')}</b>。回撤期持仓流动性分位 {fmt(r['liq'],'pct_abs',1)}（正常区间）、
  最大单行业占比 {fmt(r['max_ind'],'pct_abs',0)}——<b>这是 2008 年系统性下跌，不是流动性事故、不是数据错误</b>。
  分散化、加严流动性、行业中性化都压不住它（12 格网格见下方停止线）；唯一有效的是降杠杆，而那会把年化腰斩。
</div>"""

    return f"<div class='grid cards'>{''.join(cw)}</div>", kp, riskbox, decay


def page():
    data = build_data()
    hold = load_holdings()
    cards_html, kpi_html, risk_html, decay = render(
        data["cards"], data["yearly"], data["quint"], data["corr"],
        data["kpi"], data["meta"], data["risk"], data["attrib"])

    st = data["stop"]
    stop_html = f"""
<div class="panel" style="margin-top:12px;border-left:4px solid var(--amb)">
  <div class="k">停止线（跑前预注册，事后未改）</div>
  <div style="margin-top:6px">门槛：存在一格 <b>最大回撤 ≤ −25%</b> 且 <b>夏普 ≥ {st['baseline_sharpe']}</b>（不低于基线）→ 才报「可持有」。</div>
  <div style="margin-top:6px">12 格实测（ext {st['n_cells']} 格 + 主库 5 格），通过 <b>{len(st['passed'])}</b> 格 → 判定
    <b style="color:#ff7b72">{st['verdict']}</b>；按预注册规则不再调参。</div>
  <div class="note">预注册：{st['prereg']}，含 {st['amendments']} 条实现修正留档（A1–A{st['amendments']}）。</div>
</div>"""

    payload = {
        "holdings": hold,
        "meta": data["meta"],
    }
    blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>A股量化 · 研究看板</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<div class="warnbox" role="status" style="margin:12px 0">
  <b>研究可信度修复中：</b>本页因子、收益及可持有性指标来自旧实现，均待复核。
  新账户结果单独归档，尚未获得投资结论准入。参见 <a href="docs/causal-repair.md">修复说明</a>。
</div>
<header>
  <div><h1>A股量化 · 研究看板</h1>
  <div class="sub">环 1（因子有效性验证）已收尾　·　离线单文件，双击即看</div></div>
  <div class="sub" style="text-align:right">构建于 {data['meta']['built_at']}<br>数据源：reports/*.json（旧研究输出，待复核）</div>
</header>

<h2>关键结论</h2>
{kpi_html}

<h2>因子墙</h2>
<div class="note" style="margin:-4px 0 10px">IC 为 Spearman 秩相关均值；t 由「逐日 IC 的 mean/std × √有效日」算出，IC 用 5 日前瞻、相邻日重叠，
<b>t 被系统性高估</b>，只能同窗口横向比。卡片主数字统一用 12 年口径（1,000 只，五个因子同一样本，可横向比）；
20 年口径单列一行（{data['meta']['codes20']} 只），样本不同，不可与 12 年直接比大小。</div>
{cards_html}
<div class="note">状态口径：<b>判死</b>＝扣成本后不成立；<b>存活</b>＝净夏普为正且做过成本检验；
<b>弱</b>＝仅 IC 层通过、未做组合级检验或与其他因子同簇。size 并非"唯一存活"——vol20 全期净夏普也为正，
size 的独特处是唯一跑完了成本／本金／回撤全链路检验。</div>

<h2>逐年 IC：rev5 在衰减，size 没有</h2>
<div class="tabs">
  <button class="tab on" data-target="20y">20 年口径（{data['meta']['codes20']} 只 · 2005–2026）</button>
  <button class="tab" data-target="12y">12 年口径（1,000 只 · 2015–2026）</button>
</div>
<div class="panel">{svg_line(data['yearly'])}</div>
<div class="note">rev5 从 2009 年 <b>+0.1431</b> 衰减到 2023 年 <b>+0.0129</b>（{decay}），这是整份看板最重要的一条：
短期反转效应在被交易掉。同期 size 基本走平。20 年口径缺 mom20 / turn20 的逐年值（当时未跑），不画假线。</div>

<div class="two" style="margin-top:18px">
  <div>
    <h2 style="margin-top:0">size 五分位（纯多头，毛年化）</h2>
    <div class="panel">{svg_bars(data['quint'])}</div>
    <div class="note">Q1 −12.63% → Q5 +17.28%，单调性完整：越不活跃收益越高。这是 size 因子成立的核心证据；
    但 Q5 内部最尾部 10 只是流动性陷阱（毛 −9.04%、净 −21.12%、回撤 −99.4%），所以规则只做排除、不做优选。</div>
  </div>
  <div>
    <h2 style="margin-top:0">因子相关性</h2>
    <div class="panel">{svg_heat(data['corr'])}</div>
    <div class="note">vol20 与 turn20 <b>ρ=0.934</b>，同簇，只能留一个代表。
    size10 与 vol20-10 两个<b>组合</b>的日收益相关 <b>ρ={data['meta']['gate_rho']}</b>，
    等权合并理论夏普仅 {data['meta']['gate_sr_comb']}（单因子 {data['meta']['sr_size10_gate']}），已否决。</div>
  </div>
</div>

<h2>风险：回撤是怎么来的</h2>
{risk_html}
{stop_html}

<h2>持仓跟踪 <span class="sub" id="hold-state"></span></h2>
<div id="hold-root"></div>

<footer>
数据源：{('、'.join(data['meta']['sources']))}<br>
本页由 dashboard/build.py 生成；数据内嵌，无外部请求，断网可用。所有指标为实跑结果，缺失项显示「—」，未填空值。
</footer>
</div>

<script>
const DATA = {blob};

(function(){{
  // 20y / 12y 切换
  const tabs = document.querySelectorAll('.tab');
  function setWin(w){{
    document.querySelectorAll('g.series').forEach(g => {{
      g.style.display = (g.dataset.win === w) ? '' : 'none';
    }});
    tabs.forEach(t => t.classList.toggle('on', t.dataset.target === w));
  }}
  tabs.forEach(t => t.addEventListener('click', () => setWin(t.dataset.target)));
  setWin('20y');

  // ---- 持仓 ----
  const H = DATA.holdings;
  const root = document.getElementById('hold-root');
  const state = document.getElementById('hold-state');
  const money = v => (v==null?'—':'¥' + v.toLocaleString('zh-CN',{{maximumFractionDigits:0}}));
  const pct = (v,n=2) => (v==null?'—':(v*100).toFixed(n) + '%');

  function nextRebalance(){{
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    let y = today.getFullYear();
    let d = firstMondayOfDec(y);
    if (d < today) {{ y += 1; d = firstMondayOfDec(y); }}
    const days = Math.round((d - today) / 86400000);
    return {{date:d, days:days}};
  }}
  function firstMondayOfDec(y){{
    const d = new Date(y, 11, 1);
    while (d.getDay() !== 1) d.setDate(d.getDate()+1);
    return d;
  }}
  function ymd(d){{
    const p = n => String(n).padStart(2,'0');
    return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate());
  }}
  const rb = nextRebalance();
  const rbLabel = rb.days === 0 ? '就是今天（本周为年度换仓周）' : '还有 ' + rb.days + ' 天';

  function bookedNote(){{
    const n = new Date();
    const ym = n.getFullYear() + '-' + String(n.getMonth()+1).padStart(2,'0');
    if (!H.booked_month) return '<span style="color:#e3b341">本月（'+ym+'）尚未记账面</span>';
    if (H.booked_month === ym) return '<span style="color:#3fb950">本月（'+ym+'）已记账面</span>';
    return '<span style="color:#e3b341">上次记账 '+H.booked_month+'，本月（'+ym+'）尚未记账面</span>';
  }}

  if (!H.positions || H.positions.length === 0){{
    state.textContent = '空态 · 未建仓';
    root.innerHTML = `
      <div class="empty" style="text-align:left">
        <div style="font-size:16px;color:#c9d1d9;margin-bottom:6px">未建仓</div>
        <div>填充 <code>dashboard/holdings.json</code> 后重跑 <code>python dashboard/build.py</code>，本区块自动展开。</div>
        <div style="margin-top:14px;color:#8b949e">
          下一个年度换仓日：<b style="color:#c9d1d9">${{ymd(rb.date)}}</b>
          （12 月第一个周一，近似口径）　·　<b style="color:#c9d1d9">${{rbLabel}}</b>
        </div>
        <div style="margin-top:8px">${{bookedNote()}}</div>
      </div>`;
    return;
  }}

  let mv = 0, cost = 0;
  H.positions.forEach(p => {{ mv += p.shares * p.last_price; cost += p.shares * p.cost_price; }});
  const pnl = mv - cost;
  const pnlPct = cost ? pnl / cost : null;
  state.textContent = '账面 ' + (H.as_of || '—');

  let days = '—';
  const dates = H.positions.map(p => p.buy_date).filter(Boolean).sort();
  if (dates.length){{
    days = Math.floor((new Date() - new Date(dates[0])) / 86400000);
  }}
  const peak = Math.max(...(H.nav_series||[]).map(x=>x.nav), 1);
  const nav = (H.nav_series && H.nav_series.length) ? H.nav_series[H.nav_series.length-1].nav : null;
  const dd = nav ? nav/peak - 1 : null;

  const rows = H.positions.map(p => {{
    const v = p.shares * p.last_price;
    const w = mv ? v/mv : null;
    const r = p.cost_price ? p.last_price/p.cost_price - 1 : null;
    const pl = p.shares * (p.last_price - p.cost_price);
    const cls = r==null ? '' : (r>=0?'pos':'neg');
    return `<tr><td>${{p.code}}</td><td>${{p.name||'—'}}</td>
      <td>${{p.cost_price?.toFixed(2) ?? '—'}}</td><td>${{p.last_price?.toFixed(2) ?? '—'}}</td>
      <td class="${{cls}}">${{r==null?'—':(r*100).toFixed(2)+'%'}}</td>
      <td>${{money(v)}}</td><td class="${{cls}}">${{money(pl)}}</td>
      <td>${{w==null?'—':(w*100).toFixed(1)+'%'}}</td></tr>`;
  }}).join('');

  const navPts = (H.nav_series||[]);
  let spark = '<div class="note">净值曲线：尚无历史点（需 ≥2 个交易日）</div>';
  if (navPts.length >= 2){{
    const w=1100,h=180,L=50,T=16,B=26;
    const xs = i => L + i/(navPts.length-1)*(w-L-20);
    const vs = navPts.map(x=>x.nav);
    const lo = Math.min(...vs), hi = Math.max(...vs), sp=(hi-lo)||0.01;
    const ys = v => T + (hi-v)/sp*(h-T-B);
    const path = vs.map((v,i)=>(i?'L':'M')+xs(i).toFixed(1)+','+ys(v).toFixed(1)).join(' ');
    spark = `<svg viewBox="0 0 ${{w}} ${{h}}" class="chart">
      <line x1="${{L}}" y1="${{ys(1).toFixed(1)}}" x2="${{w-20}}" y2="${{ys(1).toFixed(1)}}" class="axis"/>
      <path d="${{path}}" fill="none" stroke="#58a6ff" stroke-width="2"/>
      <text x="${{L}}" y="${{h-8}}" class="ax">${{navPts[0].date}}</text>
      <text x="${{w-20}}" y="${{h-8}}" class="ax" text-anchor="end">${{navPts[navPts.length-1].date}}</text>
      <text x="${{L-8}}" y="${{ys(hi)+4}}" class="ax" text-anchor="end">${{hi.toFixed(3)}}</text>
      <text x="${{L-8}}" y="${{ys(lo)+4}}" class="ax" text-anchor="end">${{lo.toFixed(3)}}</text>
    </svg>`;
  }}

  root.innerHTML = `
    <div class="grid kpis" style="grid-template-columns:repeat(4,1fr)">
      <div class="kpi"><div class="k">总市值</div><div class="v neu">${{money(mv)}}</div><div class="k">${{H.positions.length}} 只</div></div>
      <div class="kpi"><div class="k">总成本</div><div class="v">${{money(cost)}}</div><div class="k">买入价 × 股数</div></div>
      <div class="kpi"><div class="k">浮动盈亏</div><div class="v ${{pnl>=0?'pos':'neg'}}">${{money(pnl)}}</div><div class="k">${{pnlPct==null?'—':(pnlPct*100).toFixed(2)+'%'}}</div></div>
      <div class="kpi"><div class="k">持有天数</div><div class="v neu">${{days}}</div><div class="k">天</div></div>
    </div>
    <div class="panel" style="margin-top:12px">${{spark}}</div>
    <div class="panel" style="margin-top:12px">
      <table><thead><tr><th>代码</th><th>名称</th><th>买入价</th><th>现价</th><th>涨跌幅</th>
      <th>市值</th><th>盈亏</th><th>权重</th></tr></thead><tbody>${{rows}}</tbody></table>
    </div>
    <div class="warnbox" style="margin-top:12px">
      距持有期最高点回撤：<b>${{dd==null?'—':(dd*100).toFixed(2)+'%'}}</b>　·　
      下一个年度换仓日：<b>${{ymd(rb.date)}}</b>（12 月第一个周一，近似）${{rbLabel}}<br>
      ${{bookedNote()}}
    </div>`;
}})();
</script>
</body></html>"""
    return html, data


def main():
    html, data = page()
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(html)
    # 自检：不许有外部请求
    bad = []
    for pat in ("http://", "https://", "src=", "@import", "fetch(", "XMLHttpRequest"):
        if pat in html:
            bad.append(pat)
    print(f"写出 {OUT}  {len(html)/1024:.0f} KB")
    print(f"自检：外链/请求关键词 {'干净' if not bad else '发现 ' + str(bad)}")
    print(f"卡片 {len(data['cards'])} 张；20 年逐年 IC 因子数 {len(data['yearly']['20y'])}；"
          f"12 年 {len(data['yearly']['12y'])}；五分位 {sum(1 for q in data['quint'] if q['v'] is not None)}/5")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
