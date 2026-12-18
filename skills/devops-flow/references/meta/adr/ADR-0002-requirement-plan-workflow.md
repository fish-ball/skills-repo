# ADR-0002: 需求/计划文档化与 7 态工作流

> Meta ADR：这是 DevOps 元工程自身的决策，不进入业务需求、UAT 或看板。

- 状态：accepted
- 日期：2026-12-13
- 决策人：user / agent
- 关联计划：`devops/meta/plans/PLAN-0001-requirement-plan-workflow.md`

## 背景

当前需求只有 `requirement.yaml` 的短字段（goal、non_goals、AC、risks）和
`plan.yaml` 的 `approach`/`decisions` 摘要。Agent Plan 的实际正文没有落盘，
human 批准需求时也没有一份可逐段核对的实施方案。同时，需求状态与看板列存在
多对一映射（如 `implemented` + `uat` → UAT，`accepted` + `released` → Done），
状态机和看板两套语义容易漂移。

目标是把看板流程映射为类似 Plan 模式的处理：**DRAFT 阶段产出需求正文与实施
计划，human 细致评审通过后才进入 READY，之后按已冻结的计划实施。**

## 决策

### 1. 双轨数据模型

每个需求目录新增：

```text
requirement.md      # 需求正文：背景、场景、边界、约束、AC 说明
plan.md             # 实施方案正文：架构、数据/API、任务拆解、测试策略、风险
```

- YAML 保持机器可读状态与 ID 的唯一事实源：状态、AC、任务、UAT、事件。
- Markdown 承载叙述与取舍，引用 `AC-x` / `TASK-x` / `UAT-x`，不重复维护状态。
- 任务不单独建 Markdown 文件；任务细节写在 `plan.md` 的 `### TASK-xxxx` 章节，
  `plan.yaml` 只保留 ID、状态、依赖、文件、验收点和 `ac_ids`。

### 2. 需求状态收敛为 7 态，与看板列一一对应

| 需求状态 | 看板列 | 含义 |
|---|---|---|
| `draft` | `DRAFT` | 需求/计划编写中 |
| `ready` | `READY` | human 评审通过，可开工 |
| `in_progress` | `IN PROGRESS` | 按计划实施 |
| `acceptance` | `ACCEPTANCE` | 已实现，待验收/UAT/签收 |
| `done` | `DONE` | 验收通过，终态 |
| `blocked` | `BLOCKED` | 阻塞 |
| `cancelled` | `CANCELLED` | 取消 |

移除 `approved`、`implemented`、`uat`、`accepted`、`released`。历史事件保持
只增不改；现有需求按下述迁移映射更新。

流转：

```text
draft       -> ready | blocked | cancelled
ready       -> in_progress | draft | blocked | cancelled
in_progress -> acceptance | draft | blocked | cancelled
acceptance  -> done | in_progress | blocked | cancelled
done        -> in_progress
blocked     -> draft | ready | in_progress | cancelled
cancelled   -> （无）
```

human 专属门禁：

- `draft -> ready`：计划评审通过；
- `acceptance -> done`：must UAT 全 passed + 签收 + 无未关闭 S1/S2；
- `done -> in_progress`：重开；
- `ready -> draft`、`in_progress -> draft`：计划/资料不合格时打回；
- `blocked -> draft`：阻塞解除后重新规划。

### 3. 计划评审 = DRAFT → READY

新增动作：

```bash
devopsctl plan-submit --requirement REQ-xxxx --actor agent:claude
devopsctl plan-review --requirement REQ-xxxx --decision approved|changes_requested \
  --actor human:<name> --comment "..."
```

`plan-submit`（agent）：

- 校验 `requirement.md`、`plan.md` 存在且非空；
- 校验 `plan.yaml` 任务、依赖、`ac_ids`；
- 校验 `uat.yaml` 至少一条 must 用例，且每个 AC 被覆盖；
- 计算 `requirement.md`、`plan.md`、UAT 用例定义的 hash；
- `plan.status: review`。

`plan-review`（仅 human）：

- `approved`：`plan.status: approved`，写入 review 记录与 hash；
- `changes_requested`：计划退回修改，需求停在 `draft`。

`transition --to ready` 要求 review 已批准且 hash 匹配。

### 4. 文档冻结

任一文档发生变化，已批准的评审即失效：

- `requirement.md` 全文 hash；
- `plan.md` 全文 hash；
- UAT 用例定义 hash（id、priority、ac_ids、title、precondition、steps、expected；
  不含 actual/status/evidence/tested_by/defect_ids 等测试结果字段）。

hash 不一致时：

- `check --strict` 报错；
- `ready` 之后的状态不能继续推进；
- 必须重新 `plan-submit` + `plan-review`，或 human 把需求打回 `draft`。

评审记录写入：

