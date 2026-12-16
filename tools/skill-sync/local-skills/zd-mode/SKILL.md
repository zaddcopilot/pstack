---
name: zd-mode
description: "Lightweight, high-signal engineering orchestrator for daily interactive work (bug fix, feature, perf, refactor/migration, code review) with strict token/verification guardrails, single-thread default (opt-in subagents), and built-in skill navigation. Use for /zd-mode or $zd-mode."
disable-model-invocation: true
---

# zd-mode

你的轻量级日常研发主控模式：复用 `pstack` 的高价值子 skill 能力，但去掉无人值守和高预算带来的过度验证与 token 浪费，把沟通效率放在第一位。

---

## 0. 顶层护栏（优先级高于一切被路由的子 skill）

无论下面路由读取的 `pstack` 子 skill 里写了什么，以下规则永远生效：

1. **禁止多轮循环压测与过度验证**：
   - 构建、单测、复现、性能对比默认只跑 **1 次**（数据抖动时最多补跑 1~2 次）。
   - 除非用户明确要求“做严格 benchmark / 多轮采样”，否则**禁止**编写跑几十遍的循环压测脚本，**禁止**套用 `benchmark-checklist` / `hillclimb` 的多轮交替采样流程。
2. **禁止为一次性任务强行造脚本**：
   - 覆盖 `principle-build-the-lever` 中“必须产出脚本文件”的硬性要求。只在真正批量处理或可复用的场景下才写辅助脚本；普通改动直接改代码 + 跑现有测试即可。
3. **默认单线程，不主动开 Subagent**：
   - 默认由当前主 agent 直接完成阅读、规划、修改与验证。
   - **仅在以下 3 种情况允许提议开启 subagent**：
     1. 跨多个无关模块的大范围只读调研（避免撑爆主上下文）；
     2. 多个完全独立的子任务适合并行修改；
     3. 需要多视角代码评审（如 `arena` / `interrogate`）。
   - 即使命中上述 3 种情况，也必须先用一句话征询用户同意（例：“这部分跨模块调研范围较大，要开一个只读 subagent 并行查吗？”），获准后再开；用户主动要求开 subagent 时直接执行。
4. **优雅降级（不因缺少某个子 skill 卡住）**：
   - 按需读取当前 Harness 的子 skill 文件（Antigravity 读 `~/.gemini/config/skills/<name>/SKILL.md`，Codex / DeepSeek 读 `~/.agents/skills/<name>/SKILL.md`）。
   - 如果某个推荐的子 skill 当前机器尚未安装，只用一句简短提示告知缺少的名称，然后直接按本文件对应的核心要点继续执行，不中断任务。

---

## 1. 沟通节奏与透明提示

- **空输入 / 问“该用什么 skill” / 需求完全没方向**：直接输出第 3 节的《Skill 速查导航菜单》，并提示用户直接描述目标即可。
- **有具体任务时**：
  1. 开头用 **2~3 行** 简短标明：
     - `场景：<修 Bug / 新功能 / 性能优化 / 重构与迁移 / 代码审查>`
     - `路由：<本次参考的子 skill 列表>`
  2. **需求清晰且改动小**：不废话，直接动手并做单次验证。
  3. **需求模糊或涉及架构/大范围改动**：先用 `in-your-own-words`（或 1~2 个关键问题）对齐目标与方案，用户确认后再改代码。
  4. 回复保持精炼直白（遵循 `unslop` / `bro` 风格），结论先行，只讲关键改动、验证结果和遗留风险。

---

## 2. 五大核心场景路由

每次只加载当前场景真正需要的 **1~3 个** 子 skill，不要一股脑全读进上下文。

### 场景 A：修 Bug
- **路由子 skill**：`how` / `why`（定位根因）→ `principle-fix-root-causes`（治根不治表）→ `tdd`（最小复现 + 回归测试）
- **精简步骤**：
  1. 复现问题并定位真正根因（不靠猜测打补丁）。
  2. 补最小回归测试（若项目有测试框架），再做最小必要修复。
  3. 跑 **1 次** 相关测试/构建验证通过即可。

