---
name: codex-review-loop
description: "Global local-first multi-round Codex code review loop (gpt-6.3-astra medium with session resume, single-repo or cross-repo, max 3 rounds, auto-pruned local review archive, and one-shot sanitized GitHub/GitLab PR/MR summary publish). Invoke ONLY when explicitly requested by the user."
disable-model-invocation: true
---

# codex-review-loop（本地多轮 Codex 审查闭环 + 最小代价远程留痕）

> **触发边界**：仅在用户显式点名或明确要求走“多轮 Codex 审查闭环”时触发；日常普通代码审查不默认走此流程。

---

## 一、核心原则与硬性护栏

1. **审稿模型与强度（固定 `medium`，不降档）**：
   - CLI：`codex exec`（默认 `/Users/zhangdong/.npm-global/bin/codex`，可通过 `CODEX_BIN` 覆盖）
   - 模型：`-m gpt-6.3-astra`
   - 思考强度：`-c model_reasoning_effort="medium"`
   - 沙箱：`--sandbox read-only`（禁止审稿方改代码、操作 Git 或重复跑耗时的测试）
2. **全程本地闭环，远程请求降到 0~1 次**：
   - Round 1 → Round 3 全部在本地分支完成，**不提前 `git push`，不往远程刷中间过程评论**。
   - 每轮修复只做本地小 commit（保证 `prev_HEAD..HEAD` 增量干净），全部 `APPROVE` 后再按需整理/squash 并一次性 push。
   - 需要留痕到 GitHub PR / GitLab MR 时，仅在收尾通过 `publish` 发送 **1 条精简、脱敏的汇总评论**。
3. **会话粒度（单仓 / 跨仓联动）**：
   - **单仓（默认）**：`--repo <path>`，独立会话。
   - **跨仓联动**：重复传 `--repo <path1> --repo <path2>`，共享一个会话交叉核对接口、字段、错误码与配置契约。
   - Round 2~3 通过 `codex exec resume <session_id>` 复用上下文与 Prompt Cache。
4. **轮次上限与严禁发散**：
   - 自动闭环最多 **3 轮**（Round 1/3 ~ Round 3/3）。
   - **Round 1**：审 `base..HEAD`，仅将 **P0/P1 真实阻断项**（明确 Bug、跨仓契约不匹配、并发/锁/事务/数据安全、破坏性回归、核心测试缺失）列入整改清单，每条必须给 `file:line + 触发路径 + 影响`；风格/命名偏好/无关历史债不阻断。
   - **Round 2~3**：只核验上一轮阻断项是否修干净，并**只检查增量 `prev_HEAD..HEAD` 直接引入的回归**，严禁对未改动老代码发散新整改项。
5. **本地留痕与防膨胀**：
   - 统一存放于 `~/.local/share/codex-reviews/<project>/YYYY-MM-DD_<branch>.md`（不污染任何项目 Git 状态；支持 `--log-dir` 覆盖）。
   - 同分支所有轮次追加在同一份 `.md`；只存元信息、评审结论、作者处置与 commit SHA，**不存原始 diff**。
   - 每次 `start` / `APPROVE` 时自动清理当前项目下已 `APPROVE` 且超过 **30 天或超过 30 份** 的旧记录；`PENDING_DECISION`（未通过、保留着 `session_id`）自动保护不删。
6. **会话清理白名单**：
   - **仅在以下 2 种情况执行 `codex delete --force <session_id>`**：
     1. 闭环最终获得 **`VERDICT: APPROVE`** 后由脚本自动删除；
     2. 用户明确指示删除时。
   - **满 3 轮未通过时严禁删除会话**：保留 `session_id` 记在本地档案头部，方便用户人工裁决修改后加 `--force` 跑 **1 轮定向复核**。
7. **远程脱敏硬门禁 & 绝不越权**：
   - 发往 GitHub / GitLab 的任何评论严禁包含 `codex`、`astra`、`gpt-*`、`medium`、`Agent`、`Antigravity`、`zd-mode`、`session_id` 等工具或模型字样（`publish` 内置正则强校验，命中直接阻断）。
   - **绝不自动合并、点 Approve 或关闭 PR/MR**。

---

## 二、标准执行流程（使用内置脚本 `scripts/review_loop.py`）

脚本路径：`~/.gemini/config/skills/codex-review-loop/scripts/review_loop.py`（使用 `python3` 运行，纯标准库零依赖）。

### Step 1：Round 1 首审（本地，0 远程请求）
```bash
python3 ~/.gemini/config/skills/codex-review-loop/scripts/review_loop.py start \
  --repo <repo-path> \
  [--repo <repo2-path>] \
  [--base <base-branch>] \
  [--context "运行环境/已跑单测结果摘要"]
```
- 脚本自动预打包 `git log` + `git diff`（超长 diff 自动降级为 `--stat` + 路径提示）喂给 Codex，写入本地 `.md` 档案，并清理过期旧档案。
- 若返回 `VERDICT: APPROVE` → 脚本已自动删会话，跳至 Step 4。

### Step 2：主开发方裁决（Triage）与本地修复
若返回 `VERDICT: CHANGES_REQUESTED`，逐条核对源码与实证，不盲从：
- **`[已修复]`**：真实缺陷 → 补测试 + 最小必要修复 + 跑实证验证 → 提交本地小 commit（**不 push**）；
- **`[驳回]`**：误报 / 超范围 / 风格偏好 → 保留代码，写出 `file:line` 或实证依据。

随后把本轮处置追加到本地档案：
```bash
python3 ~/.gemini/config/skills/codex-review-loop/scripts/review_loop.py reply \
  --record <record-md-path> \
  --body-file <reply.md> \
  [--tests "本次实证命令与结果"]
```

### Step 3：Round 2~3 增量复审（复用 `session_id`）
```bash
python3 ~/.gemini/config/skills/codex-review-loop/scripts/review_loop.py next \
  --record <record-md-path> \
  [--context "补充实证说明"]
```
- 仅喂入 `prev_HEAD..HEAD` 增量 diff + 上一轮作者处置。
- 若返回 `VERDICT: APPROVE` → 脚本自动 `codex delete --force <session_id>` 并更新档案为 `APPROVE`，进入 Step 4。
- 若满 3 轮仍未通过 → 脚本保留 `session_id` 并标记 `PENDING_DECISION`；向用户汇报分歧表与档案路径。用户裁决修改后，可传 `--force` 跑 1 轮定向复核。

### Step 4：收尾交付 & 可选最小代价同步到 GitHub / GitLab
1. 先向用户汇报本地审查结论、本地留痕路径、改动 commit 与实证结果。
2. 当用户推分支并创建好 PR/MR 后，如需在远程留下 review 痕迹，先 `--dry-run` 预览脱敏汇总，再一键发送（**仅 1 次网络请求**）：
```bash
python3 ~/.gemini/config/skills/codex-review-loop/scripts/review_loop.py publish \
  --record <record-md-path> \
  [--repo <repo-path>] \
  [--target <pr-or-mr-number>] \
  [--body-file <custom-summary.md>] \
  [--dry-run]
```
- 自动从 `git remote get-url origin` 识别 **GitHub (`gh pr comment`)** 或 **GitLab (`glab api` + 自动解析自建 `GITLAB_HOST`)**。
- 自动通过脱敏安检后发布，并输出评论链接。离线或无网络时可随时延后补发，不影响本地闭环。