- `plan.yaml.review {status, by, at, plan_sha256, requirement_sha256, uat_plan_sha256, comment}`；
- `requirement.yaml.approval {by, at, decision, requirement_sha256, plan_sha256, uat_plan_sha256}`；
- 事件 `plan_submitted` / `plan_reviewed`，refs 带 hash 与 commit。

### 5. READY 前必须有可评审的验收用例

`draft -> ready` 要求：

- `uat.yaml` 至少一条 `priority: must` 用例；
- 每个 AC 至少被一个 UAT 用例引用；
- 用例的 steps/expected 非空；
- 每个 AC 至少被一个 `plan.yaml` 任务的 `ac_ids` 覆盖；
- 任务依赖无环，任务有 `files` 与 `acceptance`。

测试结果仍在 `acceptance` 阶段记录，不影响 READY 前的用例定义。

### 6. 看板与状态一一对应

`devops/config.yaml` 的 `board.columns` 改为每列只含一个状态：

```yaml
- {key: draft,       title: DRAFT,       statuses: [draft]}
- {key: ready,       title: READY,       statuses: [ready]}
- {key: in_progress, title: IN PROGRESS, statuses: [in_progress]}
- {key: acceptance,  title: ACCEPTANCE,  statuses: [acceptance]}
- {key: done,        title: DONE,        statuses: [done]}
- {key: blocked,     title: BLOCKED,     statuses: [blocked]}
- {key: cancelled,   title: CANCELLED,   statuses: [cancelled]}
```

`plan.status` 与 `uat.status` 作为详情页子状态展示，不占看板列。

### 7. Markdown 渲染

采用 **服务内前端最小渲染器**，不引入后端依赖：

- 新增 `devops/service/static/js/core/markdown.js`；
- 支持标题、段落、列表、代码块、行内代码、粗体/斜体、链接、引用、表格、分隔线；
- 所有文本先转义，禁止原始 HTML；
- 后端只返回 raw Markdown 与 hash；
- 若未来需要完整 CommonMark，再以独立 META 变更 vendored 解析器。

这样不触碰 `backend/` 依赖，DevOps 服务继续保持无构建、自包含。

### 8. release 不再作为状态

- `done` 是终态；`accepted` 与 `released` 合并为 `done`。
- `landed.commit/tag` 仅作为可选元数据由 `land` 记录，不再是状态门禁。
- `/devops-release` 后续简化为记录发布信息或退役。

## 迁移

| 现状 | 数量 | 迁移后 |
|---|---:|---|
| `draft` | 8 | `draft` |
| `uat` | 7 | `acceptance` |
| `accepted` | 1（REQ-0004） | `done` |
| `cancelled` | 1 | `cancelled` |
| `implemented` / `released` / `approved` / `ready` / `in_progress` | 0 | — |

迁移策略（仅数据迁移）：

- 迁移由一次性 `devopsctl migrate-status` 或等价迁移脚本完成，追加迁移事件；
- `devops/requirements/` 属于业务路径，迁移提交引用各自 `REQ-xxxx`，
  不带 `Refs: META`，也不与 META 代码提交混在一起；
- 迁移窗口内对存量 `acceptance`/`done` 允许 `legacy: true` 先 warn 后 error。

后续业务动作（不属于本 ADR / PLAN-0001）：

- 8 个 draft 按各自 REQ 的流程补文档与计划，READY 前完成评审；
- 7 个 acceptance 补 `requirement.md` / `plan.md` / 任务 `ac_ids`，
  human 评审 backfill 计划后才能 `acceptance -> done`；评审不过走
  `acceptance -> in_progress -> draft`；
- REQ-0004 作为 legacy 补档，不追溯阻断；发现问题用 `done -> in_progress` 重开；
- 每条 REQ 单独用 Claude Plan 模式规划，产物落该 REQ 的
  `plan.yaml` / `plan.md`，提交引用 `Refs: REQ-xxxx`。

**边界**：上述业务补档是**业务工作**，不由本 ADR 或 PLAN-0001 执行，也不得
写成 META 计划的任务。

## 后果

正面：

- human 评审的是完整方案，而不是几行摘要；
- 需求、计划、任务、UAT 之间有稳定的 hash 与 ID 追溯；
- 状态与看板一一对应，减少语义漂移；
- 计划变更必须显式重新评审，实施不会悄悄偏离。

代价：

- DRAFT 阶段工作量增加；
- 文档 hash 维护与评审重试增加流程成本；
- 存量 17 个需求的补档属于业务后续工作（按 REQ 单独规划），部分可能需要打回重做；
- CLI、服务、UI、schema、测试都要同步改造。

## 参考

- `devops/meta/adr/ADR-0001-devops-as-code.md`
- `devops/meta/plans/PLAN-0001-requirement-plan-workflow.md`
- `devops/README.md`、`.claude/skills/quant-devops/SKILL.md`
