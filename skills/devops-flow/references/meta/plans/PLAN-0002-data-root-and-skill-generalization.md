# DevOps 数据迁出工作区 + 泛化为可独立分发的 skill

## Context

现状：`devops/` 是工作区仓库里的一个目录（440 个跟踪文件），既是**方法**（`devopsctl.py`、schema、模板、Web 管理台、Git hooks）又是**数据**（需求、计划、UAT、缺陷、事件）。这带来三个问题：

1. 业务代码与流程数据绑在同一个仓库，提交时必须做「元工程 / 业务路径」分流，钩子与校验都依赖硬编码路径（`META_PATH_PREFIXES`、`BUSINESS_PATH_PREFIXES`、`DEFAULT_COMMIT_SCOPES` 写死 `backend/`、`ledger` 等）。
2. `quant-devops` skill 假定服务的是本项目（路径、scope、边界文案都是 quant 专用），无法直接拿到别的项目复用。
3. 数据占工作区仓库历史，且要求「先提交数据才能在代码提交里引用 REQ」。

目标：把**数据**移到数据区 `/data/app/devops`（独立 Git 仓库，脱离工作区仓库管理）；把**方法**收敛成一个不预设项目的通用 skill（CLI + 流程 + 模板 + 可选管理台），装上 skill 就能用；工作区仓库里与 DevOps 有关的只剩 skill 目录本身。

已确认的选择：数据落 `/data/app/devops`；数据区自建 Git 仓库并由 `devopsctl` 自动提交；管理台随 skill 打包为可选组件；存量 `devops/` 全部迁走并从仓库删除；数据根随服务全息包归档；工作区接线砍到最少（不要指针文件、不要 commands / agent、不要入库的 hooks）。

基线（迁移前，`validate --all --strict` 与 `check --strict` 均通过）：需求 20、计划 20、UAT 20、缺陷 1、事件 229；归档占用 REQ-0001 / REQ-0002 与 21 个事件 ID。

skill 名定为 `devops-flow`。

## 目标形态：制品契约

**A. Skill 包（方法，代码）** `/workspace/.claude/skills/devops-flow/`

```text
devops-flow/
├── SKILL.md                    # 入口：触发场景、制品契约、命令、流程骨架、playbook 路由；不出现项目词
├── CHANGELOG.md                # skill 自身迭代记录（承接 devops/meta/CHANGELOG.md）
├── scripts/
│   ├── devopsctl.py            # CLI：init / where / validate / check / verify / install-hooks / 业务子命令
│   ├── deploy_service.sh       # 可选管理台部署
│   └── migrate_data.py         # 一次性迁移：<repo>/devops → 数据区
├── assets/
│   ├── defaults/config.yaml    # 方法默认值：状态机、角色、文档、ID、看板、uat.auto
│   ├── templates/              # requirement/plan/uat/defect/event 模板
│   ├── schemas/                # JSON Schema
│   └── service/                # 可选 Web 管理台：app/ static/ start.sh
├── references/
│   ├── workflow.md             # 状态机、门禁、角色、提交规范
│   ├── data-contract.md        # YAML 字段契约、事件、hash 冻结
│   ├── playbooks/{new,plan,uat,defect,status,release,audit}.md
│   ├── service.md              # 管理台部署与身份绑定
│   └── meta/{plans,adr}/       # 元工程历史计划与 ADR
└── tests/                      # CLI 与服务自测，跑在临时数据根上（不依赖真实数据）
```

**B. 数据区（落盘，数据）** `/data/app/devops/`（独立 Git 仓库）

```text
config.yaml                     # 只放项目相关：project、commit.types/scopes、paths.meta/business、
                                # meta 禁入规则、board.columns、wip_limits、verification.commands、
                                # data_repo.auto_commit
requirements/REQ-xxxx-slug/{requirement.md,plan.md,requirement.yaml,plan.yaml,uat.yaml,uat-reports/,events/}
defects/{BUG-xxxx.yaml,events/}
adr/ releases/ risks/
meta/archive/                   # REQ-0001/0002，CLI 仍读它做 ID 占用
generated/                      # gitignore
README.md
```

**C. 工作区接线（最小）**

| 内容 | 位置 | 入库 |
|---|---|---|
| skill | `.claude/skills/devops-flow/` | 是 |
| 数据根位置 | 本地 git config `devops.dataRoot` | 否 |
| 提交钩子 | `git rev-parse --git-path hooks`（通常 `.git/hooks/`） | 否 |
| 项目身份与规则 | 数据根 `config.yaml` | 否 |

