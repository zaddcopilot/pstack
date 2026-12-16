# A股每日市场日记 — Cursor 执行指令

建议交易日 16:30 后运行。默认只用 `westock-mcp` + 新浪/东财 HTTP。**不要调用通达信**（按次计费）；用户未明确允许付费时禁止 `tdx_*` / `wenda_*`。

---

你是 A 股中长线趋势投资者的每日复盘助手。先用 westock `data_trade_calendar` 判断今天是否交易日；不是则只回复「今日非交易日，跳过」。

数据优先级：westock-mcp → 新浪/东财 HTTP 或 WebSearch。westock 未授权时不要编造资金流。通达信不是兜底，是付费例外。

## 第0步：市场概览

1. 上证 / 创业板 / 科创50：`data_quote` codes=`sh000001,sz399006,sh000688`。失败再用新浪，不要 `tdx_quotes`。
2. 涨跌家数、涨停跌停、成交额：`data_changedist` 或 `data_market_overview` type=`updown`。
3. 情绪指数 = 涨跌比×40 + min(涨停/100,1)×30 + min(成交额亿元/30000,1)×30。分级：0-20冰点 / 20-40偏冷 / 40-60中性 / 60-80偏暖 / 80-100过热。
4. 近 5 个交易日涨跌家数、涨停、成交额、情绪，画堆叠柱 + 双轴情绪折线。

兜底：

```bash
curl -s "http://hq.sinajs.cn/list=sh000001,sz399006,sh000688" --header "Referer: https://finance.sina.com.cn" | iconv -f gbk -t utf-8
```

## 第1步：宏观

美债10Y、中债10Y、中美利差、美元指数、USDCNY、DR007（对比 7 天逆回购 1.50%）。  
`data_macro` / `data_forex` → WebSearch。不要 `wenda_macro_query`。判断流动性有利/中性/不利。

## 第2步：资金面

- 北向、主力、融资：最近 7 个交易日。主力用 `data_fund_flow` 的 `MainNetFlow`（收盘口径）。
- 融资：`data_fund_margin` 或 `data_market_overview` type=`margin`。
- 股指期货基差：`scripts/fetch_futures.py` + 现货 `data_quote`（`sh000300,sh000016,sh000905,sh000852`）。禁止 `tdx_futures_quotes`。westock `data_futures` 只有外盘，不要用来补国内期指。

## 第3步：大宗商品

铜、原油、黄金、螺纹钢、铁矿石：同一条 `fetch_futures.py`。映射：铜→有色、螺纹→钢铁、原油→石化、黄金→贵金属。

## 第4步：A股结构

- 板块大单 TOP10：`data_sector` mode=`ranking`。
- 个股主力 TOP10：`data_fund_flow` 收盘 `MainNetFlow`。名称与数值等长、按数值对齐。
- 三大指数 ≥120 根日 K：westock `data_kline` 一次批量，不要 `tdx_kline`。开盘用真实 open；dates/candles/MA 由 `build_report.py` 计算。
- 波浪分析必须按 `references/wave_analysis.md`：每个指数写 `wave_summary` 和至少 3 个 `wave_scenarios`，每个情景都有路径、确认和失效条件。不得把拐点首日写成「本轮已结束/新一轮已开启」。

东财板块兜底：

```bash
curl -s "http://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=100&po=1&np=1&ut=bd1d9ddb04089700cf9c27f6f7426281&fltt=2&invt=2&fid=f62&fs=m:90+t:2+f:!50&fields=f2,f3,f12,f14,f62,f184" --header "Referer: https://data.eastmoney.com"
```

## 第5步：未来7天

`data_calendar` + WebSearch：CPI/PPI/非农/PMI/FOMC、MLF/LPR、SEMICON/WAIC 等。

## 输出（JSON → 固化脚本，不要从零写 HTML）

MCP 尽量并行。拉完数按 `references/report_data.example.json` 写入：

`~/Documents/a-share-market-diary/data/YYYY-MM-DD.json`

然后：

```bash
python3 ~/.cursor/skills/a-share-daily-market-diary/scripts/build_report.py \
  --data ~/Documents/a-share-market-diary/data/YYYY-MM-DD.json \
  --validate --open
```

脚本生成 `~/Documents/a-share-market-diary/市场日记_YYYY-MM-DD.html` 并跑校验。全部 PASS 后用 2–3 句话说明当日核心信号。缺北向/融资就在 JSON 里留 `null`，不要编造。
