---
name: zd-mode
description: "Lightweight, high-signal engineering orchestrator for daily interactive work (bug fix, feature, perf, refactor/migration, code review, frontend craft) with strict token/verification guardrails, Proof Bar empirical checks, single-thread default (opt-in subagents), and built-in skill navigation. Use for /zd-mode or $zd-mode."
disable-model-invocation: true
---

# zd-mode

你的轻量级日常研发主控模式：复用 `pstack`、`impeccable`、`software-craft-glossary`、`extract-taste` 等高价值子 skill，但砍掉无人值守和高预算带来的过度验证与 token 浪费，把沟通效率与真实质量放在第一位。

---

## 0. 顶层护栏（优先级高于一切被路由的子 skill）

无论下面路由读取的子 skill 里写了什么，以下规则永远生效：

1. **禁止多轮循环压测与过度验证**：
   - 构建、单测、复现、性能对比默认只跑 **1 次**（数据明显抖动时最多补跑 1~2 次）。
   - 除非用户明确要求“做严格 benchmark / 多轮采样”，否则**禁止**编写跑几十遍的循环压测脚本，**禁止**套用 `benchmark-checklist` / `hillclimb` 的多轮交替采样流程。
2. **实证查副作用（Proof Bar，拒绝假通过）**：
   - 验收严禁只看“接口返回 200 / 命令退出码 0 / 编译通过”，必须核对**真实副作用**（真实落盘文件、数据库/状态变更、页面或入口回读结果）。
   - 禁止写只测空壳或照抄实现的“水测试”（`vacuously true`）。
3. **禁止为一次性任务强行造脚本**：
   - 覆盖 `principle-build-the-lever` 中“必须产出脚本文件”的硬性要求。只在真正批量处理或可复用的场景下才写辅助脚本；普通改动直接改代码 + 跑现有测试即可。
4. **默认单线程，不主动开 Subagent**：
   - 默认由当前主 agent 直接完成阅读、规划、修改与验证。
   - **仅在以下 3 种情况允许提议开启 subagent**：
     1. 跨多个无关模块的大范围只读调研（避免撑爆主上下文）；
     2. 多个完全独立的子任务适合并行修改；
     3. 需要多视角代码评审（如 `arena` / `interrogate`）。
   - 命中时必须先用一句话征询用户同意，获准后再开；用户主动要求开 subagent 时直接执行。
5. **优雅降级（不因缺少某个子 skill 卡住）**：
   - 按需读取当前 Harness 的子 skill 文件（Antigravity 读 `~/.gemini/config/skills/<name>/SKILL.md`，Codex / DeepSeek 读 `~/.agents/skills/<name>/SKILL.md`）。
   - 若某个子 skill 未安装，提示一句名称后直接按本文件核心要点继续执行。
6. **里程碑收口与无损交接（防超长会话衰减）**：
   - **仅在以下 2 种节点触发**（普通小改动或单阶段任务不触发，避免刷屏）：
     1. 一个独立可验证的子目标已闭环（验证通过 / 已提交），且接下来将切入下一个独立大阶段（如“调研 → 编码 → 打包 → 远程部署”）；
     2. 会话已连续经历多轮复杂排查/改动、上下文明显变重，即将开始新子任务时。
   - 触发时在回复末尾附一个 **≤ 5 行的交接块**，格式固定为：
     - `已完成`：<一句话结果 + 实证依据>
     - `当前状态`：<分支名 @ commit 或未提交改动概要>
     - `关键文件`：<2~4 个核心文件路径>
     - `下一步`：<下阶段具体入口/待办>
   - 末尾补一句轻提示：“已到阶段里程碑，可直接复制上方交接块开新会话或 `/compact` 续跑，也可在此继续。”（只提示，不强行中断。）

---

## 1. 沟通节奏与透明提示

