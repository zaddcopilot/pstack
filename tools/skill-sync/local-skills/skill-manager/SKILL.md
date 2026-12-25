---
name: skill-manager
description: 用本机 skillctl 安装、更新、卸载、检查和修复跨 Antigravity、Codex、Claude Code、Cursor 共享的 Agent Skills。适用于 pstack 相对路径、失效链接和版本管理。普通技能调用无需加载。
---

# 管理共享技能

用 `~/.local/bin/skillctl`。先查 `list` 和 `doctor`。以 `~/.local/share/skillctl/registry.json` 为管理清单。实体放在 `~/.gemini/config/skills/<name>`，其他三个入口用相对软链接。保持同包各技能在同一层，保留上游调用策略。

用户要求更改时，先给目标命令加 `--dry-run`，核对来源、范围、同名冲突和本地改动。在用户授权范围内执行相同命令去掉预览参数，再运行 `doctor`。只检查时不改动。安装第三方技能前检查其来源及内容。需要在界面中验证时区分文件可读、客户端发现与模型自动调用。

- 从 GitHub 安装用 `skillctl install owner/repo --skill name`，可重复指定 `--skill`，整包用 `--all`。可指定 `--ref` 固定到某个分支、标签或提交。也支持本地目录。
- 更新已管理的技能用 `skillctl update pstack`、`skillctl update owner/repo` 或 `skillctl update --all`。只更新清单内的技能。指定版本会保持固定，直到重新指定来源版本。
- 修复链接用 `skillctl repair`。若旧安装器把 pstack 新增技能写到 .agents，检查原安装记录后用 `skillctl adopt backnotprop/pstack`。不要对同一批技能交替使用不同安装器更新。旧安装器的锁文件只用作导入依据。
- 卸载单个受管技能用 `skillctl remove name`。撤销最近一次变更用 `skillctl rollback`。再次回滚会重做上一步。备份在 `~/.local/share/skillctl/backups`。
- 遇到内容冲突时报告实际路径和差异，保留双方内容。遇到系统目录权限限制时使用客户端正常审批机制。不要把 Gemini 入口反向链接到受限目录。
