"use strict";
const $ = id => document.getElementById(id);
const {years, schema} = JSON.parse($("data").textContent);
const equal = schema === "stock.equal.v1";
const names = {stocks_cash:"留现金", mixed:"固定轮动", dynamic:"动态轮动",
  hold_510050:"持有 510050", hold_510300:"持有 510300", hold_510500:"持有 510500", hold_512100:"持有 512100"};
const types = ["费用与滑点","ETF 年初买入","ETF 年内交易","个股交易"];
const pairs = [["dynamic","mixed"], ["mixed","stocks_cash"], ["dynamic","stocks_cash"]];
if (equal) {
  names.equal = "四只等权";
  pairs.unshift(["mixed","equal"], ["dynamic","equal"], ["equal","stocks_cash"]);
  document.title = "轮动与等权持有 · Stock 年度研究";
  document.querySelector("h1").textContent = "轮动能胜过四只 ETF 等权持有吗？";
  $("intro").textContent = "每年以 20,000 元重新开始，个股持仓相同。等权组年初每只 ETF 预算 2,500 元，整手买入后持有，余款留现金。";
  $("groups-title").textContent = "八组账户对照";
  $("allocation").hidden = false;
}
for (const k of Object.keys(names).filter(k => k.startsWith("hold_"))) pairs.push(["mixed", k], ["dynamic", k]);
const selectedYear = location.hash.slice(1);
let year = Object.hasOwn(years, selectedYear) ? selectedYear : "2024", type = 0, index = 0, pair = 0;
const category = c => !c.missed ? 0 : c.missed.asset === "stock" ? 3 : c.missed.initial ? 1 : 2;
const label = c => c.missed ? [c.missed.date, c.missed.code.split(".").pop(),
  c.missed.side === "buy" ? "买入" : "卖出"].join(" · ") : c.label;
