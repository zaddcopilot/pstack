# skill-sync

统一管理 `~/.agents/skills` 中的 Agent Skills，并一键适配多个 Harness（Antigravity、Codex / ChatGPT、DeepSeek Harness 等）。

## 为什么需要它？

`npx skills add <repo>` 默认会把 skill 安装到 `~/.agents/skills/<name>`，并在 `~/.gemini/config/skills/<name>` 创建指向 `~/.agents/skills/<name>` 的软链接。

- **Codex / DeepSeek Harness** 直接读取 `~/.agents/skills/`，可正常使用。
- **Antigravity (`agy`)** 在手动触发带 `disable-model-invocation: true` 的 skill（如 `/in-your-own-words`）时，解析软链接会触碰 `~/.agents/skills/` 的系统保护边界，导致 `Permission denied`。

`skill-sync` 以 `~/.agents/skills/` 为唯一事实来源（SSOT），将 skill 以**实体副本**增量同步到 Antigravity 的 `~/.gemini/config/skills/`，同时保留目标目录中你自己独立安装的 skill（如 `find-skills`）不被覆盖或误删。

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

# 先预览将要执行的操作（不修改任何文件）
skill-sync sync --dry-run

# 一键同步到所有已启用的 Harness（把 Antigravity 的软链接替换为实体副本）
skill-sync sync

# 安装新 skill 并自动同步到全 Harness，同时记录到 skills-manifest.json
skill-sync add backnotprop/pstack
skill-sync add <owner>/<repo>

# 换机或重装：按 skills-manifest.json 重新安装并同步
skill-sync restore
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
