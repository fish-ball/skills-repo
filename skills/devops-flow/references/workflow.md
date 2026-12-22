# 流程：状态机、门禁、角色、提交

## 状态机

```text
draft → review → in_progress → acceptance → done
          ↘ abandoned（可恢复回 draft / review / in_progress）
```

| 状态 | 含义 | 进入条件 |
|---|---|---|
| `draft` | 需求池：已记录，等挑选 | `req-new` |
| `review` | 评审中：澄清、调整计划、评审 | `transition --to review`，无门禁，agent 或 human |
| `in_progress` | 执行中 | 计划已由 human 批准、有任务、文档门禁通过 |
| `acceptance` | 任务全部完成，进入验收 | 任务全 `done`、已有 UAT 用例、文档门禁通过 |
| `done` | 验收通过并签收（终态） | must UAT 全 `passed`、human 签收、无未关闭 S1/S2、文档门禁通过 |
| `abandoned` | 废弃 | 任一未完成状态流转过来，需要 `--reason` |

`plan-review --decision approved` 通过时，需求若在评审中且门禁通过，会直接进入 `in_progress`：
批准就是开工。执行、验收期间的计划修订（再次 `plan-submit` → `plan-review`）不改变需求状态。

回退：

- `review → draft`：打回需求池；
- `in_progress → review`：打回重做计划（清掉批准记录，需重新提交评审）；
- `abandoned → draft / review / in_progress`：从废弃恢复；
- `acceptance → in_progress`：Agent 返工（会清空签收）；
- `done → in_progress`：重开，需重新签收。

打回、恢复、签收后完成（`acceptance → done`）与重开由 Agent 执行时，必须带
`--instructed-by human:<name>` 记录在对话里给出指示的人；human 自己执行不需要。

## 门禁

`review → in_progress`（开始执行）之前必须齐备：

- `requirement.md`（含背景、目标、范围）与 `plan.md`（含方案、任务、测试、风险）；
- `plan.yaml` 至少一个任务，每个任务有 `files`、`acceptance`、`ac_ids`，且任务覆盖全部 AC;
- `uat.yaml` 至少一条 `must`，每条 AC 被至少一个用例覆盖；
- `plan-submit` 计算 `requirement.md`、`plan.md`、UAT 用例定义的 hash；`plan-review` 只能由 human 执行；
- 之后文档或用例定义（含 auto 用例的检查命令）一旦变化，评审即失效，必须重新提交并评审。

`acceptance → done` 之前必须齐备：

- 所有任务 `done` 且有 `commit` 或 `evidence`;
- must UAT 全部 `passed`，且 `passed` 由 human 记录；
- `signoff --decision accepted`（human）；
- 没有未关闭的 S1/S2 缺陷（软删除的缺陷不阻塞）。

## 缺陷状态机

```text
open → triaged → in_progress → fixed → closed
                                   ↘ reopened
未关闭的任一状态 → wontfix；closed / wontfix → reopened
```

Agent 做到 `fixed` 为止；`fixed` 之后由 human 验证，通过关闭、未通过重开。关闭与「不修复」
只能由 human 执行。完整口径（每个状态的含义、下一步、负责人、必填项）见
`references/playbooks/defect.md`，代码里是 `devopsctl.DEFECT_STATES` / `DEFECT_ACTIONS`。

## 角色

| 动作 | Agent | human |
|---|---|---|
| 建需求、写计划、提交评审 | ✓ | ✓ |
| 挑选需求进评审中、评审通过后开始执行 | ✓ | ✓ |
| 计划评审 | | ✓ |
| 开工、任务状态、附证据、进入 `acceptance` | ✓ | ✓ |
| 打回 `draft` / `review`、从废弃恢复、进入 `done`、重开 `done` | ✓（按人工指示） | ✓ |
| 执行 auto UAT（`uat-run`）、执行不涉及界面的验收用例并写验收报告、记录 `failed` / `blocked` | ✓ | ✓ |
| 记录 UAT `passed`、签收；亲自执行涉及界面或不适宜自动运行的用例 | | ✓ |
| 确认缺陷、修复、重开缺陷 | ✓ | ✓ |
| 关闭缺陷（验证通过）、标记「不修复」、软删除缺陷 | | ✓ |

`--actor` 写成 `agent:<name>` / `human:<name>` / `ci:<name>`。human 专属动作由 CLI 按 actor 类型
拦截（`plan-review`、`signoff`、`defect-set --status closed|wontfix`、`defect-delete`）。
状态流转不拦角色；打回、恢复、签收后完成与重开由非 human 执行时必须带
`--instructed-by human:<name>`，写进事件的 `refs.instructed_by`。
CLI 是本地可信通道，技术上拦不住伪造 actor 文本；最终审计边界是仓库权限与数据仓库历史。

## 提交规范

```text
<type>(<scope>): <subject>

Why: ...
What: ...

Refs: REQ-0001, TASK-0001
```

- `type`：`feat|fix|docs|refactor|test|chore|perf|build|ci|revert`（默认值，可由项目配置覆盖）。
- `scope`：项目配置 `commit.scopes` 列出时必须在列表里；不列则不限制。
- 标题 ≤72 字符，不加句号。
- `Refs` 至少一项：`REQ-xxxx`、`BUG-xxxx`、`TASK-xxxx`，或元工程引用（默认 `META`）。
  引用的 ID 必须存在于数据根。
- 暂存区路径分类（项目配置 `paths.business` / `paths.meta`）：
  - 业务路径的提交必须引用 REQ/BUG；
  - 只有元工程路径的提交必须用 `Refs: META`，且不得引用业务 ID；
  - 两类路径混在一个提交里会被拒绝；两类都不匹配的路径只给警告。

`commit-msg` 钩子做上述校验。钩子由 `devopsctl install-hooks` 生成，不入库；
新克隆需要重跑一次 `init` 或 `install-hooks`。

## 元工程边界

流程自身（本 skill、harness、流程文档）的迭代不进需求管理：

- 不建 `REQ-xxxx`、`plan.yaml`、`uat.yaml`；
- 在 skill 的 `CHANGELOG.md` 记一条，提交用 `Refs: META`；
- 需要计划时用 Plan 模式，产物写 `references/meta/plans/PLAN-xxxx.md`；
  Meta 计划不得包含业务需求的补档任务；
- 哪些模块 / slug / epic 算元工程由数据根 `config.yaml` 的 `meta` 决定
  （`forbidden_requirement_modules`、`forbidden_slug_prefixes`、`forbidden_epic_prefixes`）。

## 写入与并发

- 每个写命令先取数据根的跨进程写锁（`<数据根>/.git/devops-flow.lock`），
  所以 Agent 的 CLI 与管理台的写操作是串行的。
- 写命令成功后，数据根的 Git 仓库自动提交一条 `devopsctl <command> <实体>`；
  失败只告警，数据不丢。`data_repo.auto_commit: false` 可关闭。