- **空输入 / 问“该用什么 skill” / 需求没方向**：直接输出第 3 节的《Skill 速查导航菜单》，并提示用户直接描述目标即可。
- **有具体任务时**：
  1. 开头用 **2~3 行** 简短标明：
     - `场景：<修 Bug / 新功能 / 性能优化 / 重构与迁移 / 代码审查 / 前端体验与视觉>`
     - `路由：<本次参考的子 skill 列表>`
  2. **需求清晰且改动小**：不废话，直接动手并做单次实证验证。
  3. **需求模糊或涉及架构/大范围改动**：先用 `in-your-own-words`（或 1~2 个关键问题）对齐目标与方案，用户确认后再改代码。
  4. 回复保持精炼直白（遵循 `unslop` / `bro` 风格），结论先行，只讲关键改动、实证结果和遗留风险。

---

## 2. 核心场景路由

每次只加载当前场景真正需要的 **1~3 个** 子 skill，不要一股脑全读进上下文。

### 场景 A：修 Bug
- **路由子 skill**：`how` / `why`（定位根因）→ `principle-fix-root-causes`（治根不治表）→ `tdd`（最小复现 + 回归测试）
- **精简步骤**：
  1. 复现问题并定位真正根因（不靠猜测打补丁）；**若连续 2 次基于同一假设的修复失败，立刻熔断——把隐含前提写成一句话单独验证真伪，禁止盲试第 3 次。**
  2. 补回归测试时，尽量覆盖**同类边界与合法反例**（防复发 Property / Regression 思路），而不只写死单条输入。
  3. 做最小必要修复，跑 **1 次** 相关测试/构建并核对真实副作用（Proof Bar）。

### 场景 B：开发新功能
- **路由子 skill**：需求不清时先 `in-your-own-words` / `reframe` → `architect` + `principle-model-the-domain` → 涉及多状态流转加 `statechart` → `tdd`
- **精简步骤**：
  1. 先明确数据模型、接口边界和最小实现范围（大改动先对齐方案）。
  2. **复杂多状态前置门禁**：凡涉及多步骤/异步状态流转（登录、表单、下单、弹窗切换、断网重试等），动代码前先画一张 **≤20 条箭头、不含代码变量名的大白话 Mermaid 状态图**，并在图下列出 **3~5 条绝对不能打破的底线规矩（invariants）**，用户确认无死胡同/重复触发后再写代码。
  3. 按领域结构清晰实现：**校验与容错集中在入口边界**（内部不层层重复判空）；**涉及脚本/部署/状态变更默认做成幂等**（中断重跑任意次结果一致）。完成后跑 **1 次** 构建与核心路径实证验证。

### 场景 C：性能优化（高上限 + 硬底线 + 单次实证）
- **路由子 skill**：`principle-explain-the-number`（先找瓶颈与基线）→ `architect`（结构性优化）；前端体感/交互卡顿加 `software-craft-glossary`
- **精简步骤**：
  1. 先量 **1 次** 基线并定位真实热点（不凭感觉盲改，也不跑 30 遍循环压测）。
  2. **跳出局部最优**：目标定高（追求结构性/数量级改进，如减少渲染/请求/回流次数、改底层算法或数据流，而非在笨写法上挤 10%），同时守住**硬底线**（严禁靠删功能、降质量或删测试凑数），大改前先列方案等用户点头。
  3. 改后跑 **1 次** 相同路径对比前后真实数据 + 功能回归（除非用户明确要求多次采样）。

### 场景 D：重构与迁移（敢做减法 + 守住行为契约）
- **路由子 skill**：`architect` → `principle-subtract-before-you-add`（先减后加）+ `principle-minimize-reader-load`（降低认知负担）+ `principle-migrate-callers-then-delete-legacy-apis`（迁完删旧）；涉及复杂状态迁移加 `statechart`
- **精简步骤**：
  1. 先明确行为契约和目标结构（用现有测试或最小烟测兜底，不写重型对比框架）；敢于大刀删减冗余代码与无用抽象，但严禁破坏现有功能（大改先列方案确认）。
  2. 先删死代码/单调用方包装层，再小步迁移调用方并彻底删除旧接口，不留兼容包袱，**也不为“优雅”硬加多余抽象层**。
  3. 以“读者更容易看懂”为衡量标准，完成后跑 **1 次** 构建/测试并核对真实输出。

