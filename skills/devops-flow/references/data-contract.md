# 数据契约

数据根是唯一事实源。叙述在 Markdown，状态与判定在 YAML，审计在 `events/`。

```text
<数据根>/
├── config.yaml                 # 项目配置（覆盖 skill 的方法默认值）
├── requirements/REQ-xxxx-slug/
│   ├── requirement.md          # 需求正文
│   ├── plan.md                 # 实施计划正文
│   ├── requirement.yaml        # 目标 / 范围 / 验收标准 / 状态 / 批准
│   ├── plan.yaml               # 任务 / 评审 / hash
│   ├── uat.yaml                # UAT 用例 + 签收
│   ├── uat-reports/            # uat-run 的报告与日志；Agent 写的 acceptance.md（验收报告）
│   └── events/                 # 不可变事件
├── defects/BUG-xxxx.yaml       # 缺陷；事件在 defects/events/
├── adr/ releases/ risks/       # 架构决策、发布说明、风险登记
├── meta/archive/               # 退出需求管理的历史条目；ID 仍被占用
└── generated/                  # 派生索引 index.sqlite（不入库；可删除，自动重建）
```

## 配置分层

`devopsctl` 读取配置时，把 skill 的 `assets/defaults/config.yaml`（方法默认值：状态机、角色、
文档章节、ID、看板、`uat.auto` 等）与数据根的 `config.yaml`（项目键）深合并。
项目配置只写与项目有关的键：

| 键 | 作用 |
|---|---|
| `project` | 项目标识 |
| `commit.types` / `commit.scopes` / `commit.max_subject_length` / `commit.meta_ref` | 提交规范 |
| `paths.business` / `paths.meta` | 暂存区路径分类（相对代码仓库根） |
| `meta.description` / `meta.changelog` / `meta.forbidden_*` | 元工程边界 |
| `board.columns` | 看板列（默认 7 列，与状态一一对应） |
| `verification.commands` | `devopsctl verify` 追加执行的项目命令：`{run, cwd, when_exists}` |
| `data_repo.auto_commit` | 写入后是否自动提交到数据仓库 |

## requirement.md / plan.md

- `requirement.md`：背景、场景、边界、约束、AC 说明。必须出现章节：背景、目标、范围。
- `plan.md`：方案、数据 / API、任务拆解、测试策略、风险。必须出现章节：方案、任务、测试、风险。
- Markdown 是叙述层；状态、AC、任务、UAT 以 YAML 为准。
- 进入 `in_progress` 前必须补齐，并通过 human 计划评审；hash 冻结。

## requirement.yaml

- 标识：`id`、`title`、`slug`、`type`、`status`、`priority`、`owner`、`epic`
- 目标：`goal`、`non_goals`
- 验收：`acceptance_criteria[]`（`id`、`given`、`when`、`then`）
- 范围：`scope.modules`（及项目自定义的字符串数组）
- 治理：`depends_on`、`risks`、`open_questions`、`abandoned_reason`（废弃原因）
- 文档：`documents.legacy`（旧条目缺文档时的补档标记）
- 批准：`approval {by, at, decision, requirement_sha256, plan_sha256, uat_plan_sha256, comment}`
- 落地：`landed {commit, tag, released_at}`（可选）

## plan.yaml

- `source_plan`：Plan 来源与 ref
- `document {path, sha256, updated_at}`：计划正文 hash
- `review {status, by, at, plan_sha256, requirement_sha256, uat_plan_sha256, comment}`
- `approach`、`decisions`
- `tasks[]`：`id`、`title`、`status`、`depends_on`、`files`、`acceptance`、`ac_ids`、`commit`、`evidence`

## uat.yaml

- `cases[]`：`id`、`priority`、`ac_ids`、`title`、`precondition`、`steps`、`expected`、
  `actual`、`status`、`defect_ids`、`evidence`、`report`、`tested_by`、`tested_at`
