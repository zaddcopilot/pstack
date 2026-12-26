# skill-sync

以 Antigravity（`~/.gemini/config/skills`）作为唯一实体来源（SSOT），通过**相对软链接**一键同步多个 Harness（Codex / DeepSeek、Claude Code、Cursor），并支持跨电脑快速部署。

## 核心设计

1. **多 Harness 适配（Antigravity SSOT + 其他端相对软链接）**：
   - `~/.gemini/config/skills/` 保留唯一一份**实体目录**，避免 Antigravity 调用带 `disable-model-invocation: true` 的 skill 时因软链接越过保护边界被拦截。
   - Codex / DeepSeek（`~/.agents/skills`）、Claude Code（`~/.claude/skills`）、Cursor（`~/.cursor/skills`）统一通过 `mode: symlink` 创建指向 `~/.gemini/config/skills/<name>` 的**相对软链接**（例如 `../../.gemini/config/skills/<name>`），不重复占磁盘、天然与 `skillctl` 结构兼容。
   - 若通过 `npx skills add` 安装后在 `~/.gemini/config/skills/` 产生了指向 `~/.agents/skills/` 的软链接，执行 `skill-sync sync` 时会自动将其**转为实体目录**放进 `~/.gemini/config/skills/`，再把 `~/.agents/skills/` 中对应的旧目录替换为反向相对软链接。
2. **跨电脑同步（混合模式）**：
   - **外部 repo 的 skill**（含本仓库 `pstack` 中你实际选装的几个）：通过读取 `~/.agents/.skill-lock.json` 自动采集「来源仓库 + 精确选中的 skill 列表」写入 [skills-manifest.json](./skills-manifest.json)，绝不把整个仓库全量塞进去。
   - **本地私有 skill**（不在 lockfile 中的自建/无远程 repo 的 skill）：实体备份到 `tools/skill-sync/local-skills/`，自动排除 `.env*`、`*.pem`、`*.key`、`credentials*`、`secrets*`、`__pycache__`、`node_modules`、`.DS_Store` 等敏感与缓存文件。
3. **交互式恢复**：
   - 换电脑运行 `skill-sync restore` 时，对每个外部 repo 逐个弹出 `npx skills add <source>` 交互菜单（同时提前提示你上次在该 repo 选过哪些 skill），由你现场勾选；本地私有 skill 直接还原实体到 `~/.gemini/config/skills/`；最后自动执行 `sync` 将实体固化在 Antigravity 并向全部其他 Harness 建相对软链接。

## 快速开始

### 1. 可选：注册全局命令 `skill-sync`

```bash
node tools/skill-sync/skill-sync.mjs install-bin
```

如果 `~/.local/bin` 尚未在 `PATH` 中，将其加入 `~/.zshrc`：

```bash
export PATH="$HOME/.local/bin:$PATH"
```

### 2. 日常使用

```bash
# 查看 SSOT 与各 Harness 同步状态（会标出 SSOT 内待转实体的软链接）
skill-sync status

# 预览或一键同步（AGY 留实体，~/.agents / ~/.claude / ~/.cursor 建相对软链接）
skill-sync sync --dry-run
skill-sync sync

# 采集当前机器已安装的外部 skill 清单 + 备份本地私有 skill 到仓库（默认不自动 git 提交）
skill-sync capture --dry-run
skill-sync capture

# 采集后顺便一键 git commit 并 push 到当前远程分支
skill-sync capture --push

# 安装任意新 skill（内部依次执行 npx skills add -> sync -> capture；可加 --push）
skill-sync add <owner>/<repo>
skill-sync add <owner>/<repo> --push

# 换电脑恢复：逐个 repo 交互式勾选 + 还原本地私有 skill 到 AGY + 自动软链接到全 Harness
skill-sync restore
skill-sync restore --dry-run
```

## Codex Cloud

在云端环境的安装阶段使用包含本工具的 `my-custom` 分支。从仓库根目录运行，预览时在命令末尾加 `--dry-run`。

```bash
node tools/skill-sync/skill-sync.mjs restore --non-interactive --target codex
```

- 需要 Node.js、npx 和 Git。按清单选择技能，`backnotprop/pstack` 使用当前检出的 `skills/`，私有技能取自 `local-skills/`。其余来源由 `npx skills@1.12.2` 下载，需要访问 npm 和清单对应的 GitHub 仓库。清单固定技能名称，外部仓库内容随上游更新。
- 先在临时 HOME 准备并校验所选技能，再按 `manualOnly` 规则处理，最后写入 `~/.agents/skills/`。同名实体目录会被更新，软链接会报错。不会清理清单以外的技能，也不会运行其他 Harness 的同步或写入桌面端锁文件。请在专用环境中使用。
- `--skip-remote` 跳过所有外部来源（含 pstack），`--skip-local` 跳过私有备份。单独使用 `--non-interactive` 等同于原有的 `--exact`，仍会同步全部 Harness。
- 更新清单后重新执行安装并重新发布环境，新建任务验证。已经运行的任务保留旧版本。

## 扩展新的 Harness

编辑 [config.json](./config.json)，在 `harnesses` 数组中添加一项即可：

```json
{
  "name": "my-harness",
  "description": "Custom harness skills directory",
  "targetDir": "~/.my-harness/skills",
  "mode": "symlink",
  "enabled": true
}
```

支持的 `mode`：
- `ssot`：目标即唯一实体目录 `~/.gemini/config/skills`（Antigravity）。
- `symlink`：创建指向 `sourceDir/<name>` 的相对软链接，且仅跟踪/清理托管项（Codex / DeepSeek、Claude Code、Cursor）。
- `copy`：如需为某个不支持软链接的 Harness 保留独立实体副本，也支持增量实体复制。

## 运行测试

```bash
node --test tools/skill-sync/test.mjs
```
