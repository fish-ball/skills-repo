---
name: devops-flow
description: 文件化的交付流程：需求 → 计划 → 任务 → UAT → 缺陷 → 发布，全程可追溯、人工把关。 凡是要新建或修改需求、写实施计划、开始或结束一段业务代码实现、执行或记录 UAT、 记录缺陷、准备提交、查看看板与追溯链，先加载本 skill，用 scripts/devopsctl.py 操作， 不要手改数据文件。用户提到 REQ-xxxx / TASK-xxxx / UAT-xxxx / BUG-xxxx、「需求」「计划」 「验收」「缺陷」「签收」「发布」「看板」时都必须使用；即使没提这些词，只要在做业务功能改动， 也先用它确认是否已有需求、处于哪个状态。
---

# devops-flow

一套不依赖具体项目的交付流程：需求、计划、任务、UAT、缺陷、事件都是数据根里的
YAML/Markdown 文件（唯一事实源），`devopsctl` 负责校验、门禁、事件与提交。数据根
`generated/index.sqlite` 只是可丢弃、可重建的派生读模型，用来加速查询，不是事实源。
计划评审、UAT 通过、验收签收、缺陷关闭与「不修复」只能由 human 执行。

## 制品契约

| 内容 | 位置 | 入库 |
|---|---|---|
| 方法（CLI、模板、schema、流程文档、可选管理台、品牌图标） | 本 skill 目录 | 是（随 skill 分发） |
| 数据（需求、计划、UAT、缺陷、事件） | 数据根，代码仓库之外 | 否，数据根自带 Git 仓库 |
| 派生读模型 | 数据根 `generated/index.sqlite` | 否，gitignore；可随时 `index-rebuild` 重建 |
| 项目配置（scope、路径分类、验证命令、元工程边界） | 数据根 `config.yaml` | 否 |
| 数据根位置 | 代码仓库的本地 `git config devops.dataRoot` | 否 |
| 提交钩子 | `git rev-parse --git-path hooks` | 否，由 `install-hooks` 生成 |

代码仓库里与本流程有关的只有本 skill 目录。数据根的解析顺序：`DEVOPS_DATA_ROOT` →
`git config devops.dataRoot` → 报错。

下文 `devopsctl` 指本 skill 的 `scripts/devopsctl.py`；在代码仓库里这样调用：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py <command> ...
```

## 开始前

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py where
```

- 还没接入（提示未配置数据根）：`devopsctl init --project <key> --data-root <path>`。
  它建数据根与数据仓库、写 git config、装 `commit-msg` 钩子。数据根必须在代码仓库之外。
- 接入后先填数据根 `config.yaml`：`commit.scopes`、`paths.business` / `paths.meta`、
  `verification.commands`、`meta` 边界。这是唯一需要按项目写的内容。

## 流程

状态：`draft → review → in_progress → acceptance → done`，另有 `abandoned`（废弃）。

| 阶段 | 动作 | 谁 |
|---|---|---|
| 需求池 | `req-new`，补齐 `requirement.md` | Agent |
| 挑选与澄清 | `transition --to review`（无门禁），澄清需求，写 `plan.md`、`plan.yaml`、`uat.yaml` | Agent |
| 提交评审 | `plan-submit`（需求须在评审中） | Agent |
| 计划评审 | `plan-review`；通过后需求自动进入 `in_progress` | **human** |
| 实现 | `task-set`，提交带 `Refs` | Agent |
| 验收 | `transition --to acceptance`，`uat-run` 执行 auto 用例并出报告 | Agent |
| 验收 | 执行不涉及界面的用例，写验收报告 `acceptance.md` | Agent |
| 验收 | 读验收报告并逐条确认；亲自执行涉及界面或不适宜自动运行的用例 | **human** |
| 完成 | `signoff` | **human** |
| 完成 | `transition --to done`（签收之后） | Agent（按 owner 指示） |

铁律：

1. 没有 `REQ-xxxx` 不写业务代码；需求先过 human 计划评审才能进入 `in_progress`。
2. 任务标 `done` 必须有 `commit` 或 `evidence`。
3. Agent 不能评审计划、不能给 UAT 打 `passed`、不能签收、不能关闭缺陷或标记缺陷「不修复」。
   `mode: auto` 的机械用例只能由 `uat-run` 执行：检查全过只进入 `executed`（待确认）。
   不涉及界面的验收用例由 Agent 实际跑一遍并写验收报告（`references/playbooks/uat.md`）；
   human 只亲自执行涉及可操作界面或明确不适宜自动运行的用例。
   缺陷做到 `fixed`（已修复 · 待验证）为止，之后由 human 验证并关闭或重开。
4. `events/` 只增不改；数据文件不手改，一律经 `devopsctl`。
5. `done` 是终态；`land` 只记录可选的 commit/tag。
6. 状态流转（`transition`）可以由 Agent 按用户在对话中的明确指示执行：用户说「验收」
   「打回」「重开」等，就替他流转到位。打回、恢复、签收后完成与重开，Agent 执行时必须带
   `--instructed-by human:<name>` 记录指示人；human 专属的只有计划评审、UAT `passed`、
   签收、关闭缺陷与「不修复」。