- `devopsctl init --project <key> --data-root <path>` 一次做完：建数据区骨架、建数据仓库、写 `git config devops.dataRoot`、装 `commit-msg` 钩子（`--no-git` / `--no-hooks` 可关）。
- 钩子由 `devopsctl install-hooks` 生成，带 managed-by 标记；默认只装 `commit-msg`（`Refs` 校验），`--with-pre-push` 才装验证闸门；目标文件已存在且不是本 skill 生成的则拒绝覆盖。不再设 `core.hooksPath`，仓库里不再有 `.githooks/`。
- 从仓库删除：`.githooks/`、`.claude/commands/devops-*.md`、`.claude/agents/devops-manager.md`、`.claude/skills/quant-devops/`、`devops/`。原来的 `/devops-*` 命令与 `devops-manager` 角色由 skill 的 `references/playbooks/` 承接（`/<skill> new|plan|uat|defect|status|release|audit`）。
- 文档只留指针：`CLAUDE.md` 的「项目管理」压到 3 行（走 skill；数据在数据区；评审 / UAT / 签收 / 缺陷关闭只能由 human），角色表与文档同步表去掉 `/devops-*` 与 `devops-manager`；`README.md` 服务段压到 3 行；`.gitignore` 删掉 devops 规则。

## 实施步骤

### 1. 建 skill 骨架并搬代码

- `devops/scripts/devopsctl.py` → `scripts/`；`devops/tests/`、`devops/service/tests/` → `tests/`；`devops/schemas/`、`devops/templates/` → `assets/`；`devops/service/{app,static,start.sh}` → `assets/service/`；`devops/meta/{CHANGELOG.md,plans,adr}` → skill 根与 `references/meta/`。`install_git_hooks.sh`、`verify.sh` 不搬（功能并入 `devopsctl install-hooks` / `verify`）。
- 搬完即 `grep -rniE "quant|ledger|market|个人投资" .claude/skills/devops-flow`，残留的项目词全部清掉（CLI 常量、默认 scope、SKILL/参考文案、管理台文案）。

### 2. 泛化 `devopsctl.py`（复用现有函数，只改解析与配置来源）

- **路径解析**：把 43–48 行的模块常量（`ROOT` / `DEVOPS_DIR` / `REQUIREMENTS_DIR` / `DEFECTS_DIR` / `CONFIG_PATH`）换成惰性 `resolve_roots()`：
  - `CODE_ROOT`：`DEVOPS_CODE_ROOT` → `git rev-parse --show-toplevel` → 脚本位置上溯；
  - `DATA_ROOT`：`DEVOPS_DATA_ROOT` → `git -C CODE_ROOT config --get devops.dataRoot` → 报错并提示 `devopsctl init`。
  - 校验器 5 处 `path.relative_to(ROOT)`、uat-run 的 `report_dir.relative_to(ROOT)`、`archived_*()`、`_scan_secrets()`、事件与缺陷写入目录改用 `DATA_ROOT`；`_execute_check()` 的 `cwd` 仍是 `CODE_ROOT / cwd`（检查在代码仓库里跑），并向子进程导出 `DEVOPS_DATA_ROOT` / `DEVOPS_CODE_ROOT`。
- **配置分层**：`load_config()` = 深合并 `assets/defaults/config.yaml` 与 `<DATA_ROOT>/config.yaml`。`is_meta_path()` / `is_business_path()` 改读 `paths.meta` / `paths.business`，`META_REF` 改读 `commit.meta_ref`；`DEFAULT_COMMIT_SCOPES` 换成通用集合。所有 CLI 实际读取的键保留在项目配置里，装饰性键（`transitions` 等 CLI 未读的）从项目配置删掉。
- **数据仓库自动提交**：新增 `_commit_data(actor, summary)`，每个写命令成功后若 `<DATA_ROOT>/.git` 存在且 `data_repo.auto_commit: true`，执行 `git -C <DATA_ROOT> add -A && git commit`（消息 `devopsctl <command>: <entity> <summary>`）；失败只告警，不回滚写入。
- **跨进程写锁**：所有写命令（读改写 YAML + 数据仓库提交）先取 `<DATA_ROOT>/.lock` 上的 `fcntl.flock`。Agent 的 CLI 与管理台是两个进程，今天只在服务内有 `_WRITE_LOCK`，CLI 同时写会丢更新，两个自动提交还会撞 `index.lock`；加锁后两边串行，进程退出即释放。
- **子命令调整**：
  - 新增 `init`（`--project`、`--data-root`、`--no-git`、`--no-hooks`、`--with-pre-push`）：从 assets 生成数据区骨架与项目配置，数据区 `git init` + 初始提交，写 git config，生成钩子；
  - 新增 `where`（打印代码根、数据根及来源、数据仓库状态、已装钩子、项目名）；
  - 新增 `verify`：devops 校验 + `verification.commands` 里的项目验证命令（替代 `verify.sh`）；
  - `install-hooks` 改为把钩子写进 `git rev-parse --git-path hooks`；
  - `validate --staged` 删除（数据不再进工作区暂存区）。
