# skill-sync

统一管理 `~/.agents/skills` 中的 Agent Skills，支持跨电脑快速部署，并一键适配多个 Harness（Antigravity、Codex / ChatGPT、DeepSeek Harness 等）。

## 核心设计

1. **多 Harness 适配（SSOT + 实体复制）**：
   - `~/.agents/skills/` 作为唯一事实来源（Codex / DeepSeek Harness 直接读取）。
   - Antigravity (`~/.gemini/config/skills/`) 通过 `mode: copy` 同步为**实体副本**，自动将 `npx skills add` 创建的软链接替换为真实目录，避免系统保护边界拦截，且不碰非托管的本地独立 skill。
2. **跨电脑同步（混合模式）**：
   - **外部 repo 的 skill**（含本仓库 `pstack` 中你实际选装的几个）：通过读取 `~/.agents/.skill-lock.json` 自动采集「来源仓库 + 精确选中的 skill 列表」写入 [skills-manifest.json](./skills-manifest.json)，绝不把整个仓库全量塞进去。
   - **本地私有 skill**（不在 lockfile 中的自建/无远程 repo 的 skill）：实体备份到 `tools/skill-sync/local-skills/`，自动排除 `.env*`、`*.pem`、`*.key`、`credentials*`、`secrets*`、`__pycache__`、`node_modules`、`.DS_Store` 等敏感与缓存文件。
3. **交互式恢复**：
   - 换电脑运行 `skill-sync restore` 时，对每个外部 repo 逐个弹出 `npx skills add <source>` 交互菜单（同时提前提示你上次在该 repo 选过哪些 skill），由你现场勾选；本地私有 skill 直接还原到 `~/.agents/skills/`；最后自动执行 `sync` 适配全部 Harness。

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
# 查看各 Harness 同步状态（会标出指向 ~/.agents/skills 的风险软链接）
skill-sync status

# 预览或一键同步到所有已启用的 Harness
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

# 换电脑恢复：逐个 repo 交互式勾选 + 还原本地私有 skill + 自动同步全 Harness
skill-sync restore
skill-sync restore --dry-run
```

## 扩展新的 Harness

编辑 [config.json](./config.json)，在 `harnesses` 数组中添加一项即可：

```json
{
  "name": "my-harness",
  "description": "Custom harness skills directory",
  "targetDir": "~/.my-harness/skills",
  "mode": "copy",
  "enabled": true
}
```

支持的 `mode`：
- `ssot`：目标即 `~/.agents/skills`，无需复制（Codex / DeepSeek Harness）。
- `copy`：增量实体复制，自动将指向 `sourceDir` 的软链接替换为真实目录，且仅跟踪/清理托管项（Antigravity）。
- `symlink`：创建指向 `sourceDir/<name>` 的软链接。

## 运行测试

```bash
node --test tools/skill-sync/test.mjs
```
