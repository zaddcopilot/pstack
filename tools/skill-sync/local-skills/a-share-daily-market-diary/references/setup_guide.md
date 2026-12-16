# 本机安装说明（Cursor / macOS）

原包在 `~/Downloads/a-share-daily-market-diary/`，未改动。本目录是适配本机的副本。

## 已就绪

- Skill：`~/.cursor/skills/a-share-daily-market-diary/`
- 报告目录：`~/Documents/a-share-market-diary/`
- Python 3.11、Homebrew Node
- 通达信 MCP（`tdx-finance`，Bearer）
- 腾讯自选股 MCP 地址已写入 `~/.cursor/mcp.json`

## 腾讯自选股还要授权一次

WorkBuddy 里点「westock-mcp」其实连的是：

```text
https://stockbuddy.qq.com/cgi/cgi-bin/openai/mcp/mcp
```

这是腾讯自选股自己的远程 MCP，和通达信 `txmcp.tdx.com.cn` 同一类。WorkBuddy 只做了连接器 + QQ OAuth，没有再包一层私有中转。

Cursor 里同样要授权：

1. Settings → Tools & MCP
2. 找到 `westock-mcp`，点 Connect / 登录 QQ
3. 变绿后再生成市场日记

自选股、股价提醒、模拟交易必须授权后才可用。只做公开行情/资金流，未授权时用东财/新浪/WebSearch 兜底，并写明来源。

## 使用

对新开的 Cursor 对话说：「帮我做今天的 A 股复盘」或「生成市场日记」。

校验：

```bash
python3 ~/.cursor/skills/a-share-daily-market-diary/scripts/report_validate.py \
  ~/Documents/a-share-market-diary/市场日记_YYYY-MM-DD.html
```