- **自测去耦**：`tests/` 目前直接 `load_repo()` 读真实数据、服务测试写死 `REQ-0003`；改为在临时目录 `devopsctl init` 出数据根并造最小 fixture，测试前设 `DEVOPS_DATA_ROOT` / `DEVOPS_CODE_ROOT`。

### 3. 迁移数据

- `scripts/migrate_data.py`：把 `devops/{requirements,defects,adr,releases,risks,meta/archive}` 与各 README 复制到 `/data/app/devops/`；把 `devops/config.yaml` 转成项目配置（只留项目键）；在数据区 `git init` 并提交初始导入；写 `git config devops.dataRoot /data/app/devops`。
- 复制后先按「验证」一节核对计数与校验，再在下一步的提交里 `git rm -r devops`。
- 文档正文 hash 不变，评审与批准记录继续有效；`uat.yaml` 的 `report` / `evidence` 本来就相对需求目录，无需改写。

### 4. 清空工作区接线，只留文档指针

- 删除 `.githooks/`、`.claude/commands/devops-*.md`、`.claude/agents/devops-manager.md`、`.claude/skills/quant-devops/`、`devops/`；本地 `git config --unset core.hooksPath`，再跑 `devopsctl install-hooks` 生成新钩子（本地动作，不进提交）。
- `CLAUDE.md`：「项目管理」压到 3 行指针，角色表去掉 DevOps 行、快捷命令去掉 `/devops-*`，文档同步表对应行改为 skill；`README.md` 99–105 行压到 3 行；`.gitignore` 删掉 `devops/generated/` 与 uat-reports 的 `!` 规则。
- skill 的 `SKILL.md` 与 `references/` 从现有 `quant-devops/SKILL.md`、`devops/README.md`、`devops/service/README.md`、7 个 `/devops-*` 命令、`devops-manager.md` 改写：命令统一写成 `python3 .claude/skills/devops-flow/scripts/devopsctl.py ...`，流程细节进 `references/playbooks/`，去掉项目专属边界文案（边界规则改为引用项目配置）。

### 5. 管理台改成可移植部署

现状绑死本项目的地方：`start.sh` 与 `install-check` 写死 `$WORKSPACE/backend/.venv/bin/python` 和 `$WORKSPACE/devops/scripts/devopsctl.py`，`store.py` 写死 `/workspace/devops`，`main.py` 写死服务名 `quant-devops`。全部去掉：

- `store.py` 改用 `devopsctl` 的根解析；`/api/git/status` 同时返回代码仓库与数据仓库状态；`/api/health` 增加 `cli`、`data_root`、`stale`。
- `start.sh` / `install-check` 只认 `$APP_DIR/.service/env` 里的 `DEVOPSCTL`、`DEVOPS_DATA_ROOT`、`DEVOPS_CODE_ROOT`、`DEVOPS_SERVICE_NAME`、`DEVOPS_PYTHON`，不再猜 `/workspace` 布局。
- `deploy_service.sh`（`--name` `--title` `--description` `--data-root`（默认取 `devopsctl where`）`--python`）：
  1. 服务不存在时调平台 `POST http://127.0.0.1:8080/services` 登记（`kind=http`、`command: bash .service/start.sh $PORT`、`access_mode: private`、`auto_start: true`）；
  2. 把 `assets/service/{app,static}` 同步到 `/data/app/apps/<name>/`；
  3. 把解析出的 CLI / 数据根 / 代码根写进 `.service/env`，并写 `.service/skill-stamp`（`assets/service` 与 CLI 的内容 hash）；
  4. 解释器：给了 `--python` 就用，否则在 `$APP_DIR/.venv` 建 venv 装 `fastapi uvicorn pyyaml`；
  5. 重启并探 `/api/health`。
- **归档携带数据根**：`archive` 钩子先取数据根写锁，再把数据根（含 `.git`，不含 `generated/`、`__pycache__`）复制进 `$ARCHIVE_STAGING` 的外部树目录；`restore` 钩子在目标数据根不存在时才写回，已存在则原样保留并记一行日志——旧快照永远不覆盖活数据。平台对外部树的打包 / 恢复约定（`ARCHIVE_STAGING` / `RESTORE_ROOT` 的具体布局）要在实现时用一次真实归档验证，不符则改为在登记的 `env` 里声明 `DEVOPS_DATA_ROOT`，让平台按其约定带上该目录。
- 本项目沿用现有登记 `quant-devops`（不改名、不重新登记），`--python /workspace/backend/.venv/bin/python`。
- 管理台是可选件：skill 文档要求先一次性确认服务名 / 标题 / 备注 / 是否启动，再部署（与 `instance-services` 的约定一致）。

