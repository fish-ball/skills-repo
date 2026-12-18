# PLAN-0001: 需求/计划文档化与 7 态工作流

- 状态：implemented（META 机制、状态迁移与验证已完成；业务补档按 REQ 单独进行）
- 来源：`devops/meta/adr/ADR-0002-requirement-plan-workflow.md`
- 范围：DevOps 元工程（META）机制、迁移工具与状态模型
- 非目标：不改变业务 API/数据库；不包含业务需求补档；不为 DevOps 自身改造新建业务 REQ
- 业务补档：存量 REQ 的 `requirement.md` / `plan.md` / UAT 补档属于业务工作，
  不在本计划内；每条 REQ 单独用 Claude Plan 模式规划，走各自的
  `plan.yaml` / `plan.md` 与 `Refs: REQ-xxxx` 提交。

## 1. 目标

1. 每个需求拥有可评审的 `requirement.md` 与 `plan.md`；
2. `draft -> ready` 成为 human 计划评审门禁，评审对象包含需求正文、实施计划、
   UAT 用例定义；
3. 需求状态收敛为 7 态，并与看板列一一对应；
4. 文档与 UAT 用例定义 hash 冻结，变更必须重新评审；
5. 存量需求完成状态迁移与资料补档，必要时允许打回重做。

## 2. 交付物

```text
devops/
├── config.yaml                         # 7 态、流转、看板、roles、DoR/DoD
├── schemas/{requirement,plan,uat}.schema.json
├── templates/{requirement.md,plan.md,requirement.yaml,plan.yaml}
├── scripts/devopsctl.py                # plan-submit / plan-review / 门禁 / 迁移
├── tests/                              # 状态机、hash、覆盖、评审测试
├── service/
│   ├── app/{store.py,main.py}          # 文档读取、评审 API
│   ├── static/js/core/markdown.js      # 最小 Markdown 渲染器（无后端依赖）
│   ├── static/js/views/{board.js,requirement-detail.js}
│   └── tests/test_api.py
└── meta/
    ├── adr/ADR-0002-requirement-plan-workflow.md
    └── plans/PLAN-0001-requirement-plan-workflow.md
```

## 3. 工作分解

### A. 元工程基础（`Refs: META`）

| ID | 任务 | 主要文件 | 验收 |
|---|---|---|---|
| M01 | 状态机与配置收敛为 7 态 | `config.yaml`、`devopsctl.py` 常量/流转 | 状态、流转、看板列一一对应；blocked/cancelled 可回退 |
| M02 | 文档模型、schema 与模板 | `schemas/*.json`、`templates/*` | `document`/`review`/`approval`/`ac_ids` 字段可校验；模板可生成合法 YAML |
| M03 | `plan-submit` / `plan-review` / 文档门禁 | `devopsctl.py`、`devops/tests/` | 缺文档、缺 UAT、AC 未覆盖、hash 不匹配均被拒绝；review 仅 human |
| M04 | 服务端读取与评审 API | `service/app/store.py`、`service/app/main.py` | `GET /docs/{doc}`、`POST /plan/submit`、`POST /plan/review`；actor 服务端绑定 |
| M05 | 最小 Markdown 渲染器与详情页页签 | `static/js/core/markdown.js`、`views/requirement-detail.js`、`style.css` | 支持标题/列表/代码/表格/链接；禁止原始 HTML；无新后端依赖 |
| M06 | 看板列与状态徽标 | `views/board.js`、`core/ui.js`、`style.css` | 7 列来自 config；默认隐藏 BLOCKED/CANCELLED；卡片显示计划/UAT 徽标 |
| M07 | 一次性状态迁移工具 | `devopsctl.py` 或 `meta/migrations/` | `--dry-run` 默认；映射 `uat→acceptance`、`accepted→done`；追加迁移事件；幂等 |
| M10 | 文档、skill、命令同步 | `devops/README.md`、`service/README.md`、`meta/README.md`、`.claude/skills/quant-devops/SKILL.md`、`.claude/commands/devops-*.md`、`CLAUDE.md` | 文档与 CLI/UI 一致；命令清单无旧状态 |
| M11 | 迁移窗口与 strict 切换 | `config.yaml`、`devopsctl.py` | 存量 `acceptance`/`done` 先 warn；补档完成后切 error；`legacy` 标记可移除 |
| M14 | 元工程/业务边界约束 | `devopsctl.py` commit-msg、`devops/tests/`、`.claude/skills/quant-devops`、`.claude/commands/devops-plan.md`、`CLAUDE.md` | META/业务混合提交被拒；Meta 计划不得包含业务补档任务；业务计划走 Claude Plan 模式 |

### B. 状态迁移（META 数据迁移，不是业务需求）

| ID | 任务 | 主要文件 | 验收 |
|---|---|---|---|
| M08 | 执行迁移 | `devops/requirements/*/{requirement.yaml,events/}` | 7 个 `uat→acceptance`、1 个 `accepted→done`；事件可追溯；历史事件不改 |
| M09 | 迁移后校验 | 全仓库 | `validate --all`、`check` 通过；board 列与状态一致 |

> M08/M09 是 7 态模型的**数据迁移操作**，不是业务需求；不进入看板、不创建
> `plan.yaml`/`uat.yaml`。因为改动 `devops/requirements/`，提交必须引用 REQ，
> 不得使用 `Refs: META`，也不得与 META 代码提交混合。
>
> 建议单独提交：
> `chore(devops): migrate requirement statuses to 7-state workflow`
> 提交时按迁移工具输出的受影响 REQ 引用；不要在 Meta 计划里固化业务 REQ 任务清单。