const cents = value => Math.round(Number(value) * 100);
const amount = n => (n / 100).toLocaleString("zh-CN", {minimumFractionDigits:2, maximumFractionDigits:2});
const delta = n => (n > 0 ? "+" : "") + amount(n);
const color = n => n < 0 ? "neg" : n > 0 ? "pos" : "";
const pct = v => (v * 100).toFixed(2) + "%";
const gap = (c, [a,b]) => cents(c.groups[a].nav) - cents(c.groups[b].nav);
const title = ([a,b]) => names[a] + " − " + names[b];
function button(host, text, selected, click) {
  const node = document.createElement("button");
  node.textContent = text;
  node.setAttribute("aria-pressed", String(selected));
  node.onclick = click;
  host.append(node);
  return node;
}
function setup() {
  const list = years[year].filter(c => category(c) === type);
  $("years").replaceChildren();
  for (const y of Object.keys(years)) {
    button($("years"), y, y === year, () => {
      year = y;
      if (!years[y].some(c => category(c) === type)) type = 0;
      setup();
      $("years").querySelector('[aria-pressed="true"]').focus();
    });
  }
  $("types").replaceChildren();
  types.forEach((text,t) => {
    if (years[year].some(c => category(c) === t))
      button($("types"), text, type === t, () => {
        type = t;
        setup();
        $("types").querySelector('[aria-pressed="true"]').focus();
      });
  });
  $("cases").replaceChildren(...list.map((c,i) => new Option(label(c),i)));
  $("cases").onchange = e => render(list, Number(e.target.value));
  render(list, 0);
}
function render(list, selected) {
  index = selected;
  $("cases").value = String(index);
  const scenario = list[index], base = years[year][0];
  const groups = Object.keys(names).sort((a,b) => scenario.groups[a].rank - scenario.groups[b].rank);
  const changed = groups.filter(k => scenario.groups[k].rank !== base.groups[k].rank).length;
  $("assumptions").textContent = "单边滑点 " + scenario.bps + " 个基点　·　佣金万分之" +
    Number((Number(scenario.commission)*10000).toFixed(6)) + "　·　每笔最低 " + scenario.minimum + " 元" +
    (type ? "　·　仅错过指定开盘委托" : "");
  $("rank").textContent = year + " 年　·　较同年基线有 " + changed + " 组名次变化";
  if (equal) {
    const {notional, shares, dividends, weights} = scenario.allocation;
    const lots = Object.entries(shares).map(([code, n]) => code.slice(3) + " × " + n + " 份");
    const exposure = Object.entries(weights).map(([k, w]) => names[k] + " " + pct(w));
    $("allocation").textContent = "等权组买入 " + amount(cents(notional)) + " 元，ETF 应计分红 " +
      amount(cents(dividends)) + " 元。" + lots.join("，") + "。日均 ETF 仓位为 " + exposure.join("，") + "。";
  }
  $("pairs").replaceChildren();
  pairs.slice(0,3).forEach((p,i) => {
    const node = button($("pairs"), title(p), i === pair, () => {
      pair = i;
      render(list, index);
      $("pairs").children[i].focus({preventScroll:true});
    });
    const strong = document.createElement("strong"), small = document.createElement("small");
    strong.textContent = delta(gap(scenario,p));
    small.textContent = "基线差额 " + delta(gap(base,p));
    if (equal) {
      const dd = scenario.groups[p[0]].drawdown - scenario.groups[p[1]].drawdown;
      small.textContent += dd === 0 ? " · 回撤相同" :
        " · 回撤" + (dd > 0 ? "加深 " : "减轻 ") + (Math.abs(dd) * 100).toFixed(2) + " 个百分点";
    }
    node.append(strong, small);
  });
  $("rows").replaceChildren();
  for (const k of groups) {
    const s = scenario.groups[k], b = base.groups[k], diff = cents(s.nav) - cents(b.nav);
    const tr = $("rows").insertRow(), head = document.createElement("th");
    head.scope = "row";
    head.textContent = names[k];
    const rank = document.createElement("small");
    rank.textContent = s.rank === b.rank ? "第 " + s.rank + " 名" : "名次 " + b.rank + " → " + s.rank;
    if (s.rank !== b.rank) rank.className = "mark";
    head.append(rank);
    tr.append(head);
    function cell(text, note, cls) {
      const td = tr.insertCell();
      td.dataset.field = document.querySelectorAll("thead th")[td.cellIndex].textContent;
      td.textContent = text;
      if (cls) td.className = cls;
      if (note) td.appendChild(document.createElement("small")).textContent = note;
    }
    cell(amount(cents(s.nav)));
    cell(delta(diff), null, color(diff));
    cell(pct(s.drawdown), "基线 " + pct(b.drawdown));
    cell(amount(cents(s.fees)), "滑点 " + amount(cents(s.slippage)));
    cell(s.fills + " / " + s.pending);
    cell(s.misses || "—", null, s.misses ? "mark" : "");
  }
  const diffs = list.map(c => gap(c,pairs[pair]));
  const min = Math.min(...diffs), max = Math.max(...diffs), extent = Math.max(1, -min, max);
  $("chart-title").textContent = "期末资产差额　·　" + types[type];
  $("comparison").replaceChildren(...pairs.map((p,i) => new Option(title(p),i)));
  $("comparison").value = String(pair);
  $("comparison").onchange = e => {
    pair = Number(e.target.value);
    render(list, index);
  };
  $("range").textContent = year + " 年的 " + list.length + " 个情景中，差额在 " + delta(min) +
    " 至 " + delta(max) + " 元之间。";
  $("chart").replaceChildren();
  list.forEach((c,i) => {
    const row = button($("chart"), "", i === index, () => {
      render(list, i);
      $("chart").children[i].focus({preventScroll:true});
    });
    row.className = "bar";
    const name = document.createElement("span"), track = document.createElement("span");
    const bar = document.createElement("i"), value = document.createElement("b");
    name.textContent = label(c);
    track.className = "track";
    bar.className = value.className = color(diffs[i]);
    const width = 50 * Math.abs(diffs[i]) / extent;
    bar.style.left = (diffs[i] < 0 ? 50-width : 50) + "%";
    bar.style.width = width + "%";
    value.textContent = delta(diffs[i]);
    track.append(bar);
    row.append(name, track, value);
  });
}
setup();
