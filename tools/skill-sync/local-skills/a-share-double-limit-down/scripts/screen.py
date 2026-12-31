#!/usr/bin/env python3
"""Read public Eastmoney quotes and prefilter a double-limit-down watchlist."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from functools import partial
import json
from statistics import mean
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


CHINA = ZoneInfo("Asia/Shanghai")
HISTORY = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
POOL = "https://push2ex.eastmoney.com/getTopicDTPool"
RANK = "https://push2.eastmoney.com/api/qt/clist/get"
CENT = Decimal("0.01")


def provider(url, **params):
    request = Request(
        url + "?" + urlencode(params),
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
    )
    with urlopen(request, timeout=8) as response:
        reply = json.load(response)
    data = reply.get("data")
    if reply.get("rc") != 0 or not isinstance(data, dict):
        raise ValueError(f"{url}: invalid or missing data")
    return data


def trading_bars(secid, end):
    history = provider(
        HISTORY, secid=secid, klt=101, fqt=0, lmt=35, end=end.replace("-", ""),
        fields1="f1,f2,f3,f4,f5,f6", fields2="f51,f52,f53,f54,f55,f56",
    )
    bars = []
    for row in history.get("klines", []):
        day, opening, close, high, low, volume = row.split(",")[:6]
        bars.append({
            "date": day, "open": Decimal(opening), "close": Decimal(close),
            "high": Decimal(high), "low": Decimal(low), "volume": int(float(volume)),
        })
    return bars


def floor_price(previous, code, name, day):
    if code.startswith(("300", "301", "688", "689")):
        rate = Decimal("0.20")
    elif code.startswith(("4", "8", "92")):
        rate = Decimal("0.30")
    elif is_special(name) and day < "2026-07-06":
        rate = Decimal("0.05")
    else:
        rate = Decimal("0.10")
    rounded = (previous * (1 - rate)).quantize(CENT, rounding=ROUND_HALF_UP)
    return max(CENT, min(rounded, previous - CENT))


def is_special(name):
    return "ST" in name.upper() or name.startswith(("N", "C", "退")) or "退市" in name


def limit_pool(day):
    data = provider(
        POOL, ut="7eea3edcaed734bea9cbfc24409ed989", dpt="wz.ztzt",
        pageindex=0, pagesize=200, sort="fund:asc", date=day.replace("-", ""),
    )
    entries = data["pool"]
    # qdate is the provider's latest trading date, even for historical pools.
    # The exact selected session is verified against each candidate's daily bar.
    if str(data["qdate"]) < day.replace("-", "") or len(entries) != data["tc"]:
        raise ValueError(f"{day}: limit-down pool date or count mismatch")
    return {
        (item["m"], item["c"]): {"name": item["n"], "industry": item.get("hybk")}
        for item in entries
    }


def ranking_crosscheck(day):
    matches = {}
    markets = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
    for page in range(1, 6):
        data = provider(
            RANK, pn=page, pz=50, po=0, np=1, fltt=2, invt=2,
            fid="f3", fs=markets, fields="f2,f3,f12,f13,f14,f18,f124",
            ut="bd1d9ddb04089700cf9c27f6f7426281",
        )
        rows = data["diff"]
        active = [
            row for row in rows if isinstance(row.get("f124"), (int, float))
            and 0 < row["f124"]
            and isinstance(row.get("f2"), (int, float))
            and isinstance(row.get("f18"), (int, float))
            and row["f18"] > 0
            and isinstance(row.get("f3"), (int, float))
        ]
        if not active or not any(
            datetime.fromtimestamp(row["f124"], CHINA).date().isoformat() == day
            for row in active
        ):
            raise ValueError("fallers snapshot is stale or unavailable")
        for row in active:
            if datetime.fromtimestamp(row["f124"], CHINA).date().isoformat() != day:
                continue
            code, name = row["f12"], row["f14"]
            previous = Decimal(str(row["f18"]))
            if Decimal(str(row["f2"])) == floor_price(previous, code, name, day):
                matches[(row["f13"], code)] = {"name": name, "industry": None}
        if active[-1]["f3"] > -8 or page * 50 >= data["total"]:
            return matches
    raise ValueError("fallers snapshot extends beyond the checked pages")


def inspect_stock(job, *, day, previous, pools):
    key, identity = job
    market, code = key
    name = identity["name"]
    bars = trading_bars(f"{market}.{code}", day)
    if len(bars) < 3 or bars[-1]["date"] != day:
        raise ValueError(f"{code}: current session bar unavailable")

    index = len(bars) - 1
    current_limit = key in pools[day]
    reference = index
    if not current_limit:
        reference -= 1
        if bars[reference]["date"] != previous:
            raise ValueError(f"{code}: prior-session bar unavailable")

    first_check = bars[reference]
    expected = floor_price(bars[reference - 1]["close"], code, name, first_check["date"])
    if first_check["close"] != expected:
        raise ValueError(f"{code}: limit-down pool and daily price disagree on {first_check['date']}")

    while reference > 1:
        prior = bars[reference - 1]
        before = bars[reference - 2]
        if prior["close"] != floor_price(before["close"], code, name, prior["date"]):
            break
        reference -= 1

    limit_day, red = bars[reference], bars[reference - 1]
    earlier = bars[max(0, reference - 6):reference - 1]
    average_volume = mean(bar["volume"] for bar in earlier) if len(earlier) == 5 else None
    red_multiple = red["volume"] / average_volume if average_volume else None
    ratio = limit_day["volume"] / red["volume"] if red["volume"] else None
    today = bars[-1]
    today_limit = floor_price(bars[-2]["close"], code, name, day)
    days_to_next = index - reference + 2
    notes = []
    if ratio is None or ratio >= 1 / 3:
        notes.append("首跌停量比未达到低于1/3")
    if red["close"] <= red["open"]:
        notes.append("首跌停前不是红K")
    if red_multiple is None or red_multiple < 1.2:
        notes.append("前一红K的放量参考未满足或待核实")
    if is_special(name):
        status = "特殊样本"
    elif not current_limit:
        status = "已触板打开" if today["low"] <= today_limit else "已离开跌停区，核对竞价"
    elif days_to_next > 3:
        status = "超过第2至3日窗口"
    elif notes:
        status = "初筛未通过"
    else:
        status = "待核对板块和次日开板"
    return {
        "code": code, "name": name, "industry": identity["industry"], "status": status,
        "first_limit": limit_day["date"], "reference_bar": red["date"],
        "reference_open": red["open"], "reference_close": red["close"],
        "reference_volume": red["volume"], "first_limit_volume": limit_day["volume"],
        "volume_ratio_pct": round(ratio * 100, 2) if ratio is not None else None,
        "reference_volume_vs_prior_5": round(red_multiple, 2) if red_multiple is not None else None,
        "next_session_day_if_trading_continues": days_to_next, "snapshot_open": today["open"],
        "snapshot_low": today["low"], "snapshot_close": today["close"],
        "snapshot_limit_price_estimate": today_limit, "closed_at_limit": current_limit,
        "notes": notes,
    }


def screen(as_of, current_time):
    sessions = trading_bars("1.000001", current_time.date().isoformat())
    complete = [
        bar["date"] for bar in sessions
        if bar["date"] < current_time.date().isoformat() or current_time.time() >= time(15, 5)
    ]
    if not complete:
        raise ValueError("no completed sessions")
    day = as_of or complete[-1]
    if day not in complete[1:]:
        raise ValueError(f"{day}: no completed session with a prior bar")
    previous = complete[complete.index(day) - 1]
    is_latest = day == sessions[-1]["date"]
    warnings = []
    results = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        jobs = {d: executor.submit(limit_pool, d) for d in (day, previous)}
        crosscheck = executor.submit(ranking_crosscheck, day) if is_latest else None
        pools = {}
        loaded = {}
        for d, task in jobs.items():
            try:
                pools[d] = task.result()
                loaded[d] = True
            except (OSError, ValueError, KeyError) as exc:
                pools[d] = {}
                loaded[d] = False
                warnings.append(f"{d}: {exc}")
        pool_count = len(pools[day])
        crosscheck_ok = False
        if crosscheck:
            try:
                matches = crosscheck.result()
                pools[day] = matches | pools[day]
                crosscheck_ok = True
            except (OSError, ValueError, KeyError) as exc:
                warnings.append(str(exc))
        else:
            warnings.append("历史筛选不使用当前跌幅榜；覆盖以历史跌停池为准。")
        if pool_count == 0 and not crosscheck_ok:
            warnings.append("空跌停池未交叉验证，不能判断市场无候选。")
        all_candidates = pools[previous] | pools[day]
        inspect = partial(inspect_stock, day=day, previous=previous, pools=pools)
        tasks = {key: executor.submit(inspect, (key, stock)) for key, stock in all_candidates.items()}
        for key, task in tasks.items():
            try:
                results.append(task.result())
            except (OSError, ValueError, KeyError) as exc:
                warnings.append(f"{key[1]}: {exc}")
    results.sort(key=lambda row: (
        not row["closed_at_limit"], row["volume_ratio_pct"] is None,
        row["volume_ratio_pct"] or 0, row["code"],
    ))
    return {
        "session": day, "previous_session": previous, "timezone": "Asia/Shanghai",
        "market_data_as_of": current_time.isoformat(timespec="seconds"),
        "exchange_volume_unit": "lots", "pool_ok": loaded, "snapshot_checked": crosscheck_ok,
        "current_pool_count": pool_count, "observed_current_limit_count": len(pools[day]),
        "prior_pool_count": len(pools[previous]), "rows": results, "warnings": warnings,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=lambda value: date.fromisoformat(value).isoformat())
    args = parser.parse_args()
    try:
        data = screen(args.date, datetime.now(CHINA))
    except (OSError, ValueError, KeyError) as exc:
        print(f"无法完成行情初筛: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