### C. 业务补档（不在本计划范围）

存量 REQ 的文档、计划与 UAT 补档属于**业务工作**，不写入本 META 计划的任务表：

- 每条 REQ 用 Claude Plan 模式单独规划，产物落该 REQ 的
  `plan.yaml` / `plan.md`，走 `plan-submit` + human `plan-review`；
- 补档内容包括该 REQ 的 `requirement.md`、`plan.md`、任务 `ac_ids`、
  UAT 覆盖与评审记录；
- 提交引用 `Refs: REQ-xxxx`，不得混入 `Refs: META`；
- 补档不成立时按该 REQ 的流转打回（如 `acceptance → in_progress → draft`）；
- 本计划只提供工具、门禁与迁移能力，不拥有、不跟踪这些业务任务。

> META 计划可以列出“业务后续动作”作为提示，但不能把它们写成自己的任务、
> 不能替业务 REQ 做计划，也不能使用 `plan.yaml`/`uat.yaml` 承载。

### D. 验证与收口（`Refs: META`）

| ID | 任务 | 验收 |
|---|---|---|
| M12 | 自动化验证 | `devops/tests`、`devops/service/tests`、`verify.sh` 全绿 |
| M13 | 手工验收与收口 | 看板 7 列/默认隐藏、文档页签、计划评审按钮、hash 变更拦截、迁移事件；更新 `meta/CHANGELOG.md` |

## 4. 实施顺序

0. M14：边界约束已在方案阶段完成（commit-msg + harness 文档），后续保持。
1. M01-M02：先改配置、schema、模板，不启用 strict 门禁。
2. M03-M06：实现 CLI、服务 API、Markdown 渲染、看板与详情页。
3. M07：实现迁移工具，dry-run 校验映射。
4. M08-M09：执行状态迁移并提交（REQ 引用，不带 META）。
5. M10-M13：更新文档/skill/命令，切换 strict，跑完整验证。
6. 存量 REQ 补档由各 REQ 单独用 Claude Plan 模式规划；不在本 META 计划执行。

## 5. 关键门禁

`draft -> ready`（human）：

- `requirement.md`、`plan.md` 存在且非空；
- 计划含关键章节；
- 任务有 `files`、`acceptance`、`ac_ids`，依赖无环；
- 每个 AC 至少被一个任务覆盖；
- `uat.yaml` 至少一条 must，且每个 AC 被覆盖；
- `plan.review.status=approved`，三份 hash 匹配；
- actor 为 `human:`。

`acceptance -> done`（human）：

- 所有任务 done；
- must UAT 全 passed；
- `signoff.decision=accepted`；
- 无未关闭 S1/S2；
- 文档/计划 hash 未漂移。

## 6. 验收清单

- [ ] `config.yaml` 的 7 个状态与 7 个看板列一一对应；
- [ ] 默认看板显示 DRAFT/READY/IN PROGRESS/ACCEPTANCE/DONE，可切换显示 BLOCKED/CANCELLED；
- [ ] `plan-submit`/`plan-review` 可用，review 仅 human；
- [ ] 文档缺失、UAT 缺失、AC 未覆盖、hash 漂移均能拦截；
- [ ] 详情页可读 `requirement.md` 与 `plan.md`，可看到评审状态与 hash；
- [ ] 7 个 `uat→acceptance`、1 个 `accepted→done` 迁移完成并产生事件；
- [ ] META 计划与业务补档计划分离，无混合提交；
- [ ] commit-msg 拒绝 META/业务混合路径；Meta 计划不含业务补档任务；
- [ ] `verify.sh`、`devopsctl check --strict` 全绿；
- [ ] `meta/CHANGELOG.md` 记录完成项。

## 7. 风险与对策

| 风险 | 对策 |
|---|---|
| META 计划与业务补档混在一起 | META 计划只留工具/迁移；业务补档按 REQ 单独用 Claude Plan 模式规划，提交引用 REQ |
| 状态迁移改动业务路径，与 META 提交边界冲突 | 迁移作为单独数据操作提交，引用 REQ，不带 `Refs: META` |
| 存量 7 个 acceptance 因缺文档无法 done | 迁移窗口先 warn；试点后批量补档；必要时打回 |
| 文档 hash 因换行/尾随空格漂移 | 统一 LF、去尾随空白、保留末尾换行；hash 规则写进文档与测试 |
| Markdown 子集不够用 | 先支持文档所需语法；需要完整 CommonMark 时另做 vendored 解析器 |
| 计划评审增加流程摩擦 | 先试点 REQ-0003，再批量；评审记录可复用模板 |
| 状态迁移遗漏历史 | 只改当前 YAML 状态，历史 events 不动；迁移脚本幂等并输出清单 |

## 8. 提交边界

- META 提交：`devops/config.yaml`、`devops/scripts/`、`devops/schemas/`、
  `devops/templates/`、`devops/service/`、`devops/meta/`、`.claude/`、`CLAUDE.md`。
- 业务提交：`devops/requirements/` 下的状态迁移与补档，引用各自 `REQ-xxxx`。
- 不允许 `Refs: META` 的提交包含业务路径；迁移提交必须带 REQ 引用。
