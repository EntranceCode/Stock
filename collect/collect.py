# -*- coding: utf-8 -*-
r"""环0 数据采集器：baostock -> 16 列 schema / 按年分区 parquet / zstd。

内置三条实测约束：
  1) 每 200 只重登录一次（长会话会以 WinError 10038 断连）
  2) 单票重试 <= 3 次，失败记入 fail_list.json，不阻塞整批
  3) 断点续跑：已完成 code 记在 data/state/done_codes.jsonl，重跑自动跳过

用法示例：
  & $py "$root\collect\collect.py" --sample 300 --seed 42 --start 2015-01-01 --end 2026-12-04
  & $py "$root\collect\collect.py" --resume          # 继续上一次没采完的
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import baostock as bs

RAW_FIELDS = "date,code,open,high,low,close,preclose,volume,amount,turn,tradestatus,pctChg,isST"

SCHEMA = pa.schema([
    ("date", pa.date32()),
    ("code", pa.string()),
    ("open", pa.float64()), ("high", pa.float64()), ("low", pa.float64()),
    ("close", pa.float64()), ("preclose", pa.float64()),
    ("adj_ratio", pa.float64()),
    ("volume", pa.int64()), ("amount", pa.float64()),
    ("turn", pa.float64()),
    ("tradestatus", pa.int8()),
    ("pct_chg", pa.float64()), ("is_st", pa.int8()),
    ("limit_up", pa.float64()), ("limit_down", pa.float64()),
])


def login() -> bool:
    lg = bs.login()
    if lg.error_code != "0":
        print(f"  [login FAIL] {lg.error_msg}", flush=True)
        return False
    return True


def one_query(code: str, fields: str, start: str, end: str, adjust: str = "3"):
    rs = bs.query_history_k_data_plus(code, fields, start_date=start, end_date=end,
                                     frequency="d", adjustflag=adjust)
    if rs.error_code != "0":
        return None, rs.error_code, rs.error_msg
    rows = []
    while rs.next():
        rows.append(rs.get_row_data())
    return rows, rs.error_code, rs.error_msg


def ratio_for(code: str, is_st: int) -> float:
    n = code.split(".")[1]
    if n[:3] in ("688", "689"):
        return 0.20
    if n[:3] in ("300", "301", "302"):
        return 0.20
    return 0.05 if is_st == 1 else 0.10


def fetch_one(code: str, start: str, end: str):
    """单票取原始 + 后复权收盘，返回 16 列 DataFrame；失败返回 (None, reason)。"""
    rows, ec, msg = one_query(code, RAW_FIELDS, start, end, "3")
    if rows is None:
        return None, f"raw ec={ec} {msg}"
    if not rows:
        return None, "raw empty"
    df = pd.DataFrame(rows, columns=RAW_FIELDS.split(","))
    hrows, _, _ = one_query(code, "date,close", start, end, "1")
    if not hrows:
        return None, "hfq empty"
    hfq = pd.DataFrame(hrows, columns=["date", "close"]).rename(columns={"close": "hfq_close"})

    for c in ("open", "high", "low", "close", "preclose", "volume", "amount", "turn", "pctChg"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    hfq["hfq_close"] = pd.to_numeric(hfq["hfq_close"], errors="coerce")
    df = df.merge(hfq, on="date", how="left")
    if df["hfq_close"].isna().any():
        n_bad = int(df["hfq_close"].isna().sum())
        if n_bad > 0.02 * len(df):
            return None, f"hfq 缺失 {n_bad}/{len(df)}"

    df["adj_ratio"] = df["hfq_close"] / df["close"]
    df["is_st"] = pd.to_numeric(df["isST"], errors="coerce").fillna(0).astype(int)
    df["r"] = df.apply(lambda x: ratio_for(code, int(x["is_st"])), axis=1)
    df["limit_up"] = (df["preclose"] + df["preclose"] * df["r"]).round(2)
    df["limit_down"] = (df["preclose"] - df["preclose"] * df["r"]).round(2)

    out = df.assign(
        date=pd.to_datetime(df["date"]).dt.date,
        volume=df["volume"].fillna(0).astype("int64"),
        tradestatus=df["tradestatus"].astype("int8"),
        is_st=df["is_st"].astype("int8"),
        pct_chg=df["pctChg"],
    )[[c.name for c in SCHEMA]]
    return out, ""


def write_parts(df: pd.DataFrame, out_dir: str, part_id: int) -> list[str]:
    paths = []
    for year, g in df.groupby(pd.to_datetime(df["date"]).dt.year):
        d = os.path.join(out_dir, f"year={year}")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"part-{part_id:05d}.parquet")
        pq.write_table(pa.Table.from_pandas(g, schema=SCHEMA, preserve_index=False),
                       p, compression="zstd", row_group_size=max(len(g), 1))
        paths.append(p)
    return paths


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--start", default="2015-01-01")
    ap.add_argument("--end", default="2026-12-04")
    ap.add_argument("--sample", type=int, default=300, help="从 universe 里抽多少只")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--universe-day", default="2016-01-04", help="point-in-time 清单日")
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--relogin-every", type=int, default=200)
    ap.add_argument("--max-retry", type=int, default=3)
    ap.add_argument("--resume", action="store_true", help="只补未完成的 code")
    args = ap.parse_args()

    raw_dir = os.path.join(args.root, "data", "raw")
    state_dir = os.path.join(args.root, "data", "state")
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    done_path = os.path.join(state_dir, "done_codes.jsonl")
    fail_path = os.path.join(state_dir, "fail_list.json")
    univ_path = os.path.join(state_dir, f"universe_{args.sample}_{args.seed}.json")

    # universe（一次生成后固定，保证多次运行是同一批票）
    if os.path.exists(univ_path):
        codes = json.load(open(univ_path, encoding="utf-8"))
    else:
        if not login():
            return 2
        rs = bs.query_all_stock(day=args.universe_day)
        rows = []
        while rs.error_code == "0" and rs.next():
            rows.append(rs.get_row_data())
        alldf = pd.DataFrame(rows, columns=rs.fields)
        # 只保留个股：sh.60/68（主板/科创）、sz.00/30（主板/创业）；剔除 sz.399xxx 板块指数
        pool = [c for c in alldf["code"]
                if re.match(r"^(sh\.(60|68)|sz\.(00|30))\d{4}$", c)]
        bs.logout()
        random.seed(args.seed)
        codes = sorted(random.sample(pool, min(args.sample, len(pool)))
                       if len(pool) > args.sample else pool)
        json.dump(codes, open(univ_path, "w", encoding="utf-8"), ensure_ascii=False)
        print(f"universe: {len(pool)} 只候选 → 抽样 {len(codes)} 只（{args.universe_day} 清单）", flush=True)

    # 已完成集合**以盘上真实存在的 code 为准**，不以台账为准。
    # 原因：台账是逐只追加的，而数据是按 batch 落盘的；中途被杀会留下"台账有、盘上没有"的洞。
    # 台账只作为给人看的镜像，每次启动按盘重建，保证 done 与数据永远一致。
    done = set()
    part_id = 0
    if os.path.isdir(raw_dir):
        for ydir in sorted(os.listdir(raw_dir)):
            ypath = os.path.join(raw_dir, ydir)
            if not os.path.isdir(ypath):
                continue
            for f in os.listdir(ypath):
                if not f.startswith("part-"):
                    continue
                try:
                    part_id = max(part_id, int(f.split("-")[1].split(".")[0]) + 1)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    done |= set(pd.read_parquet(os.path.join(ypath, f), columns=["code"])["code"].unique())
                except Exception:  # noqa: BLE001
                    pass
    with open(done_path, "w", encoding="utf-8") as fh:
        for c in sorted(done):
            fh.write(json.dumps({"code": c, "rows": -1, "src": "disk"}, ensure_ascii=False) + "\n")
    print(f"盘上已有 {len(done)} 只，下一个 part_id={part_id}", flush=True)
    todo = [c for c in codes if c not in done]
    print(f"universe={len(codes)} 已完成={len(done)} 本次待采={len(todo)}", flush=True)
    if not todo:
        print("没有待采的 code，直接退出（断点续跑无需重采）")
        return 0

    fails = json.load(open(fail_path, encoding="utf-8")) if os.path.exists(fail_path) else {}

    if not login():
        return 2
    t0 = time.time()
    n_ok = n_fail = 0
    rows_total = 0
    buf: list[pd.DataFrame] = []
    buf_n = 0
    served = 0

    def flush():
        nonlocal buf, buf_n, part_id, rows_total
        if not buf:
            return
        big = pd.concat(buf, ignore_index=True)
        rows_total += len(big)
        write_parts(big, raw_dir, part_id)
        part_id += 1
        buf, buf_n = [], 0

    for i, code in enumerate(todo, 1):
        if served >= args.relogin_every:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass
            login()
            served = 0
        ok = False
        for attempt in range(1, args.max_retry + 1):
            df, reason = fetch_one(code, args.start, args.end)
            if df is not None:
                buf.append(df)
                buf_n += 1
                served += 1
                n_ok += 1
                ok = True
                with open(done_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"code": code, "rows": len(df)}, ensure_ascii=False) + "\n")
                break
            if attempt == args.max_retry:
                fails[code] = reason
                n_fail += 1
            else:
                time.sleep(1.5)
                if "空" in reason or "ec=" in reason:
                    try:
                        bs.logout(); login(); served = 0
                    except Exception:  # noqa: BLE001
                        pass
        if buf_n >= args.batch:
            flush()
        if i % 10 == 0 or i == len(todo):
            el = time.time() - t0
            print(f"  {i}/{len(todo)} ok={n_ok} fail={n_fail} rows={rows_total + (sum(len(x) for x in buf))} "
                  f"{el:.0f}s ({el/i:.2f}s/只)", flush=True)

    flush()
    json.dump(fails, open(fail_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    try:
        bs.logout()
    except Exception:  # noqa: BLE001
        pass
    el = time.time() - t0
    print(f"\n完成：成功 {n_ok} 只 / 失败 {n_fail} 只 / 本批 {rows_total} 行 / 耗时 {el:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
