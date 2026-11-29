"""Register this round's external evidence: field glossary, listing documents.

Evidence-only. Nothing here changes gates, snapshots, or prior resolutions.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/external_evidence_registry"

FIELD_GLOSSARY = {
    "kind": "eastmoney_official_f10_metric_glossary",
    "source_url": ("https://emweb.securities.eastmoney.com/OperationsRequired/"
                   "Index?type=web&code=SZ000001"),
    "fetched_at": "2026-11-29",
    "key_points": [
        "基本每股收益（披露值）来自于上市公司财报",
        "除定期财务报告之外，若上市公司披露了业绩快报，将采用披露的最新业绩快报净利润数据计算每股收益",
        "扣非每股收益/稀释每股收益取值于上市公司最新财报",
        "加权净资产收益率说明未提及年化/未年化口径区分",
        "说明针对最新指标栏目；历史各报告期行的取值规则未在页面声明",
    ],
    "limitations": [
        "page-level narrative, not a per-field machine-readable data contract",
        "historical snapshot rows are not covered by the stated rules",
    ],
}

FIELD_NAME_CORROBORATION = {
    "kind": "third_party_field_name_table_akshare",
    "source_url": "https://www.toutiao.com/article/7589606831790604826/",
    "mapping": {"EPSJB": "基本每股收益(元)", "EPSKCJB": "扣非每股收益(元)",
                "EPSXS": "稀释每股收益(元)", "ROEJQ": "加权ROE"},
    "consequence": ("EPSJB is documented as basic EPS; the 000012 rows where "
                    "EPSJB equals the diluted printed value are therefore a "
                    "data-problem candidate, not a field-semantics match"),
}

LISTING_CORROBORATIONS = [
    {"symbol": "600018", "tier": "first_party_official",
     "evidence": ("上市公告书（2006-10-24，证监发行字[2006]80号）: 上交所上字"
                  "[2006]687号文批准，新增股份2006-10-26起上市交易，简称上港集团"),
     "artifact": "listing_official_documents/20261129T111948Z_a18a7534/docs/"
                 "600018_relisting_announcement_2006.pdf",
     "conclusion": ("provider date 2006-10-26 is the relisting of swap shares; "
                    "official date 2000-07-19 is the original SIPAC listing; "
                    "definition-difference resolution corroborated"),
     "resolution_change": "none; official stays authoritative"},
    {"symbol": "000004", "tier": "second_party_media_consistent",
     "evidence": ("证券时报/中国经济网/百度百科多源一致：1990-12-01 深交所试营业"
                  "首日挂牌（深市老五股之深安达）"),
     "conclusion": "official date 1990-12-01 corroborated by consistent media",
     "resolution_change": "none"},
    {"symbol": "600555", "tier": "second_party_encyclopedia",
     "evidence": ("百度百科：2001-03-28 茉织华A股在上交所IPO上市（B股900955为"
                  "1999-01-14成立/上市候选）"),
     "conclusion": ("official 1999-01-18 may be the B-share date recorded under "
                    "the A-share code; new definition-difference sub-class "
                    "candidate (A/B dual dates), unverified"),
     "resolution_change": "none; needs first-party B-share listing document"},
    {"symbol": "000003/600614/600625", "tier": "not_obtainable_online",
     "evidence": ("1990-1994 老股票及已退市标的，电子披露体系前的官方文件无法在线"
                  "获得；交易所年鉴/纸面公告属线下获取"),
     "conclusion": "remains open as definition differences",
     "resolution_change": "none"},
]

REGIME_LABELS = {
    "kind": "public_analyst_regime_partition_candidate",
    "source_url": "https://cs.com.cn/gppd/201703/t20170314_5207111.html",
    "attribution": "荀玉根（海通证券）发表于中证网 2017-03-14 的公开牛熊震荡划分",
    "partitions": {
        "bull": ["1990/12-1993/2", "1996/1-1997/5", "1999/5-2001/6",
                 "2005/6-2007/10", "2008/10-2009/8", "2014/7-2015/6"],
        "bear": ["1993/2-1994/7", "2001/6-2002/1", "2004/9-2005/6",
                 "2007/10-2008/10", "2011/4-2012/1", "2015/6-2016/1"],
        "sideways": ["1994/7-1996/1", "1997/5-1999/5", "2002/1-2004/9",
                     "2009/8-2011/4", "2012/1-2014/7", "2016/1-"],
    },
    "limitations": [
        "analyst's subjective partition, not an authoritative dataset",
        "published 2017; explicit coverage ends 2016-01 and the research "
        "window (2018+) is NOT covered by dated partitions",
        "no machine-readable free dataset found; adoption requires a user "
        "decision on methodology (e.g. local index-derived labels)",
    ],
}


def main():
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "external_evidence_registry",
        "policy": ("evidence_only; gate_action=unchanged; backtest_ready=false; "
                   "no snapshot or prior resolution is modified"),
        "gate_action": "unchanged", "backtest_ready": False,
        "field_glossary": FIELD_GLOSSARY,
        "field_name_corroboration": FIELD_NAME_CORROBORATION,
        "listing_corroborations": LISTING_CORROBORATIONS,
        "regime_label_candidate": REGIME_LABELS,
    }
    path = directory / "registry.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path),
                      "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