- `cases[].mode`：`human`（默认，人工逐项执行）或 `auto`（机械执行）
- `cases[].checks[]`（仅 `auto`）：`run`（shell 命令）、`cwd`（代码仓库内相对路径）、
  `expect_exit`（默认 0）、`expect_stdout_contains`、`expect_stdout_not_contains`
- `signoff`：`required`、`by`、`at`、`decision`、`comment`

### auto 用例

明确机械、可由命令判定的验收项标 `mode: auto` 并给出 `checks`：

```yaml
- id: UAT-0042
  priority: must
  ac_ids: [AC-1]
  title: 契约包可独立导入
  mode: auto
  checks:
    - run: uv run python -c "import app.contracts"
      cwd: backend
    - run: uv run pytest tests/contracts/test_boundaries.py -q
      cwd: backend
  expected: 导入成功；边界测试通过
```

- 检查命令在代码仓库里执行（`cwd` 相对代码根）；环境变量 `DEVOPS_DATA_ROOT`、`DEVOPS_CODE_ROOT`
  对命令可见，需要引用数据时用 `$DEVOPS_DATA_ROOT`，不要写死路径。
- 命令随 UAT 定义在计划评审时 hash 冻结；评审后改动命令会使评审失效。
- `uat-run` 在 `acceptance` 阶段逐条执行，在 `requirements/REQ-xxxx/uat-reports/<时间戳>/` 写出：
  每条用例一份 `UAT-xxxx.md`（预期、检查明细、输出末尾）、每条检查的完整日志 `UAT-xxxx-NN.log`、
  索引 `report.md`；并把结果、证据和报告路径写回 `uat.yaml`。
- 检查全部通过 → `executed`（待确认）；有检查失败 → `failed`。两者都必须有证据且报告存在。
  `passed` 只能由 human 记录（`uat-result` 或管理台），手工命令不能写 `executed`。
- 已由 human 标记 `passed` 的用例不会被 `uat-run` 覆盖（即使 `--force`）；`executed` 的用例
  默认跳过，`--force` 可重跑。签收时 CLI 会列出仍处于 `executed` 的用例及其报告。

## defect.yaml

- `id`、`title`、`status`、`severity`、`priority`
- `requirement_id`、`uat_case_id`、`environment`
- `steps`、`expected`、`actual`、`root_cause`
- `fix_commit`、`retest {status, by, at, comment}`
- 软删除：`deleted_at`、`deleted_by`、`delete_reason`；默认列表隐藏，记录保留用于审计
- `status` 取值与流转规则见 `references/playbooks/defect.md`；`retest` 在关闭时为
  `passed`（必须由 human 记录），在从 `fixed` 重开时为 `failed`

## event

```yaml
id: EVT-000001
entity: REQ-0001
type: status_changed
from: draft
to: review
actor: {type: human, name: user}
at: "2026-12-12T10:10:00+08:00"
note: "..."
refs: {commit: null, task: null, defect: null}
```

事件只增不改；ID 全局唯一，归档条目里的 ID 不会被重新分配。

## 已知限制

- `yaml.safe_dump` 回写会丢失 YAML 注释；叙述性内容请放 Markdown 或 `notes`。
- `devopsctl` 需要 PyYAML 与标准库 `sqlite3`；Git 钩子使用系统 `python3`。
- `generated/index.sqlite` 是从 YAML 生成的读模型，按文件 mtime/size 增量刷新；它损坏、缺失或
  落后时会自动重建，也可用 `devopsctl index-rebuild` 手动重建。不要手工编辑或备份它。
- `req-update` / `plan-update` / `uat-update` 只接受允许的字段 patch（需求内容、计划任务、
  UAT 用例定义），自动维护 `updated_at` / `revision` 并追加 `*_updated` 事件；状态与结果字段仍走
  专用门禁命令。
- 数据根的 Git 仓库没有远端；备份靠管理台归档（见 `service.md`）或外部手段。