细节看 `references/workflow.md`（状态机、门禁、回退、提交规范），字段看
`references/data-contract.md`。

## Playbook

用户用 `/devops-flow <name> [参数]` 调用时，按对应文件执行；用户没点名时按意图选。

| 意图 | 文件 |
|---|---|
| 新建需求 | `references/playbooks/new.md` |
| 写实施计划并提交评审 | `references/playbooks/plan.md` |
| 生成 / 执行 UAT、记录验收结果 | `references/playbooks/uat.md` |
| 记录、修复、验证、关闭缺陷 | `references/playbooks/defect.md` |
| 看板、门禁与追溯（只读） | `references/playbooks/status.md` |
| 记录发布信息 | `references/playbooks/release.md` |
| 只读审计 | `references/playbooks/audit.md` |

## 提交规范

```text
<type>(<scope>): <subject>

Why: <为什么>
What: <做了什么>

Refs: REQ-xxxx, TASK-xxxx
```

- type：`feat|fix|docs|refactor|test|chore|perf|build|ci|revert`；subject ≤72 字符，不加句号。
- 业务路径（`paths.business`）的提交必须带 `REQ-xxxx` 或 `BUG-xxxx`。
- 元工程路径（`paths.meta`：工具、harness、流程文档）用 `Refs: META`；两类路径不能混在一个提交里。
- 禁止 `git commit --no-verify`、强推主分支。

## 元工程边界

流程自身（本 skill、harness、流程文档）的迭代**不进**需求管理：不建 `REQ-xxxx`、
`plan.yaml`、`uat.yaml`，在 skill 的 `CHANGELOG.md` 记一条，提交用 `Refs: META`。
需要计划时用 Plan 模式，产物放 `references/meta/plans/PLAN-xxxx.md`。
哪些模块 / slug / epic 算元工程由数据根 `config.yaml` 的 `meta` 决定。

## 检查与紧凑查询

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py check --strict --quiet  # 提交前必须通过；--quiet 只出问题/OK
python3 .claude/skills/devops-flow/scripts/devopsctl.py verify                 # 数据校验 + 项目验证命令
python3 .claude/skills/devops-flow/scripts/devopsctl.py board --json
python3 .claude/skills/devops-flow/scripts/devopsctl.py brief REQ-xxxx         # 状态/门禁缺口/下一步命令，默认 5 条事件
python3 .claude/skills/devops-flow/scripts/devopsctl.py brief REQ-xxxx --json
python3 .claude/skills/devops-flow/scripts/devopsctl.py trace REQ-xxxx --events 5
python3 .claude/skills/devops-flow/scripts/devopsctl.py index-rebuild          # 重建派生索引（一般不需要）
```

不要为了让检查通过而改状态或放宽校验。

## 少读少写的约定

- 先跑 `brief REQ-xxxx`（或 `brief BUG-xxxx`）拿到状态、门禁缺口和下一步命令；不要为了看状态
  反复 `trace` 或通读 `plan.yaml` / `uat.yaml`。`trace --events N` 可限制事件条数。
- 改 YAML 时优先只提交变更字段，不要先读整份文件再整份回写：
  - `req-update --requirement REQ-xxxx --patch '{"non_goals": [...], "acceptance_criteria": [...]}'`
  - `plan-update --requirement REQ-xxxx --patch '{"approach": "...", "tasks": [...]}'`
  - `uat-update --requirement REQ-xxxx --patch '{"cases": [...]}'`
  - `--patch` 支持 JSON 字符串、`@文件`、`-`（标准输入）；也可用 `--patch-file`。
  - 状态、评审、签收、结果仍走专用命令（`transition`、`plan-submit`/`plan-review`、
    `task-set`、`uat-result`、`signoff` 等），patch 命令会拒绝这些受保护字段。
- 叙述文档 `requirement.md` / `plan.md` 直接在需要创作或修订时编写；日常状态查询不读它们。

## 可选：Web 管理台

同一份数据的 Web 前端（看板、需求详情、任务 / UAT / 缺陷操作、校验、Git 状态），部署为常驻服务。
它是 `assets/service/` 的副本，自身不存状态，写操作全部委托 `devopsctl`。
部署、身份绑定、归档与版本漂移见 `references/service.md`。不部署不影响流程。

## 禁止项

- 未完成计划评审就进入 `in_progress` 或写业务代码；
- Agent 自评计划、自签 UAT / 验收；绕过 `uat-run` 手写 auto 用例结果；
- 修改已评审文档后绕过 hash 重新评审；
- 编辑 `events/` 历史；
- 无 `Refs` 提交、`--no-verify`、强推主分支；
- 在数据根里写密码、API Key、Cookie、私钥。