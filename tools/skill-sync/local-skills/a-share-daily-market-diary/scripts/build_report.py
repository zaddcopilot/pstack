#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把一份日报 JSON 渲染成市场日记 HTML，并可选校验、打开。

用法:
  python3 build_report.py --data ~/Documents/a-share-market-diary/data/2026-08-14.json
  python3 build_report.py --data data.json --validate --open

JSON 字段见 references/report_data.example.json。K 线可内嵌 bars，
或指向 westock data_kline 批量返回的原始 JSON 文件。
"""
from __future__ import annotations

import argparse
import datetime as dt
import html as htmlmod
import json
import os
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
TEMPLATE = SKILL / "assets" / "市场日记_template.html"
DEFAULT_OUT_DIR = Path.home() / "Documents" / "a-share-market-diary"
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def e(s) -> str:
    return htmlmod.escape("" if s is None else str(s), quote=True)


def sma(arr, n):
    out = []
    for i in range(len(arr)):
        w = arr[: i + 1] if i + 1 < n else arr[i + 1 - n : i + 1]
        out.append(round(sum(w) / len(w), 2))
    return out


def sentiment(up, down, limit_up, amount):
    den = up + down
    ratio = (up / den) if den else 0
    return round(ratio * 40 + min(limit_up / 100, 1) * 30 + min(amount / 30000, 1) * 30, 1)


def sentiment_label(score):
    if score < 20:
        return "冰点"
    if score < 40:
        return "偏冷"
    if score < 60:
        return "中性"
    if score < 80:
        return "偏暖"
    return "过热"


def badge_class(label):
    return {
        "冰点": "badge-danger",
        "偏冷": "badge-warning",
        "中性": "badge-neutral",
        "偏暖": "badge-success",
        "过热": "badge-danger",
        "有利": "badge-success",
        "不利": "badge-danger",
        "偏空收敛": "badge-warning",
        "偏空": "badge-danger",
    }.get(label, "badge-neutral")


def alert_bg(tone):
    return {
        "success": "linear-gradient(135deg, #16a34a 0%, #15803d 100%)",
        "warning": "linear-gradient(135deg, #92400e 0%, #b45309 100%)",
        "danger": "linear-gradient(135deg, #7f1d1d 0%, #991b1b 100%)",
        "neutral": "linear-gradient(135deg, #334155 0%, #1e293b 100%)",
    }.get(tone or "warning", "linear-gradient(135deg, #92400e 0%, #b45309 100%)")


def pct_cls(v):
    if v is None:
        return "neutral"
    return "up" if v > 0 else ("down" if v < 0 else "neutral")


def fmt_pct(v, signed=True):
    if v is None:
        return "—"
    if abs(v) < 0.005:
        return "0.00%"
    sign = "+" if v > 0 and signed else ""
    return f"{sign}{v:.2f}%"


def fmt_num(v, nd=2):
    if v is None:
        return "—"
    return f"{v:,.{nd}f}"


def J(obj):
    return json.dumps(obj, ensure_ascii=False)


def load_css():
    raw = TEMPLATE.read_text(encoding="utf-8")
    return raw.split("<style>", 1)[1].split("</style>", 1)[0]


def _bar_close(b):
    return b.get("close", b.get("last"))


def normalize_bars(bars):
    """Accept newest-first or oldest-first; return oldest-first dicts."""
    if not bars:
        return []
    out = []
    for b in bars:
        date = b.get("date") or b.get("time") or ""
        if isinstance(date, str) and "T" in date:
            date = date[:10]
        out.append(
            {
                "date": date,
                "open": float(b["open"]),
                "close": float(_bar_close(b)),
                "low": float(b["low"]),
                "high": float(b["high"]),
                "volume": float(b.get("volume") or 0),
            }
        )
    if len(out) >= 2 and out[0]["date"] > out[-1]["date"]:
        out.reverse()
    return out


def pack_kline(bars, n=60):
    bars = normalize_bars(bars)[-n:]
    dates, candles, closes, vols = [], [], [], []
    for b in bars:
        dates.append(b["date"][5:] if len(b["date"]) >= 10 else b["date"])
        o, c, lo, hi = (
            round(b["open"], 2),
            round(b["close"], 2),
            round(b["low"], 2),
            round(b["high"], 2),
        )
        candles.append([o, c, lo, hi])
        closes.append(c)
        vols.append(round(b["volume"] / 10000, 1))
    return {
        "dates": dates,
        "candles": candles,
        "ma5": sma(closes, 5),
        "ma10": sma(closes, 10),
        "ma20": sma(closes, 20),
        "ma60": sma(closes, 60),
        "vols": vols,
        "closes": closes,
    }


def extract_westock_kline(blob, symbol):
    """Parse westock data_kline batch JSON: {data:{data:[{symbol,data:{nodes}}]}}."""
    cur = blob
    for _ in range(3):
        if isinstance(cur, dict) and "data" in cur and not isinstance(cur.get("data"), list):
            nxt = cur["data"]
            if isinstance(nxt, dict) and ("nodes" in nxt or "kline" in nxt):
                break
            cur = nxt
        else:
            break
    items = cur.get("data") if isinstance(cur, dict) else cur
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("symbol") == symbol or item.get("code") == symbol:
                inner = item.get("data") or item
                nodes = inner.get("nodes") or inner.get("kline")
                if isinstance(nodes, list):
                    return nodes
    if isinstance(cur, dict) and symbol in cur:
        hit = cur[symbol]
        if isinstance(hit, dict):
            return hit.get("nodes") or hit.get("kline") or []
        if isinstance(hit, list):
            return hit
    return []


def resolve_kline(data):
    k = data.get("kline") or {}
    mapping = {
        "sh": ["sh", "sh000001"],
        "cyb": ["cyb", "sz399006"],
        "kc": ["kc", "sh000688"],
    }
    blob = None
    raw_file = k.get("westock_file")
    if raw_file:
        blob = json.loads(Path(raw_file).expanduser().read_text(encoding="utf-8"))
    bars = {}
    src = k.get("bars") or {}
    for key, aliases in mapping.items():
        found = None
        for a in aliases:
            if src.get(a):
                found = src[a]
                break
        if found is None and blob is not None:
            for a in aliases:
                found = extract_westock_kline(blob, a)
                if found:
                    break
        bars[key] = found or []
    return {name: pack_kline(v) for name, v in bars.items()}


def sort_top(items, reverse=False):
    """items: [{name, value, pct?}]. Return ascending by abs(value) unless reverse."""
    cleaned = []
    for it in items or []:
        cleaned.append(
            {
                "name": it["name"],
                "value": abs(float(it["value"])),
                "pct": it.get("pct") or "",
            }
        )
    cleaned.sort(key=lambda x: x["value"], reverse=reverse)
    return cleaned


def load_data(path):
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))


def render(data):
    date = data["date"]
    d = dt.date.fromisoformat(date)
    weekday = data.get("weekday") or WEEKDAYS[d.weekday()]
    sources = data.get("sources") or "westock-mcp / tdx-finance"
    css = load_css()

    b5 = data.get("breadth_5d") or []
    for row in b5:
        if "sentiment" not in row:
            row["sentiment"] = sentiment(
                row["up"], row["down"], row.get("limit_up") or 0, row["amount"]
            )
    today_b = b5[-1] if b5 else {}
    score = today_b.get("sentiment")
    if score is None and today_b:
        score = sentiment(today_b["up"], today_b["down"], today_b.get("limit_up") or 0, today_b["amount"])
    score = data.get("sentiment", score or 0)
    slabel = data.get("sentiment_label") or sentiment_label(score)
    badge = badge_class(slabel)
    prev_score = b5[-2]["sentiment"] if len(b5) >= 2 else None
    score_delta = None if prev_score is None else round(score - prev_score, 1)

    idx = data.get("indexes") or {}
    sh, cyb, kc = idx.get("sh") or {}, idx.get("cyb") or {}, idx.get("kc") or {}
    sz = idx.get("sz") or {}

    kl = resolve_kline(data)

    def last_ma(pack, key, nd=2):
        arr = pack.get(key) or []
        return arr[-1] if arr else None

    def chg_n(pack, n):
        c = pack.get("closes") or []
        if len(c) > n:
            return round((c[-1] / c[-1 - n] - 1) * 100, 2)
        return None

    tech_auto = {}
    for key, pack in kl.items():
        tech_auto[key] = {
            "ma5": last_ma(pack, "ma5"),
            "ma10": last_ma(pack, "ma10"),
            "ma20": last_ma(pack, "ma20"),
            "ma60": last_ma(pack, "ma60"),
            "chg5": chg_n(pack, 5),
            "chg20": chg_n(pack, 20),
        }

    cap = data.get("capital_7d") or {}
    cap_dates = cap.get("dates") or []
    main7 = cap.get("main") or []
    north7 = cap.get("north")
    margin7 = cap.get("margin")

    sec_in = sort_top(data.get("sector_in"))
    sec_out = sort_top(data.get("sector_out"))
    stk_in = sort_top(data.get("stock_in"))
    stk_out = sort_top(data.get("stock_out"))

    comm = data.get("commodities") or []
    # chart: ascending by pct so largest at top
    comm_sorted = sorted(comm, key=lambda x: float(x.get("pct") or 0))

    basis = data.get("basis") or []
    stages = data.get("stages") or []
    events = data.get("events") or {}
    vs = data.get("vs_prev") or {}
    alert = data.get("alert") or {}
    macro = data.get("macro") or {}
    tech = data.get("tech") or {}

    amount = today_b.get("amount")
    prev_amount = b5[-2]["amount"] if len(b5) >= 2 else None
    amount_delta = None if prev_amount is None or amount is None else amount - prev_amount

    def idx_card(obj, fallback_name):
        pct = obj.get("pct")
        return f"""
      <div class="index-card">
        <div class="ic-name">{e(obj.get("name") or fallback_name)}</div>
        <div class="ic-value">{fmt_num(obj.get("close"))}</div>
        <div class="ic-change {pct_cls(pct)}">{fmt_pct(pct)}</div>
        <div class="ic-detail">{e(obj.get("note") or "")}</div>
      </div>"""

    def metric_macro(label, item):
        item = item or {}
        val = item.get("value")
        display = item.get("display") or (f"{val}" if val is not None else "—")
        cls = item.get("cls") or "neutral"
        return f"""
      <div class="metric-card">
        <div class="label">{e(label)}</div>
        <div class="value {cls}">{e(display)}</div>
        <div class="change {cls}">{e(item.get("note") or "")}</div>
      </div>"""

    def top_names(items):
        return [x["name"] for x in items]

    def top_vals(items):
        return [round(x["value"], 2) for x in items]

    def event_items(rows, default_flag="cn"):
        out = []
        for ev in rows or []:
            flag = ev.get("flag") or default_flag
            extra = ' <span class="event-flag flag-important">★</span>' if ev.get("important") else ""
            out.append(
                f"""
        <div class="event-item">
          <div class="event-date"><div class="day">{e(ev.get("day"))}</div><div class="weekday">{e(ev.get("weekday") or "")}</div></div>
          <div class="event-content">
            <div class="event-name">{e(ev.get("title"))} <span class="event-flag flag-{e(flag)}">{e(ev.get("flag_text") or {"us":"美","cn":"中","industry":"行业"}.get(flag, flag))}</span>{extra}</div>
            <div class="event-desc">{e(ev.get("desc") or "")}</div>
          </div>
        </div>"""
            )
        return "\n".join(out)

    def stage_badge(name):
        m = {"加速期": "stage-accel", "启动期": "stage-start", "衰竭期": "stage-decline", "衰竭/兑现": "stage-decline", "回调期": "stage-callback"}
        return m.get(name, "stage-callback")

    capital_series = []
    if isinstance(north7, list) and len(north7) == 7:
        capital_series.append(
            "{name:'北向资金净流入',type:'bar',data:%s,itemStyle:{color:'#dc2626'},barWidth:'18%%'}"
            % J(north7)
        )
    if isinstance(main7, list) and len(main7) == 7:
        capital_series.append(
            "{name:'主力资金净流入',type:'bar',data:%s,itemStyle:{color:'#f59e0b',borderRadius:[3,3,0,0]},barWidth:'36%%'}"
            % J(main7)
        )
    if isinstance(margin7, list) and len(margin7) == 7:
        capital_series.append(
            "{name:'融资余额',type:'line',yAxisIndex:1,data:%s,itemStyle:{color:'#7c3aed'},lineStyle:{width:2.5},smooth:true}"
            % J(margin7)
        )
    capital_series_js = ",\n    ".join(capital_series)
    yaxis_js = "{type:'value',name:'净流入(亿)',axisLabel:{fontSize:11,color:'#64748b'}}"
    if isinstance(margin7, list) and len(margin7) == 7:
        yaxis_js = (
            "[{type:'value',name:'净流入(亿)',axisLabel:{fontSize:11,color:'#64748b'}},"
            "{type:'value',name:'融资余额(亿)',axisLabel:{fontSize:11,color:'#64748b'}}]"
        )

    comm_names = [c["name"] for c in comm_sorted]
    comm_vals = []
    for c in comm_sorted:
        p = float(c.get("pct") or 0)
        color = "#dc2626" if p >= 0 else "#16a34a"
        comm_vals.append({"value": p, "itemStyle": {"color": color}})

    score_delta_txt = ""
    if score_delta is not None:
        sign = "+" if score_delta > 0 else ""
        score_delta_txt = f" · 较昨日 {sign}{score_delta}"

    amount_txt = "—" if amount is None else f"{amount:,.0f}亿"
    if amount_delta is not None:
        if amount_delta < 0:
            amount_chg = f"↓ 缩量 {abs(amount_delta):,.0f}亿 vs 昨日"
            amount_cls = "down"
        elif amount_delta > 0:
            amount_chg = f"↑ 放量 {amount_delta:,.0f}亿 vs 昨日"
            amount_cls = "up"
        else:
            amount_chg = "持平"
            amount_cls = "neutral"
    else:
        amount_chg = today_b.get("amount_note") or ""
        amount_cls = "neutral"

    up_down_ratio = today_b.get("up_down_ratio")
    if up_down_ratio is None and today_b.get("down"):
        up_down_ratio = round(today_b["up"] / today_b["down"], 2)

    vs_rows = []
    for row in vs.get("rows") or []:
        vs_rows.append(
            f"""        <tr style="border-bottom:1px solid rgba(255,255,255,0.08);">
          <td>{e(row.get("dim"))}</td><td>{e(row.get("before"))}</td><td class="vs-arrow">→</td>
          <td>{e(row.get("after"))}</td><td style="color:{e(row.get("color") or "#fcd34d")};">{e(row.get("change"))}</td>
        </tr>"""
        )
    vs_points = []
    for i, p in enumerate(vs.get("points") or [], 1):
        vs_points.append(
            f"""    <div class="summary-item">
      <div class="num num-{min(i,4)}">{i}</div>
      <div class="text">{p}</div>
    </div>"""
        )

    focus_html = "<br>".join(e(x) for x in (events.get("focus") or []))

    def wave_analysis_html(key, t):
        summary = e(t.get("wave_summary") or t.get("wave") or "—")
        scenarios = t.get("wave_scenarios") or []
        cards = []
        for i, scenario in enumerate(scenarios, 1):
            cards.append(
                f"""<div style="margin-top:10px;padding:10px 12px;background:#fff;border:1px solid #e2e8f0;border-radius:8px;">
          <div style="font-weight:700;color:#334155;">情景{i} · {e(scenario.get("name") or "未命名")}</div>
          <div><strong>路径：</strong>{e(scenario.get("path") or "—")}</div>
          <div><strong>确认：</strong>{e(scenario.get("confirm") or "—")}</div>
          <div><strong>失效：</strong>{e(scenario.get("invalid") or "—")}</div>
        </div>"""
            )
        return (
            f'<div class="wave-summary">{summary}</div>'
            f'<div class="wave-scenarios" data-wave-key="{e(key)}" data-count="{len(scenarios)}">'
            + "".join(cards)
            + "</div>"
        )

    def tech_cell(key, title, close):
        t = (tech.get(key) or {})
        auto = tech_auto.get(key) or {}
        return f"""
        <tr>
          <td style="font-weight:700;">{e(title)}</td>
          <td>{fmt_num(close, 0) if close and close > 100 else fmt_num(close)}</td>
          <td>{fmt_num(auto.get("ma5"), 0) if (auto.get("ma5") or 0) > 100 else fmt_num(auto.get("ma5"))}</td>
          <td>{fmt_num(auto.get("ma10"), 0) if (auto.get("ma10") or 0) > 100 else fmt_num(auto.get("ma10"))}</td>
          <td>{fmt_num(auto.get("ma20"), 0) if (auto.get("ma20") or 0) > 100 else fmt_num(auto.get("ma20"))}</td>
          <td style="color:#94a3b8;">{fmt_num(auto.get("ma60"), 0) if (auto.get("ma60") or 0) > 100 else fmt_num(auto.get("ma60"))}</td>
          <td><span class="stage-badge {stage_badge(t.get("ma_state") or "回调期")}">{e(t.get("ma_state") or "—")}</span></td>
          <td class="{pct_cls(auto.get("chg5"))}">{fmt_pct(auto.get("chg5"))}</td>
          <td class="{pct_cls(auto.get("chg20"))}">{fmt_pct(auto.get("chg20"))}</td>
          <td>{e(t.get("vp") or "—")}</td>
          <td>{e(t.get("wave_pos") or "—")}</td>
        </tr>"""

    def tech_block(key, title, subtitle, chart_id):
        t = tech.get(key) or {}
        return f"""
    <div style="border-top:2px solid #f1f5f9;padding-top:20px;margin-bottom:8px;">
      <h3 style="font-size:15px;font-weight:700;color:#1e293b;margin-bottom:4px;">{e(title)}</h3>
      <div style="font-size:12px;color:#64748b;margin-bottom:12px;">{e(subtitle)}</div>
      <div id="{chart_id}" style="width:100%;height:440px;"></div>
    </div>
    <div class="grid-2" style="margin-bottom:24px;">
      <div style="background:#f8fafc;border-radius:10px;padding:16px;">
        <div style="font-size:13px;font-weight:700;color:#6d28d9;margin-bottom:10px;">🌊 波浪理论</div>
        <div style="font-size:12px;line-height:1.9;color:#475569;">{wave_analysis_html(key, t)}</div>
      </div>
      <div style="background:#f8fafc;border-radius:10px;padding:16px;">
        <div style="font-size:13px;font-weight:700;color:#0891b2;margin-bottom:10px;">📈 量价</div>
        <div style="font-size:12px;line-height:1.9;color:#475569;">{t.get("volume") or "—"}</div>
      </div>
    </div>"""

    basis_rows = []
    for b in basis:
        bp = b.get("basis_pct")
        sig = b.get("signal") or ("贴水偏大" if bp is not None and bp <= -1.3 else ("贴水" if bp is not None and bp < 0 else "升水"))
        sb = "stage-decline" if "偏大" in sig else "stage-callback"
        basis_rows.append(
            f"""        <tr>
          <td>{e(b.get("code"))} <span style="color:#94a3b8;font-size:11px;">{e(b.get("name"))}</span></td>
          <td>{fmt_num(b.get("price"), 1)}</td>
          <td class="{pct_cls(b.get("pct"))}">{fmt_pct(b.get("pct"))}</td>
          <td>{fmt_num(b.get("spot"), 2)}</td>
          <td class="{pct_cls(b.get("basis"))}">{fmt_num(b.get("basis"), 1)}</td>
          <td class="{pct_cls(bp)}">{fmt_pct(bp)}</td>
          <td><span class="stage-badge {sb}">{e(sig)}</span></td>
        </tr>"""
        )

    comm_rows = []
    for c in comm:
        comm_rows.append(
            f"""            <tr><td>{e(c.get("name"))}</td><td>{e(c.get("display") or c.get("price"))}</td>
            <td class="{pct_cls(c.get("pct"))}">{fmt_pct(c.get("pct"))}</td><td>{e(c.get("map") or "")}</td></tr>"""
        )

    stage_rows = []
    for s in stages:
        stage_rows.append(
            f"""        <tr>
          <td style="font-weight:600;">{e(s.get("name"))}</td>
          <td><span class="stage-badge {stage_badge(s.get("stage"))}">{e(s.get("stage"))}</span></td>
          <td>{e(s.get("why"))}</td>
        </tr>"""
        )

    header_tag = data.get("header_tag") or slabel
    up = today_b.get("up") or 0
    down = today_b.get("down") or 0
    limit_up = today_b.get("limit_up") or 0
    limit_down = today_b.get("limit_down") or 0

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>市场日记 · {e(date)}</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"></script>
<style>{css}</style>
</head>
<body>
<div class="dashboard">

  <div class="header">
    <div class="header-left">
      <h1>📊 市场日记 · {e(date)} {e(weekday)}</h1>
      <div class="subtitle">趋势投资者每日复盘 · 五步框架</div>
    </div>
    <div class="header-right">
      <div class="score-badge {badge}">{e(header_tag)}</div>
      <div class="data-source">数据来源：{e(sources)} | 收盘数据</div>
    </div>
  </div>

  <div class="alert-banner" style="background: {alert_bg(alert.get("tone"))};">
    <div class="alert-icon">{e(alert.get("icon") or "⚡")}</div>
    <div class="alert-text">
      <strong>{e(alert.get("title") or "核心信号")}</strong>
      <span>{e(alert.get("body") or "")}</span>
    </div>
  </div>

  <div class="card grid-full">
    <div class="card-title">
      <span class="icon">📊</span> 市场概览
      <span class="tag {badge}">{e(slabel)}</span>
    </div>
    <div class="grid-3" style="margin-bottom:16px;">
      {idx_card(sh, "上证指数")}
      {idx_card(cyb, "创业板指")}
      {idx_card(kc, "科创50")}
    </div>
    <div class="grid-3" style="margin-bottom:16px;">
      <div class="metric-card">
        <div class="label">涨跌家数（涨/跌）</div>
        <div style="display:flex; align-items:baseline; justify-content:center; gap:6px; margin-top:4px;">
          <span style="color:#dc2626; font-weight:700; font-size:24px;">{up:,}</span>
          <span style="color:#94a3b8; font-size:16px;">/</span>
          <span style="color:#16a34a; font-weight:700; font-size:24px;">{down:,}</span>
        </div>
        <div class="change {pct_cls((up or 0) - (down or 0))}">涨停 {limit_up} · 跌停 {limit_down} · 涨跌比 {up_down_ratio if up_down_ratio is not None else "—"}</div>
      </div>
      <div class="metric-card">
        <div class="label">全市场成交额</div>
        <div class="value {amount_cls}">{amount_txt}</div>
        <div class="change {amount_cls}">{e(amount_chg)}</div>
      </div>
      <div class="metric-card">
        <div class="label">市场情绪指数</div>
        <div class="value" style="color:#eab308;">{score}</div>
        <div class="sentiment-bar-container">
          <div class="sentiment-bar-marker" style="left:{score}%;"></div>
        </div>
        <div class="sentiment-labels">
          <span>冰点</span><span>偏冷</span><span>中性</span><span>偏暖</span><span>过热</span>
        </div>
        <div class="change" style="color:#eab308; margin-top:4px;">{e(slabel)}{e(score_delta_txt)}</div>
      </div>
    </div>
    <div class="grid-2">
      <div>
        <div style="font-size:13px; font-weight:600; color:#1e293b; margin-bottom:8px;">📈 涨跌家数 &amp; 涨停数（5日趋势）</div>
        <div id="chart-breadth" style="height:220px;"></div>
      </div>
      <div>
        <div style="font-size:13px; font-weight:600; color:#1e293b; margin-bottom:8px;">💰 成交额 &amp; 情绪指数（5日趋势）</div>
        <div id="chart-sentiment" style="height:220px;"></div>
      </div>
    </div>
    <div style="display:flex; gap:16px; flex-wrap:wrap; font-size:11px; color:#64748b; padding-top:10px; border-top:1px solid #f1f5f9; margin-top:8px;">
      <span><span style="display:inline-block;width:10px;height:10px;background:#dc2626;border-radius:2px;margin-right:4px;"></span>上涨家数</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#16a34a;border-radius:2px;margin-right:4px;"></span>下跌家数</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#f97316;border-radius:2px;margin-right:4px;"></span>涨停家数（右轴）</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#7c3aed;border-radius:50%;margin-right:4px;"></span>成交额（右轴·亿）</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#eab308;border-radius:2px;margin-right:4px;"></span>情绪指数（右轴·0-100）</span>
    </div>
  </div>

  <div class="card grid-full">
    <div class="card-title">
      <span class="icon">🌍</span> 宏观流动性
      <span class="tag {badge_class(macro.get("liquidity") or "中性")}">{e(macro.get("liquidity") or "中性")}</span>
    </div>
    <div class="grid-3" style="margin-bottom:16px;">
      {metric_macro("美债10Y", macro.get("us10y"))}
      {metric_macro("中债10Y", macro.get("cn10y"))}
      {metric_macro("中美10Y利差", macro.get("spread"))}
      {metric_macro("美元指数", macro.get("dxy"))}
      {metric_macro("在岸人民币", macro.get("cny"))}
      {metric_macro("DR007", macro.get("dr007"))}
    </div>
    <div style="font-size:12px; color:#64748b; padding-top:8px; border-top:1px solid #f1f5f9;">{macro.get("comment") or ""}</div>
  </div>

  <div class="card grid-full">
    <div class="card-title">
      <span class="icon">💰</span> 资金面
      <span class="tag {badge_class(cap.get("tag") or "中性")}">{e(cap.get("tag") or "资金")}</span>
    </div>
    <div style="font-size:12px;color:#64748b;margin-bottom:6px;">{e(cap.get("legend") or "柱为净流入（亿）；缺北向/融资则不画，避免编造")}</div>
    <div id="chart-capital" class="chart-container-tall"></div>
    <div style="font-size:11px;color:#94a3b8;margin-top:8px;padding-top:8px;border-top:1px solid #f1f5f9;">{e(cap.get("note") or "")}</div>
  </div>

  <div class="card grid-full">
    <div class="card-title"><span class="icon">📈</span> 股指期货基差</div>
    <table>
      <thead><tr><th>合约</th><th>现价</th><th>涨跌</th><th>现货</th><th>基差</th><th>基差率</th><th>信号</th></tr></thead>
      <tbody>
{''.join(basis_rows)}
      </tbody>
    </table>
    <div style="font-size:12px;color:#64748b;margin-top:12px;padding-top:10px;border-top:1px solid #f1f5f9;">{data.get("basis_comment") or ""}</div>
  </div>

  <div class="card grid-full">
    <div class="card-title"><span class="icon">🛢️</span> 大宗商品全景</div>
    <div class="grid-2">
      <div id="chart-commodity" class="chart-container-tall"></div>
      <div style="display:flex;flex-direction:column;justify-content:center;gap:12px;">
        <table>
          <thead><tr><th>商品（主力）</th><th>现价</th><th>涨跌</th><th>映射板块</th></tr></thead>
          <tbody>
{''.join(comm_rows)}
          </tbody>
        </table>
        <div style="font-size:12px;color:#64748b;padding:12px;background:#f8fafc;border-radius:8px;">{data.get("commodity_comment") or ""}</div>
      </div>
    </div>
  </div>

  <div class="card grid-full">
    <div class="card-title"><span class="icon">🇨🇳</span> A股市场结构</div>
    <div class="grid-3" style="margin-bottom:20px;">
      <div class="metric-card" style="border-left:3px solid #94a3b8;">
        <div class="label">上证指数</div>
        <div class="value {pct_cls(sh.get("pct"))}">{fmt_num(sh.get("close"))}</div>
        <div class="change {pct_cls(sh.get("pct"))}">{fmt_pct(sh.get("pct"))}</div>
      </div>
      <div class="metric-card" style="border-left:3px solid #dc2626;">
        <div class="label">深证成指</div>
        <div class="value {pct_cls(sz.get("pct"))}">{fmt_num(sz.get("close"))}</div>
        <div class="change {pct_cls(sz.get("pct"))}">{fmt_pct(sz.get("pct"))}</div>
      </div>
      <div class="metric-card" style="border-left:3px solid #dc2626;">
        <div class="label">创业板指</div>
        <div class="value {pct_cls(cyb.get("pct"))}">{fmt_num(cyb.get("close"))}</div>
        <div class="change {pct_cls(cyb.get("pct"))}">{fmt_pct(cyb.get("pct"))}</div>
      </div>
    </div>
    <div style="font-size:12px;color:#64748b;margin-bottom:16px;">{data.get("structure_note") or ""}</div>
    <div class="grid-2">
      <div>
        <div style="font-size:13px;font-weight:600;color:#dc2626;margin-bottom:8px;">大单净流入 TOP 10</div>
        <div id="chart-inflow" style="width:100%;height:400px;"></div>
      </div>
      <div>
        <div style="font-size:13px;font-weight:600;color:#16a34a;margin-bottom:8px;">大单净流出 TOP 10</div>
        <div id="chart-outflow" style="width:100%;height:400px;"></div>
      </div>
    </div>
  </div>

  <div class="card grid-full">
    <div class="card-title"><span class="icon">🎯</span> 个股主力资金流向 TOP 10</div>
    <div class="grid-2">
      <div>
        <div style="font-size:13px;font-weight:600;color:#dc2626;margin-bottom:8px;">主力净流入 TOP 10</div>
        <div id="chart-stock-inflow" style="width:100%;height:420px;"></div>
      </div>
      <div>
        <div style="font-size:13px;font-weight:600;color:#16a34a;margin-bottom:8px;">主力净流出 TOP 10</div>
        <div id="chart-stock-outflow" style="width:100%;height:420px;"></div>
      </div>
    </div>
    <div style="font-size:12px;color:#64748b;margin-top:12px;padding:10px 14px;background:#f8fafc;border-radius:8px;border-left:3px solid #dc2626;">{data.get("stock_comment") or ""}</div>
  </div>

  <div class="card grid-full">
    <div class="card-title"><span class="icon">🔄</span> 板块趋势阶段判断</div>
    <table>
      <thead><tr><th>板块</th><th>阶段</th><th>依据</th></tr></thead>
      <tbody>
{''.join(stage_rows)}
      </tbody>
    </table>
  </div>

  <div class="card grid-full">
    <div class="card-title">
      <span class="icon">📊</span> 技术分析 · 波浪 &amp; 量价
      <span class="tag" style="background:#ede9fe;color:#6d28d9;">三大指数 · 60日</span>
    </div>
    <div style="font-size:12px;color:#64748b;margin-bottom:16px;">日K 真实开盘价 · MA5/MA10/MA20 由脚本计算</div>
    <table style="margin-bottom:24px;">
      <thead>
        <tr style="background:#f8fafc;">
          <th>指数</th><th>收盘</th><th>MA5</th><th>MA10</th><th>MA20</th><th>MA60</th><th>均线</th><th>5日</th><th>20日</th><th>量价</th><th>波浪</th>
        </tr>
      </thead>
      <tbody>
        {tech_cell("sh", "上证指数", sh.get("close"))}
        {tech_cell("cyb", "创业板指", cyb.get("close"))}
        {tech_cell("kc", "科创50", kc.get("close"))}
      </tbody>
    </table>
    {tech_block("sh", "上证指数 (SH000001)", (tech.get("sh") or {}).get("subtitle") or "", "chart-sh")}
    {tech_block("cyb", "创业板指 (SZ399006)", (tech.get("cyb") or {}).get("subtitle") or "", "chart-cyb")}
    {tech_block("kc", "科创50 (SH000688)", (tech.get("kc") or {}).get("subtitle") or "", "chart-kc50")}
    <div style="background:linear-gradient(135deg,#1e293b 0%,#334155 100%);color:#fff;border-radius:12px;padding:18px 22px;margin-top:8px;">
      <div style="font-size:14px;font-weight:700;margin-bottom:12px;">📋 技术面综合研判</div>
      <div style="font-size:13px;line-height:1.7;">{(tech.get("summary") or "")}</div>
    </div>
  </div>

  <div class="card grid-full">
    <div class="card-title"><span class="icon">📅</span> 未来7天事件</div>
    <div class="grid-2">
      <div>
        <div style="font-size:13px;font-weight:600;color:#1e293b;margin-bottom:10px;">宏观经济</div>
        {event_items(events.get("macro"), "cn")}
      </div>
      <div>
        <div style="font-size:13px;font-weight:600;color:#1e293b;margin-bottom:10px;">行业 / 风险</div>
        {event_items(events.get("industry"), "industry")}
        <div style="margin-top:16px;padding:14px;background:#fffbeb;border-radius:8px;border-left:3px solid #f59e0b;">
          <div style="font-size:12px;font-weight:700;color:#d97706;margin-bottom:6px;">📌 重点关注</div>
          <div style="font-size:12px;color:#92400e;line-height:1.8;">{focus_html}</div>
        </div>
      </div>
    </div>
  </div>

  <div class="summary-card">
    <h2>🔔 今日变化（vs {e(vs.get("prev_date") or "前一交易日")}）</h2>
    <table class="vs-table" style="margin-bottom:20px;">
      <thead>
        <tr style="border-bottom:1px solid rgba(255,255,255,0.15);">
          <th style="color:#94a3b8;">维度</th>
          <th style="color:#94a3b8;">{e(vs.get("prev_date") or "前日")}</th>
          <th style="color:#94a3b8;text-align:center;">→</th>
          <th style="color:#94a3b8;">{e(date[5:].replace("-", "/"))}</th>
          <th style="color:#94a3b8;">变化</th>
        </tr>
      </thead>
      <tbody>
{''.join(vs_rows)}
      </tbody>
    </table>
{''.join(vs_points)}
  </div>

  <div class="disclaimer">
    ⚠️ 行情价格为收盘数据；资金流为收盘口径统计。以上整理仅供参考，不构成投资建议。投资有风险，决策需谨慎。
  </div>
</div>

<script>
var sh_dates = {J(kl["sh"]["dates"])};
var sh_candles = {J(kl["sh"]["candles"])};
var sh_ma5 = {J(kl["sh"]["ma5"])};
var sh_ma10 = {J(kl["sh"]["ma10"])};
var sh_vols = {J(kl["sh"]["vols"])};
var cyb_dates = {J(kl["cyb"]["dates"])};
var cyb_candles = {J(kl["cyb"]["candles"])};
var cyb_ma5 = {J(kl["cyb"]["ma5"])};
var cyb_ma10 = {J(kl["cyb"]["ma10"])};
var cyb_vols = {J(kl["cyb"]["vols"])};
var kc_dates = {J(kl["kc"]["dates"])};
var kc_candles = {J(kl["kc"]["candles"])};
var kc_ma5 = {J(kl["kc"]["ma5"])};
var kc_ma10 = {J(kl["kc"]["ma10"])};
var kc_vols = {J(kl["kc"]["vols"])};
var sh_ma20 = {J(kl["sh"]["ma20"])};
var cyb_ma20 = {J(kl["cyb"]["ma20"])};
var kc_ma20 = {J(kl["kc"]["ma20"])};

const chartBreadth = echarts.init(document.getElementById('chart-breadth'));
chartBreadth.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'cross' }} }},
  grid: {{ left: '8%', right: '12%', bottom: '8%', top: '15%' }},
  xAxis: {{ type: 'category', data: {J([x["date"][5:].replace("-", "/") if len(x.get("date",""))>=10 else x.get("date") for x in b5])}, axisLabel: {{ fontSize: 12, color: '#1e293b', fontWeight: 600 }} }},
  yAxis: [{{ type: 'value', name: '家数' }}, {{ type: 'value', name: '涨停' }}],
  series: [
    {{ name: '上涨家数', type: 'bar', stack: 'breadth', data: {J([x["up"] for x in b5])}, itemStyle: {{ color: '#dc2626' }}, barWidth: '40%' }},
    {{ name: '下跌家数', type: 'bar', stack: 'breadth', data: {J([x["down"] for x in b5])}, itemStyle: {{ color: '#16a34a' }} }},
    {{ name: '涨停家数', type: 'line', yAxisIndex: 1, data: {J([x.get("limit_up") or 0 for x in b5])}, itemStyle: {{ color: '#f97316' }}, smooth: true }}
  ]
}});

const chartSentiment = echarts.init(document.getElementById('chart-sentiment'));
chartSentiment.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'cross' }} }},
  grid: {{ left: '10%', right: '12%', bottom: '8%', top: '15%' }},
  xAxis: {{ type: 'category', data: {J([x["date"][5:].replace("-", "/") if len(x.get("date",""))>=10 else x.get("date") for x in b5])}, axisLabel: {{ fontSize: 12, color: '#1e293b', fontWeight: 600 }} }},
  yAxis: [
    {{ type: 'value', name: '成交额(亿)', min: 18000, max: 28000 }},
    {{ type: 'value', name: '情绪指数', min: 0, max: 100, splitLine: {{ show: false }} }}
  ],
  series: [
    {{ name: '成交额', type: 'bar', data: {J([round(x["amount"]) for x in b5])}, itemStyle: {{ color: '#7c3aed', borderRadius: [4,4,0,0] }}, barWidth: '35%' }},
    {{ name: '情绪指数', type: 'line', yAxisIndex: 1, data: {J([x["sentiment"] for x in b5])}, itemStyle: {{ color: '#eab308' }}, lineStyle: {{ width: 3 }}, smooth: true,
      markLine: {{ silent: true, symbol: 'none', lineStyle: {{ type: 'dashed', color: '#94a3b8' }}, data: [{{ yAxis: 50, label: {{ formatter: '中性线', color: '#94a3b8', fontSize: 10 }} }}] }} }}
  ]
}});

const chartCapital = echarts.init(document.getElementById('chart-capital'));
chartCapital.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'cross' }} }},
  grid: {{ left: '8%', right: '8%', bottom: '8%', top: '8%' }},
  xAxis: {{ type: 'category', data: {J(cap_dates)}, axisLabel: {{ fontSize: 12, color: '#1e293b', fontWeight: 600 }} }},
  yAxis: {yaxis_js},
  series: [
    {capital_series_js}
  ]
}});

const chartCommodity = echarts.init(document.getElementById('chart-commodity'));
chartCommodity.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'shadow' }} }},
  grid: {{ left: '18%', right: '10%', bottom: '5%', top: '5%' }},
  xAxis: {{ type: 'value', name: '涨跌幅%', axisLabel: {{ formatter: '{{value}}%' }} }},
  yAxis: {{ type: 'category', data: {J(comm_names)} }},
  series: [{{ type: 'bar', data: {J(comm_vals)}, label: {{ show: true, position: 'right', formatter: '{{c}}%' }}, barWidth: '55%' }}]
}});

const chartInflow = echarts.init(document.getElementById('chart-inflow'));
chartInflow.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'shadow' }} }},
  grid: {{ left: '24%', right: '14%', bottom: '3%', top: '3%' }},
  xAxis: {{ type: 'value', name: '亿元' }},
  yAxis: {{type:'category',data: {J(top_names(sec_in))},}},
  series: [{{type:'bar',data: {J(top_vals(sec_in))},
    itemStyle: {{ color: '#dc2626', borderRadius: [0,4,4,0] }},
    label: {{ show: true, position: 'right', formatter: '+{{c}}亿', fontSize: 11, fontWeight: 600, color: '#dc2626' }}
  }}]
}});
const chartOutflow = echarts.init(document.getElementById('chart-outflow'));
chartOutflow.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'shadow' }} }},
  grid: {{ left: '24%', right: '14%', bottom: '3%', top: '3%' }},
  xAxis: {{ type: 'value', name: '亿元' }},
  yAxis: {{type:'category',data: {J(top_names(sec_out))},}},
  series: [{{type:'bar',data: {J(top_vals(sec_out))},
    itemStyle: {{ color: '#16a34a', borderRadius: [0,4,4,0] }},
    label: {{ show: true, position: 'right', formatter: '-{{c}}亿', fontSize: 11, fontWeight: 600, color: '#16a34a' }}
  }}]
}});
const chartStockInflow = echarts.init(document.getElementById('chart-stock-inflow'));
chartStockInflow.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'shadow' }} }},
  grid: {{ left: '24%', right: '14%', bottom: '3%', top: '3%' }},
  xAxis: {{ type: 'value', name: '亿元' }},
  yAxis: {{type:'category',data: {J(top_names(stk_in))},}},
  series: [{{type:'bar',data: {J(top_vals(stk_in))},
    itemStyle: {{ color: '#dc2626', borderRadius: [0,4,4,0] }},
    label: {{ show: true, position: 'right', formatter: '+{{c}}亿', fontSize: 11, fontWeight: 600, color: '#dc2626' }}
  }}]
}});
const chartStockOutflow = echarts.init(document.getElementById('chart-stock-outflow'));
chartStockOutflow.setOption({{
  tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'shadow' }} }},
  grid: {{ left: '24%', right: '14%', bottom: '3%', top: '3%' }},
  xAxis: {{ type: 'value', name: '亿元' }},
  yAxis: {{type:'category',data: {J(top_names(stk_out))},}},
  series: [{{type:'bar',data: {J(top_vals(stk_out))},
    itemStyle: {{ color: '#16a34a', borderRadius: [0,4,4,0] }},
    label: {{ show: true, position: 'right', formatter: '-{{c}}亿', fontSize: 11, fontWeight: 600, color: '#16a34a' }}
  }}]
}});

function makeKLineOption(dates, candles, ma5, ma10, ma20, vols, name) {{
  return {{
    tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'cross' }} }},
    legend: {{ data: ['MA5','MA10','MA20'], top: 0, right: 10, textStyle: {{ fontSize: 11 }} }},
    grid: [
      {{ left: '8%', right: '3%', top: '12%', height: '58%' }},
      {{ left: '8%', right: '3%', top: '76%', height: '18%' }}
    ],
    xAxis: [
      {{ type: 'category', data: dates, scale: true, boundaryGap: false, axisLine: {{ onZero: false }}, splitLine: {{ show: false }}, axisLabel: {{ fontSize: 10, color: '#64748b' }} }},
      {{ type: 'category', gridIndex: 1, data: dates, axisLabel: {{ show: false }} }}
    ],
    yAxis: [
      {{ scale: true, splitLine: {{ lineStyle: {{ color: '#f1f5f9' }} }}, axisLabel: {{ fontSize: 10, color: '#64748b' }} }},
      {{ gridIndex: 1, splitNumber: 2, axisLabel: {{ show: false }}, splitLine: {{ show: false }} }}
    ],
    series: [
      {{ name: 'K线', type: 'candlestick', data: candles, itemStyle: {{ color: '#dc2626', color0: '#16a34a', borderColor: '#dc2626', borderColor0: '#16a34a' }} }},
      {{ name: 'MA5', type: 'line', data: ma5, smooth: true, symbol: 'none', lineStyle: {{ width: 1.5, color: '#f59e0b' }} }},
      {{ name: 'MA10', type: 'line', data: ma10, smooth: true, symbol: 'none', lineStyle: {{ width: 1.5, color: '#3b82f6' }} }},
      {{ name: 'MA20', type: 'line', data: ma20, smooth: true, symbol: 'none', lineStyle: {{ width: 1.5, color: '#8b5cf6' }} }},
      {{ name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: vols.map(function(v, i) {{
          var isUp = candles[i][1] >= candles[i][0];
          return {{ value: v, itemStyle: {{ color: isUp ? '#fca5a5' : '#86efac' }} }};
        }}) }}
    ]
  }};
}}
var chartSH = echarts.init(document.getElementById('chart-sh'));
chartSH.setOption(makeKLineOption(sh_dates, sh_candles, sh_ma5, sh_ma10, sh_ma20, sh_vols, '上证指数'));
var chartCYB = echarts.init(document.getElementById('chart-cyb'));
chartCYB.setOption(makeKLineOption(cyb_dates, cyb_candles, cyb_ma5, cyb_ma10, cyb_ma20, cyb_vols, '创业板指'));
var chartKC50 = echarts.init(document.getElementById('chart-kc50'));
chartKC50.setOption(makeKLineOption(kc_dates, kc_candles, kc_ma5, kc_ma10, kc_ma20, kc_vols, '科创50'));
window.addEventListener('resize', function() {{
  [chartBreadth, chartSentiment, chartCapital, chartCommodity, chartInflow, chartOutflow, chartStockInflow, chartStockOutflow, chartSH, chartCYB, chartKC50].forEach(function(c) {{ c.resize(); }});
}});
</script>
</body>
</html>
"""
    return html


def main():
    ap = argparse.ArgumentParser(description="从 JSON 生成 A 股市场日记 HTML")
    ap.add_argument("--data", required=True, help="日报 JSON 路径")
    ap.add_argument("--out", help="输出 HTML，默认 ~/Documents/a-share-market-diary/市场日记_DATE.html")
    ap.add_argument("--validate", action="store_true", help="生成后跑 report_validate.py")
    ap.add_argument("--open", action="store_true", dest="open_browser", help="用系统浏览器打开")
    args = ap.parse_args()

    data = load_data(args.data)
    date = data["date"]
    out = Path(args.out).expanduser() if args.out else DEFAULT_OUT_DIR / f"市场日记_{date}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    html = render(data)
    out.write_text(html, encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size} bytes)")

    if args.validate:
        validator = SKILL / "scripts" / "report_validate.py"
        r = subprocess.run([sys.executable, str(validator), str(out)])
        if r.returncode != 0:
            sys.exit(r.returncode)
    if args.open_browser:
        subprocess.run(["open", str(out)], check=False)


if __name__ == "__main__":
    main()
