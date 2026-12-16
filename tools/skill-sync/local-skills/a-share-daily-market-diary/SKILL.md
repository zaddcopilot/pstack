---
name: a-share-daily-market-diary
description: A股收盘后生成每日市场复盘 HTML 报告（ECharts 仪表盘）。用户说每日复盘、市场日记、A股复盘、收盘总结，或要求生成市场日记时使用。覆盖市场概览/宏观流动性/资金面/股指期货基差/大宗商品/A股结构/波浪技术分析/未来7天事件。交付前必须跑 scripts/report_validate.py 且全部 PASS。
---

# A股每日市场日记（Cursor / macOS）

本机适配版。原 WorkBuddy 包未改动，仍在 `~/Downloads/a-share-daily-market-diary/`。

生成自包含 HTML 复盘报告（浅色主题、ECharts、红涨绿跌），面向中长线趋势投资者。生成后必须运行校验脚本，全部 PASS 才可交付。

## 本机环境

| 项 | 路径 / 命令 |
|----|-------------|
| Skill | `~/.cursor/skills/a-share-daily-market-diary/` |
| 报告输出 | `~/Documents/a-share-market-diary/市场日记_YYYY-MM-DD.html` |
| Python | `python3`（3.11） |
| Node | `node`（Homebrew，`/opt/homebrew/bin/node`） |
| 通达信 MCP | Cursor 里的 `tdx-finance` → `https://txmcp.tdx.com.cn:3001/txmcp` |
| 腾讯自选股 MCP | Cursor 里的 `westock-mcp` → `https://stockbuddy.qq.com/cgi/cgi-bin/openai/mcp/mcp`（需 QQ OAuth，Settings → Tools & MCP 点 Connect） |

WorkBuddy 的 `westock-mcp` / `tdx-connector` 只是连接器壳，背后就是上面两个远程服务。通达信用 Bearer；腾讯自选股用 OAuth，Cursor 里也要授权一次，不是 WorkBuddy 专属。

## 数据源优先级（通达信默认 0 次）

通达信官方 MCP **按次计费**。本报告要的效果（收盘价、基差、商品涨跌、日 K、宏观点位）**不必打通达信**。

1. **westock-mcp**：指数快照、涨跌分布、资金流、板块、宏观、日历、日 K
2. **新浪 / 东财 HTTP**：股指期货 + 国内商品（westock `data_futures` 只有外盘，补不了 IF/铜/油）
3. **WebSearch**：宏观日历兜底
4. **tdx-finance**：仅当上面都失败、且用户明确允许付费时，才调用；禁止探路、禁止读 schema 练手

westock 未授权时：不要假装有资金流数据；用东财/新浪/WebSearch，并在报告里标注来源。

### westock 本报告常用工具

| 用途 | 工具 | 要点 |
|------|------|------|
| 三大指数快照 | `data_quote` | `codes: "sh000001,sz399006,sh000688"` |
| 涨跌家数/涨停跌停/成交额 | `data_changedist` | type 默认 0（沪深 A 股） |
| 市场总览 | `data_market_overview` | type=`updown` / `margin` / `all` |
| 个股/板块资金流 | `data_fund_flow` | 看 `MainNetFlow`；收盘口径，禁盘中快照 |
| 北向持仓 | `data_north_holding` | |
| 融资融券 | `data_fund_margin` | |
| 板块资金/排行 | `data_sector` | mode=`ranking`，东财/申万二级优先 |
| 期货 | `data_futures` | **只有外盘**（COMEX/LME/CME）。国内 IF/铜/油不要走这里 |
| 宏观 | `data_macro` | 美债/中债/美元/汇率/DR007 |
| 外汇 | `data_forex` | `fxDINIW,fxUSDCNY` |
| 财经日历 | `data_calendar` | 未来 7 天事件 |
| 交易日判断 | `data_trade_calendar` | 非交易日直接回复「今日非交易日，跳过」 |
| K 线 | `data_kline` | `codes=sh000001,sz399006,sh000688` 一次批量，period=`day`，limit≥120 |

代码格式：`sh600519` / `sz000001` / `hk00700`。返回 `{ ok, data, message }`，`ok: false` 时原样转述，禁止编造。

### 国内期货（不要打通达信）

上次 8/14 报告里，通达信实际只贡献了 **IF/IH/IC/IM 基差** 和 **铜/油/金/螺纹/铁矿**。这两块用新浪一条请求即可，数字与通达信主力一致（IF0=4620.4 等）。

```bash
python3 ~/.cursor/skills/a-share-daily-market-diary/scripts/fetch_futures.py \
  --spots 4665.88,2916.13,7990.33,7769.82
```

`--spots` 来自 westock `data_quote`：`sh000300,sh000016,sh000905,sh000852`。  
`wenda_macro_query` 噪声大，宏观只用 westock `data_macro` / `data_forex`。  
21:00 后商品连续合约可能已是夜盘：看返回的 `quote_date`，标「含夜盘」，仍不要为此去打通达信。

## 生成方式（不要从零写 HTML）

慢的主因是每次重写整页 HTML + 串行 MCP。固化脚本后，agent 只填数据与点评。

1. **并行拉数**（先读过的 MCP schema 不要再读）。
2. 按 `references/report_data.example.json` 写：
   `~/Documents/a-share-market-diary/data/YYYY-MM-DD.json`
3. 渲染 + 校验 + 打开：