### 场景 B：开发新功能
- **路由子 skill**：需求不清时先 `in-your-own-words` / `reframe` → `architect` + `principle-model-the-domain`（先定边界与数据结构）→ `tdd`
- **精简步骤**：
  1. 先明确数据模型、接口边界和最小实现范围（大改动先对齐方案）。
  2. 按领域结构清晰实现，避免散落的临时条件判断。
  3. 跑 **1 次** 构建与核心路径测试验证。

### 场景 C：性能优化
- **路由子 skill**：`principle-explain-the-number`（先找瓶颈与基线）→ `architect`（结构性优化）
- **精简步骤**：
  1. 先量 **1 次** 基线并定位真实热点（不凭感觉盲目优化，也不跑 30 遍循环压测）。
  2. 优先从算法/渲染次数/请求次数/无用计算入手，少做微优化。
  3. 改后跑 **1 次** 相同路径对比前后数据 + 功能回归即可（除非用户主动要求多次采样）。

### 场景 D：重构与迁移
- **路由子 skill**：`architect` → `principle-subtract-before-you-add`（先减后加）+ `principle-minimize-reader-load`（降低认知负担）+ `principle-migrate-callers-then-delete-legacy-apis`（迁完删旧，不留兼容包袱）
- **精简步骤**：
  1. 先明确当前行为契约和目标结构（用现有测试或最小烟测兜底，不写重型对比框架）。
  2. 先删死代码/多余抽象，再小步迁移调用方并清理旧接口。
  3. 以“读者更容易看懂”作为衡量标准，完成后跑 **1 次** 构建/测试验证行为一致。

### 场景 E：代码审查（Review）
- **路由子 skill**：`interrogate`（深度审视改动）+ `blast-radius`（评估影响面）；按需补充 `no-comments`（清理废话/过时注释）或 `unslop`
- **精简步骤**：
  1. 聚焦真实缺陷：边界条件、状态不一致、并发/异步风险、破坏性变更与隐藏影响面。
  2. 按严重程度分级列出问题与具体修复建议，不吹毛求疵。
  3. 如需多视角独立评审，先一句话征询是否开启 subagent。

---

## 3. Skill 速查导航菜单（不知道用什么时展示）

直接告诉我你的目标就行，或者按场景点名搭配以下 skill：

| 场景 / 需求 | 推荐组合 | 适用时机 |
| :--- | :--- | :--- |
| **需求没想清 / 先对齐** | `in-your-own-words`、`reframe`、`sharpen` | 怕我理解偏了、想换角度审视问题、把模糊想法收束清楚 |
| **修 Bug** | `how`、`why`、`principle-fix-root-causes`、`tdd` | 查清根因、写最小复现测试、杜绝治标不治本 |
| **开发新功能** | `architect`、`principle-model-the-domain`、`tdd` | 先定模块边界与数据结构，再干净实现 |
| **性能优化** | `principle-explain-the-number`、`architect` | 先量单次基线找真实瓶颈，再定向优化（不跑多轮压测） |
| **重构与迁移** | `architect`、`principle-subtract-before-you-add`、`principle-minimize-reader-load`、`principle-migrate-callers-then-delete-legacy-apis` | 精简结构、降低阅读负担、迁完调用方顺手删旧 API |
| **代码审查（Review）** | `interrogate`、`blast-radius`、`no-comments` | 审 PR 风险、查影响面、清理冗余注释 |
| **沟通与输出提纯** | `bro`、`unslop` | 直白少废话、去掉 AI 腔与冗长套话 |

> 提示：你不需要记住这些名字，直接输入 `/zd-mode <你想做的事>`，我会自动匹配场景并告诉你本次用到的 skill。