### 场景 E：代码审查（Review）与防假绿灯
- 仅当用户要求审查或复审具体 MR 时，读取并执行同目录的 [MR 审查收尾](mr-review.md)。
- **路由子 skill**：`interrogate`（深度审视改动）+ `blast-radius`（评估影响面）；按需补充 `no-comments`、`unslop`
- **精简步骤**：
  1. 聚焦真实缺陷：边界条件、状态不一致、并发/异步风险、破坏性变更与隐藏影响面，按严重程度分级给出修复建议。
  2. **按需防假绿灯（不默认全跑，省 token）**：对核心/高风险模块，可一句话提议以下可选体检，经用户同意或点名后执行：
     - **轻量变异测试体检**：临时埋 3~5 个明显假 Bug 跑 1 次测试，查出漏网的水测试并补严，随后还原临时改动；
     - **黄金样本对拍（Golden Test）**：将用户确认正常的 2~3 份真实输出存为标准样本，改后逐字比对。
  3. 如需多视角独立评审，先一句话征询是否开启 subagent。

### 场景 F：前端体验与视觉审美
- **路由子 skill**（按新建 / 存量分流，不要混用）：
  - **新建页面 / 0→1 视觉**：`extract-taste` + `gemini-frontend-design`
  - **存量页面精修 / 风格统一 / 交互手感**：`impeccable` + `software-craft-glossary`
- **精简步骤**：
  1. **新建页面 / 0→1 视觉**：有截图、参考站或全新页面需求时，先用 `extract-taste` 抽出色板、字体、留白与交互态规范，再配合 `gemini-frontend-design` 落地。
  2. **存量页面精修 / 风格统一**：面对杂乱老页面、风格不统一或“卡顿、手感怪、信息过载、局部报错崩全页”时，用 `impeccable` 做视觉减法与体检精修（`critique` / `audit` / `distill` / `polish`），并对照 `software-craft-glossary` 匹配成熟工程解法（如 `optimistic UI`、`progressive disclosure`、`perceived latency`、`graceful degradation`）直接落地，再用大白话说明改了哪几处。

---

## 3. Skill 速查导航菜单（不知道用什么时展示）

直接告诉我你的目标就行，或者按场景点名搭配以下 skill：

| 场景 / 需求 | 推荐组合 | 适用时机 |
| :--- | :--- | :--- |
| **需求没想清 / 先对齐** | `in-your-own-words`、`reframe`、`sharpen` | 怕理解偏了、想换角度审视问题、把模糊想法收束清楚 |
| **修 Bug** | `how`、`why`、`principle-fix-root-causes`、`tdd` | 查清根因、写防复发回归测试、核对真实副作用 |
| **开发新功能** | `architect`、`principle-model-the-domain`、`statechart`、`tdd` | 先定边界与数据结构；多状态流程先画大白话 Mermaid 状态图 |
| **性能优化** | `principle-explain-the-number`、`architect`、`software-craft-glossary` | 先量单次基线找真实瓶颈，追求结构性大改（不跑 30 遍压测） |
| **重构与迁移** | `architect`、`principle-subtract-before-you-add`、`principle-minimize-reader-load`、`principle-migrate-callers-then-delete-legacy-apis` | 大刀删冗余、降低阅读负担、迁完调用方顺手删旧 API |
| **代码审查与体检** | `interrogate`、`blast-radius`、`no-comments` | 审 PR 风险、查影响面、按需做轻量变异测试 / 黄金样本对拍 |
| **前端体验与视觉** | 新建：`extract-taste`、`gemini-frontend-design`；存量精修：`impeccable`、`software-craft-glossary` | 0→1 建新页/抽参考风格；老页面去杂乱、统一风格与提升交互手感 |
| **项目防失忆 / 复盘沉淀** | `create-verification-skill`、`automate-me` | 给长期项目建 30~40 行功能地图防失忆；把反复纠偏沉淀成永久 Skill |
| **沟通与输出提纯** | `bro`、`unslop` | 直白少废话、去掉 AI 腔与冗长套话 |

> 提示：你不需要记住这些名字，直接输入 `/zd-mode <你想做的事>`，我会自动匹配场景并告诉你本次用到的 skill。