```bash
python3 ~/.cursor/skills/a-share-daily-market-diary/scripts/build_report.py \
  --data ~/Documents/a-share-market-diary/data/YYYY-MM-DD.json \
  --validate --open
```

脚本负责：版式/CSS/ECharts、情绪公式、MA5/10/20、TOP10 升序（最大在顶）、K 线 OHLC 打包、校验器要求的 JS 字面量。北向/融资不是恰好 7 个数就省略，禁止编造。

agent 仍要写：指数与资金数字、宏观取值、板块/个股 TOP10、商品与基差、警示标题与各段点评、未来 7 天事件。不是「只改日期」。

## 工作流（五步拉数）

非交易日：只回复「今日非交易日，跳过」。拉完数写入上面的 JSON，不要手写 HTML。

### 第0步 市场概览

- 三大指数：westock `data_quote`；失败再用新浪 `hq.sinajs.cn`。不要 `tdx_quotes`。
- 涨跌家数/涨停/跌停/成交额：westock `data_changedist` 或 `data_market_overview`。
- 情绪指数（0–100）：涨跌比×40 + min(涨停/100,1)×30 + min(成交额亿元/30000,1)×30；分级 冰点/偏冷/中性/偏暖/过热。
- 5 日趋势：涨跌家数堆叠柱 + 情绪折线（双轴），图例放图正下方。

### 第1步 宏观扫描

- 美债10Y / 中债10Y / 中美利差 / 美元指数 / 人民币汇率 / DR007。
- westock `data_macro` / `data_forex`，失败再用 WebSearch。不要 `wenda_macro_query`。
- 判断流动性：有利 / 中性 / 不利。

### 第2步 资金面

- 北向 / 主力 / 融资余额：最近 7 个交易日，画双轴趋势图。
- 主力用 `data_fund_flow` 的 `MainNetFlow`（收盘口径）。
- 股指期货基差：`scripts/fetch_futures.py`（新浪 `nf_IF0` 等）+ 现货 `data_quote`。禁止 `tdx_futures_quotes`。

### 第3步 大宗商品

- 铜 / 原油 / 黄金 / 螺纹钢 / 铁矿石：同一条 `fetch_futures.py`，不要 westock `data_futures`（外盘），不要通达信。
- 映射：铜→有色、螺纹→钢铁、原油→石化、黄金→贵金属。

### 第4步 A股市场结构

- 板块大单 TOP10：westock `data_sector` ranking，或东财 clist。
- 个股主力净流入/流出 TOP10：`data_fund_flow` 收盘 `MainNetFlow`，禁止盘中快照。
- 三大指数 40+ 日 K：westock `data_kline` 一次批量（不要 `tdx_kline`）→ 脚本算 MA。开盘必须用真实 open，禁昨收替代。

#### 波浪技术分析（强制多情景）

生成技术分析前必须读 [references/wave_analysis.md](references/wave_analysis.md)。每个指数都要输出「当前已知事实 + 候选计数 + 至少 3 种后续情景 + 各自确认/失效条件」。

- 未经价格和子浪确认，不得写「本轮已结束」「新一轮已开启」或只给单一主路径。
- 三类基础情景为：原结构延续、拐点成立并启动新结构、复杂调整/替代计数；可按当日结构改名，但不能省略替代路径。
- 「突破/跌破」先只确认价格事实；除非子浪与浪级也成立，不得说它唯一确认了第5浪、C浪或3浪。
- 全程统一使用盘中高低点或收盘线，不得混用；如用普通推动浪，必须检查1/4浪重叠、2浪越起点、3浪最短等硬规则。
- JSON 使用 `wave_summary` 和 `wave_scenarios`；`wave_scenarios` 每项必须包含 `name` / `path` / `confirm` / `invalid`。`wave_pos` 用「待确认」或「××候选」，不把候选写成事实。

### 第5步 未来7天事件

- westock `data_calendar` + WebSearch：中美宏观、央行操作、行业展会。

## 自动校验（强制）

```bash
python3 ~/.cursor/skills/a-share-daily-market-diary/scripts/report_validate.py ~/Documents/a-share-market-diary/市场日记_YYYY-MM-DD.html
```

出现 FAIL 必须改数据后重跑，全部 PASS 才交付。不要用原包里写死 Windows `node.exe` 的脚本。

## 输出规范

- 自包含 HTML，ECharts CDN：`https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js`
- 颜色：红 `#dc2626`=上涨/流入；绿 `#16a34a`=下跌/流出；紫 `#7c3aed`=融资/成交额；情绪 `#d97706`
- 模块顺序：警示横幅 → 市场概览 → 宏观流动性 → 资金面(7天) → 股指基差 → 大宗商品 → A股结构(TOP10) → 技术分析 → 未来7天 → 今日变化 → 免责声明
- 图例放各图正下方；成交额柱内不放数字
- 页脚：「行情价格为收盘数据；资金流为收盘口径统计」
- 结构/样式参考 `assets/市场日记_template.html`
- 用系统默认浏览器打开报告，不要调用 WorkBuddy 的 `present_files`

## Resources

- `scripts/build_report.py` — JSON → HTML（`--validate --open`）
- `scripts/fetch_futures.py` — 新浪股指/商品期货（替代通达信）
- `scripts/report_validate.py` — 本机校验器（PATH 上的 `node` + `python3`）
- `references/report_data.example.json` — 日报 JSON 样例（8/14）
- `assets/市场日记_template.html` — 样式基准
- `references/automation_prompt.md` — 完整执行指令
- `references/setup_guide.md` — 本机安装说明
