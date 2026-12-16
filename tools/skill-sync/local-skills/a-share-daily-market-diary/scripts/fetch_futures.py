#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉新浪期货快照，替代通达信 tdx_futures_quotes（本报告默认 0 次通达信）。

股指用连续合约 nf_IF0 等，收盘价与通达信主力一致。
商品连续合约在 21:00 后可能切到夜盘；隔夜生成时看 quote_date，
若已大于报告日，正文标注「含夜盘」，不要回退去打通达信。

用法:
  python3 fetch_futures.py
  python3 fetch_futures.py --spots 4665.88,2916.13,7990.33,7769.82
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys

LIST = "nf_IF0,nf_IH0,nf_IC0,nf_IM0,nf_CU0,nf_AU0,nf_SC0,nf_RB0,nf_I0"
INDEX = {
    "nf_IF0": ("沪深300", "IF"),
    "nf_IH0": ("上证50", "IH"),
    "nf_IC0": ("中证500", "IC"),
    "nf_IM0": ("中证1000", "IM"),
}
COMM = {
    "nf_CU0": ("沪铜", "有色"),
    "nf_AU0": ("黄金", "贵金属"),
    "nf_SC0": ("原油", "石化"),
    "nf_RB0": ("螺纹", "钢铁/基建"),
    "nf_I0": ("铁矿", "钢铁"),
}


def sina_raw() -> str:
    url = f"http://hq.sinajs.cn/list={LIST}"
    r = subprocess.run(
        ["curl", "-sS", "--max-time", "15", url, "-H", "Referer: https://finance.sina.com.cn"],
        capture_output=True,
        check=False,
    )
    if r.returncode != 0:
        raise SystemExit(r.stderr.decode("utf-8", "replace") or "curl failed")
    return r.stdout.decode("gbk", errors="replace")


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_block(name: str, body: str):
    p = [x.strip() for x in body.split(",")]
    if name in INDEX:
        last, prev = fnum(p[3]), fnum(p[14]) if len(p) > 14 else None
        qdate = p[-8] if len(p) > 8 and "-" in p[-8] else (p[-7] if len(p) > 7 else "")
        label, prefix = INDEX[name]
        return {
            "kind": "index",
            "symbol": name,
            "prefix": prefix,
            "name": label,
            "price": last,
            "prev": prev,
            "quote_date": qdate,
        }
    # 商品：名称,时间,开,高,低,?,最新,买,卖,?,昨结,...日期
    last, prev = fnum(p[6]) if len(p) > 6 else None, fnum(p[10]) if len(p) > 10 else None
    qdate = next((x for x in p if len(x) == 10 and x[4] == "-"), "")
    label, mp = COMM[name]
    return {
        "kind": "commodity",
        "symbol": name,
        "name": label,
        "map": mp,
        "price": last,
        "prev": prev,
        "quote_date": qdate,
        "display_name": p[0] if p else label,
    }


def pct(last, prev):
    if last is None or not prev:
        return None
    return round((last / prev - 1) * 100, 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--spots",
        help="现货收盘，逗号分隔：沪深300,上证50,中证500,中证1000（westock data_quote）",
    )
    args = ap.parse_args()
    spots = []
    if args.spots:
        spots = [fnum(x) for x in args.spots.split(",")]
        if len(spots) != 4:
            sys.exit("--spots 需要 4 个数：沪深300,上证50,中证500,中证1000")

    raw = sina_raw()
    rows = {}
    for line in raw.splitlines():
        if "hq_str_" not in line or '=""' in line or '="' not in line:
            continue
        key = line.split("hq_str_", 1)[1].split("=", 1)[0]
        body = line.split('="', 1)[1].rsplit('";', 1)[0]
        if key in INDEX or key in COMM:
            rows[key] = parse_block(key, body)

    basis, commodities = [], []
    for i, sym in enumerate(("nf_IF0", "nf_IH0", "nf_IC0", "nf_IM0")):
        r = rows.get(sym)
        if not r or r["price"] is None:
            continue
        item = {
            "code": r["prefix"] + "0",
            "name": r["name"],
            "price": r["price"],
            "pct": pct(r["price"], r["prev"]),
            "quote_date": r["quote_date"],
        }
        if spots and spots[i] is not None:
            item["spot"] = spots[i]
            item["basis"] = round(r["price"] - spots[i], 1)
            item["basis_pct"] = round((r["price"] / spots[i] - 1) * 100, 2)
        basis.append(item)

    for sym in ("nf_SC0", "nf_AU0", "nf_CU0", "nf_RB0", "nf_I0"):
        r = rows.get(sym)
        if not r or r["price"] is None:
            continue
        price = r["price"]
        commodities.append(
            {
                "name": r["display_name"] or r["name"],
                "display": f"{price:,.2f}".rstrip("0").rstrip("."),
                "price": price,
                "pct": pct(price, r["prev"]),
                "map": r["map"],
                "quote_date": r["quote_date"],
            }
        )

    print(json.dumps({"source": "sina", "basis": basis, "commodities": commodities}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