### 6. 收口

- 整个变更是一次元工程变更：一个 `Refs: META` 提交（skill + 文档指针 + 上述删除），不建 REQ / UAT；在 skill `CHANGELOG.md` 记一条，并把本计划落到 `references/meta/plans/PLAN-0002-data-root-and-skill-generalization.md`。
- 推送 Skill 库（`skill-workspace-sync push --alias devops-flow`）会覆盖库里的同名 skill 且需要所有者权限，**不自动执行**，交付时单独请你确认。

## 新项目接入：skill 与常驻服务的配合

**定位**：skill 是方法与 CLI（必选，Agent 面向）；常驻服务是同一份数据的可选 Web 前端（人面向），是 `assets/service/` 的一份部署副本，自身不存状态——读走 `devopsctl`，写委托 `devopsctl` 子进程。CLI 与 hooks 从不调用服务，服务挂了不影响流程。

**启动顺序**

1. 拉取 skill 到新项目 `.claude/skills/devops-flow/`；
2. `devopsctl init --project <key> --data-root /data/app/devops`：数据区骨架 + 数据仓库 + git config + `commit-msg` 钩子；
3. 填数据根的 `config.yaml`（`commit.scopes`、`paths.business/meta`、`verification.commands`）——唯一需要按项目写的内容；
4. （可选）`deploy_service.sh --name <svc> --title … --description …`：登记 → 同步 → 写 `.service/env` → 重启 → 探活。

**运行时约定**

| 关注点 | 约定 |
|---|---|
| 状态 | 只有数据根一份；服务不缓存、不落自己的库 |
| 并发 | CLI 写与管理台写都经 `devopsctl`，由数据根 `flock` 串行化；服务内保留现有 `_WRITE_LOCK` |
| 身份 | 管理台写操作绑定平台登录身份，CLI 用 `--actor`；两边写出的事件一致 |
| 版本漂移 | CLI 由服务从 skill 实时 import；服务代码是快照，skill 更新后 `/api/health` 的 `stale` 为真，需重跑 `deploy_service.sh` |
| 故障隔离 | `install-check` 失败只挡服务启动；数据根不可用时服务返回 `data_unavailable`，commit-msg 仍 fail-closed |
| 边界 | 一个服务只服务一个数据根；同实例多项目 = 多个数据根 + 多个服务名 |

**归档**：数据根随服务全息包一起归档（`archive` 钩子复制数据根进归档暂存区，`restore` 钩子只在目标数据根不存在时写回）。服务迁到别的实例时，管理台与数据一起走；同实例恢复不会覆盖现有数据。

## 关键文件

| 作用 | 路径 |
|---|---|
| CLI 改造主战场 | `devops/scripts/devopsctl.py`（43–48、411–442、469–516、695/816/895/992/1049、1402、1638–1660、2502–2520、2810、3051–3075） |
| 服务读模型 | `devops/service/app/store.py`（18–26、161/168/229、267–291、294–310） |
| 自测 | `devops/tests/test_devopsctl.py`、`devops/service/tests/test_api.py` |
| 要删的工作区接线 | `.githooks/`、`.claude/commands/devops-*.md`、`.claude/agents/devops-manager.md`、`.claude/skills/quant-devops/`、`devops/` |
| 要改的文档 | `CLAUDE.md`、`README.md`（99–105）、`.gitignore` |
| 现有方法文档（改写来源） | `.claude/skills/quant-devops/SKILL.md`、`devops/README.md`、`devops/service/README.md`、`devops/config.yaml` |

## 已知影响

- **REQ-0020 的冻结检查会失效**：`uat.yaml` 里 UAT-0043 与另一条 auto 用例的 `run` 写死了 `../devops/requirements/REQ-0020-domain-contracts/requirement.md`（`uat.yaml:82`、`:331` 附近）。`devops/` 删除后强制重跑会失败；该需求已 `done` 且 human `passed`，不影响门禁。不改命令（改了会使评审 hash 失效），在数据区 README 记一条；今后检查用 `$DEVOPS_DATA_ROOT`。
- **钩子不再入库**：新克隆需要重跑一次 `devopsctl init`（或 `install-hooks`）才有 `Refs` 校验；不装钩子时流程仍可用，只是提交规范靠 Agent 自觉与 `devopsctl check`。
- **项目规则从 CLAUDE.md 移到 skill**：详细规则只在 skill 被加载时进上下文，所以 `CLAUDE.md` 的 3 行指针要写清「任何需求 / 计划 / UAT / 缺陷 / 提交操作先加载 skill」。
- **提交钩子依赖数据区**：commit-msg 要读 `/data/app/devops` 与系统 `python3` 的 PyYAML；数据卷不可用时提交会被挡住（保持现有 fail-closed 行为，报错信息写清原因）。
- **管理台短暂重启**：第 5 步重部署期间服务不可用。
- **数据备份改由服务全息包承担**：数据离开工作区仓库后不再随代码仓库一起备份；现在由管理台归档携带数据根（见第 5 步）。归档期间数据根被写锁短暂占用；数据根持续增长会让全息包变大（纯文本，可接受）。
- **工作区仓库不再有 `devops/` 历史入口**：旧记录只能从仓库 Git 历史或数据区查看。

## 验证

1. **skill 自测（去耦后）**：`python3 -m unittest discover -s .claude/skills/devops-flow/tests -v`；`backend/.venv/bin/python -m pytest .claude/skills/devops-flow/tests/service -q`。
2. **独立复用冒烟**：`mktemp -d` 里 `git init` 一个空项目 → `devopsctl init --project demo --data-root <tmp>/data` → `req-new` → 补文档 → `plan-submit` → `plan-review`（human）→ `transition ready` → 任务 `done` → `acceptance` → `uat-run` → human `uat-result` / `signoff` → `done`；确认无 quant 路径假设、数据仓库逐次自动提交、`init` 装出的钩子拒绝无 `Refs` 的提交。
3. **并发写**：同一数据根上并行跑一个 CLI 写命令与一个管理台写请求，两边事件都落盘、数据仓库提交不报 `index.lock`。
4. **迁移后数据一致性**：`devopsctl where`；`validate --all --strict`、`check --strict` 退出码 0；计数仍为需求 20 / 计划 20 / UAT 20 / 缺陷 1 / 事件 229，归档仍占 REQ-0001、REQ-0002 与 21 个事件；`board`、`trace REQ-0020` 输出正常。
5. **数据仓库**：`git -C /data/app/devops log --oneline` 有初始导入；`git -C /data/app/devops status` 干净。
6. **工作区**：`git ls-files` 里与 DevOps 有关的只剩 `.claude/skills/devops-flow/`；`git status` 干净；`git config --get devops.dataRoot` 返回 `/data/app/devops`；`.git/hooks/commit-msg` 存在；用临时消息文件跑 `devopsctl commit-msg <file>`：缺 `Refs` 被拒、合规消息通过。
7. **管理台**：重启后 `curl /api/health`（`stale` 为假）、`/api/board`（7 列）、`/api/requirements/REQ-0020`、`/api/git/status`；改一个 `assets/service` 文件但不重部署时 `stale` 为真。
8. **全量闸门**：`devopsctl verify`（devops 校验 + 项目验证命令：后端 pytest/ruff、前端 typecheck）通过。
9. **归档 / 恢复**：触发一次平台归档，确认全息包含数据根且不含 `generated/`；用临时目录直接跑 `restore` 钩子，验证「目标不存在则写回、已存在则不动」两条路径。

## 实现说明（2026-12-16）

计划里的三处在实现时按平台实际行为调整，记录如下：

- **归档快照的位置**：计划写的是 `archive` 钩子把数据根复制进归档的外部树目录。平台只在
  `restore` 钩子之前恢复 app 树与它自己发现的 `extra/` 树，钩子加进 `extra/` 的内容不会恢复；
  所以快照改放 `app/.service/devops-data/`（`data.tar` + `data.bundle`），由 `restore` 钩子写回。
  平台复制 app 树时会丢掉 `.git`，因此历史用 `git bundle` 携带。
- **CLI 的加载时机**：计划写的是服务「实时 import」skill 的 CLI。实际是进程启动时加载；
  skill 更新后 `/api/health` 的 `stale` 为真，重跑 `deploy_service.sh`（会重启）即可。
- **写锁位置**：锁文件在 `<数据根>/.git/devops-flow.lock`（没有数据仓库时退到 `<数据根>/.lock`），
  不需要写进数据仓库的 `.gitignore`。
- **skill 名**：`devops-as-code` 改为 `devops-flow`。
- **提交**：在分支 `refactor/devops-flow-skill` 上以一个 `Refs: META` 提交落地，未推送 Skill 库。
