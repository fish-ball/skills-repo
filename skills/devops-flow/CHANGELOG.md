# devops-flow 变更记录

本文件记录 devops-flow skill 自身的功能迭代。它们**不是**业务需求，不进入看板、Plan、UAT 或签收。

## Unreleased

### 品牌图标库与管理台图标

- 新增 `assets/brand/` 品牌图标库：应用图标（ico / icns / png 多尺寸）、托盘图标、
  符号 / 字标 / lockup（on-light / on-dark / mono）、横幅与社交分享图、Web 图标与
  `site.webmanifest`；附 `README.md` 说明目录用途与选型规则。
- 管理台接入品牌图标：`assets/service/static/icons/` 提供 favicon（ico / svg / 16 / 32 / 48）、
  apple-touch、Android chrome、safari-pinned-tab、PWA manifest 与 `app-icon.svg`；
  `index.html` 补齐图标链接，页眉 / 抽屉 / 手机顶栏把圆点占位换成应用图标，主题色对齐 `#070B1A`。
- 服务端 `/favicon.ico` 不再返回 204，改为返回品牌 favicon；新增 `/favicon.svg` 与
  `/apple-touch-icon.png` 同源路由，并同样带 `Cache-Control: no-cache`。
- `SKILL.md`、`references/service.md` 同步；自测 CLI 85 项、服务 53 项全部通过。

### 管理台适配移动端

- 手机（≤760px）顶栏只保留菜单 / 当前页标题 / 刷新；主导航、当前用户、服务健康收进左侧
  抽屉，页面顶部空间从约 125px 降到 52px（另含安全区）。
- 看板在手机上改为纵向折叠泳道：同时只展开一个，泳道头 `position: sticky` 浮动且可点击，
  卡片全宽；搜索时若当前泳道无结果会自动切到有结果的泳道。平板 / 窄屏仍保留横向滑动泳道
  与 320px 列宽。
- 列表表格（需求、缺陷、任务、UAT、验收标准、报告、关联缺陷）在窄屏改为卡片式：
  每行一张卡，字段名由 `data-label` 呈现，操作列不再需要横向拖拽。
- 触屏可用性：按钮 / 页签最小 40–44px 点击区，表单控件字号 16px 防止 iOS 聚焦缩放，
  去掉延迟与悬浮态；弹窗变成带安全区的全屏 sheet，toast 贴底并浮在弹窗之上。
- 入口页与 `/static/*` 响应增加 `Cache-Control: no-cache`，服务原地升级后浏览器不会继续
  使用旧 CSS / JS。`index.html` 增加 `viewport-fit=cover`、`theme-color`；CSS 增加安全区、
  粗指针与 `hover: none` 分支。自测：服务 52 项通过。

### 管理台交互与传输优化

- 需求详情文档（`requirement.md` / `plan.md`）改为按页签懒加载，首屏不再同时拉取两份大 Markdown；
  写操作后保留当前页签、滚动位置与表单内容做原位刷新，并防止重复点击。
- 看板、需求列表、缺陷列表新增本地搜索与筛选；需求/缺陷列表超过 50 条时分页。
- 管理台 GET `/api/*` 响应增加 `ETag` + `Cache-Control: no-cache`（命中 `If-None-Match` 返回 304）；
  新增 `GET /api/metrics` 内存请求耗时统计（分路径 count / avg / p50 / p95 / max）。
- 不启用应用层 gzip：经平台代理时上游压缩响应会触发浏览器 `ERR_HTTP2_PROTOCOL_ERROR`，响应保持明文 + content-length。
- 自测：CLI 85 项、服务 51 项全部通过。

### 派生 SQLite 读模型、紧凑查询与 YAML patch 写命令

- 新增派生读模型 `数据根/generated/index.sqlite`（SQLite，git 忽略、可丢弃、可重建）：
  `load_repo` 先按文件 mtime/size 增量刷新索引再读取，索引损坏/缺失自动重建，SDK 仅用标准库
  `sqlite3`；`devopsctl index-rebuild` 可手动重建，`DEVOPS_INDEX=0` 可禁用回退文件解析。
- 配置解析按文件 stat 缓存，`check --strict` 不再反复解析 `config.yaml`；`check` / `validate`
  新增 `--quiet` 只输出错误与汇总（无误输出 `OK`）。
- 新增紧凑查询：`brief REQ-xxxx|BUG-xxxx [--json] [--events N]` 输出状态、门禁缺口、下一步命令
  与最近事件；`trace --events N` 限制事件条数；`board --json` 输出精简 JSON。
- 新增结构化写命令 `req-update` / `plan-update` / `uat-update`：以 JSON patch（`--patch` 支持
  字符串、`@file`、`-`；或 `--patch-file`）只更新允许字段，自动维护 `updated_at` / `revision`
  并追加 `*_updated` 事件；拒绝状态/评审/签收/结果等受保护字段。
- 管理台重复读接口因共享索引从约 1.5s/请求降到数十毫秒；服务与 CLI 在写后自动看到最新数据。
- `SKILL.md`、`references/data-contract.md`、playbooks、`references/service.md` 同步；自测
  CLI 85 项、服务 48 项全部通过。

### 不涉及界面的验收用例由 Agent 执行并出验收报告

- `mode: human` 的用例不再一律由 human 亲自执行：不涉及界面的由 Agent 实际跑一遍（真实调用、
  脚本、临时实例、只读副本），结果写进验收报告 `uat-reports/<时间戳>/acceptance.md`。
- 只有涉及可操作界面的前端验收，或明确不适宜自动运行的场合（需要 owner 的真实凭证、真连外部
  系统、破坏性操作等），才由 human 亲自执行。
- 验收报告面向人读：结论、每条用例「做了什么 / 怎么做的 / 结果 / 证据」、需要 human 判断的点、
  风险与未覆盖项；不接受只贴单元测试输出。
- human 专属动作不变：计划评审、UAT `passed`、签收、关闭缺陷、标记「不修复」。
- `SKILL.md`、`references/workflow.md`、`references/playbooks/uat.md`、
  `references/data-contract.md` 同步。

### 状态流转可由 Agent 按人工指示执行

- 需求状态流转（`transition`）不再限制角色：用户在对话里说「验收」「打回」「重开」等，
  Agent 直接替他流转到位。
- 打回、恢复、签收后完成与重开（`review → draft`、`in_progress → review`、
  `abandoned → *`、`acceptance → done`、`done → in_progress`）由非 human 执行时必须带
  `--instructed-by human:<name>`，指示人写进事件的 `refs.instructed_by`；不带会被拒绝。
- human 专属动作不变：计划评审、UAT `passed`、签收、关闭缺陷、标记「不修复」、软删除缺陷。
- `SKILL.md`、`references/workflow.md`、`references/playbooks/uat.md` 同步；自测 79 项通过。

### 需求状态机：READY 并入评审中，blocked / cancelled 合并为废弃

- 需求状态改为 `draft → review → in_progress → acceptance → done`，另有 `abandoned`。
  `ready` 去掉：原先「评审通过后停一站再开工」的状态不再存在。
- 第二泳道 `review`（评审中）承接澄清、调整计划与评审：需求被挑选时从需求池移入（`draft → review`，
  无门禁，agent 或 human）；`plan-submit` 只接受评审中的需求（执行、验收期间的计划修订照旧）。
- `plan-review --decision approved` 通过时，需求若在评审中且门禁通过，直接进入 `in_progress`；
  不通过则不写入任何内容。`review → in_progress` 仍可手动流转，走同一道执行门禁（原 READY 门禁，
  报错前缀改为 `EXECUTE`）。
- `blocked` 与 `cancelled` 合并为 `abandoned`（废弃）：进入需要 `--reason`，原因只保留
  `abandoned_reason` 一个字段；恢复（回 `draft` / `review` / `in_progress`）只能由 human 执行。
- 打回路径调整：`in_progress → review`（human，清掉批准记录）取代 `in_progress → draft`；
  `review → draft` 退回需求池。
- `migrate-status` 扩展：`ready → in_progress`、`blocked` / `cancelled → abandoned`，
  并把旧的 `blocked_reason` / `cancelled_reason` 合并进 `abandoned_reason` 后移除。
- 管理台：泳道改为 DRAFT / REVIEW / IN PROGRESS / ACCEPTANCE / DONE（废弃列默认隐藏）；
  流转按钮与提示、门禁文案同步；批准计划的提示改为「通过后需求自动进入执行中」。
- schema、模板、方法默认配置、`SKILL.md`、`references/workflow.md`、`references/data-contract.md`、
  playbooks 同步。
- 自测：CLI 78 项、服务 47 项，全部通过。

### 发布 playbook 指向项目的版本号规则

- `references/playbooks/release.md` 写明版本号递增由项目约定，位置在数据根 `releases/README.md`；没有约定时按 SemVer。

### 缺陷状态机收敛为 7 态，管理台新增缺陷详情页

- 缺陷状态机去掉 `retesting`（验证中），并入 `fixed`（已修复 · 待验证）：`fixed` 之后由 human 验证，通过 → `closed`，未通过 → `reopened`。`retesting` 不再是合法状态。
- `devopsctl` 新增 `DEFECT_STATES` / `DEFECT_ACTIONS` / `defect_actions()` / `defect_flow()`：每个状态的含义、下一步、负责人与可执行动作只有一个事实源，CLI `trace`、管理台与 API 都读它。
- `defect-set` 补齐门禁：只允许合法流转（报错时列出当前状态能去哪里）；关闭与「不修复」只能由 human 执行（此前 agent 只要在 `--retest-by` 里写一个 human 名字就能关闭）；标记已修复必须带 `fix_commit`；关闭要写验证结论，不修复与重开要说明原因。
- 新增一次性迁移 `defect-migrate`（默认 dry-run，`--apply` 写入并追加 `status_migrated` 事件）：把存量 `retesting` 迁到 `fixed`；校验对未迁移的旧状态给出明确提示。
- schema、方法默认配置、`references/playbooks/defect.md`、`references/workflow.md`、`references/data-contract.md`、`SKILL.md` 同步。
- 管理台：
  - 新增缺陷详情页 `#/defects/{id}`：完整字段、关联需求 / UAT 用例、事件时间线、流转图，以及「当前状态 / 下一步 / 谁来做」指引；只列出合法的下一步动作，需要依据的动作（修复 commit、验证结论、原因）在弹窗里填写。
  - 缺陷列表改为只读总览，新建缺陷收进「新建缺陷」弹窗；需求详情的缺陷页签链接到详情页。
  - 修复暗色主题下的白底输入框：没有 `type` 属性的 `input` 不再落回浏览器默认样式，原生下拉与自动填充跟随暗色主题。
  - `GET /api/defects/{id}` 返回缺陷及上下文、事件、状态指引与可执行动作；`GET /api/config` 增加 `defect_flow`。
- 自测：CLI 72 项、服务 46 项，全部通过。

### 数据迁出代码仓库，方法收敛为 devops-flow skill

- 数据（需求、计划、UAT、缺陷、事件、归档）从代码仓库的 `devops/` 迁到数据根（本项目为 `/data/app/devops`），自建 Git 仓库；`devopsctl` 每次写入后自动提交一条记录，写命令加跨进程写锁。
- `devopsctl` 不再写死项目路径与常量：代码根 / 数据根惰性解析（`DEVOPS_CODE_ROOT` / `DEVOPS_DATA_ROOT` / `git config devops.dataRoot`）；配置 = skill 的方法默认值 + 数据根的项目配置，路径分类、scope、元工程边界、验证命令都来自项目配置。
- 新增 `init` / `where` / `verify` / `stamp` / `lock-run`；`install-hooks` 改为写进 `git rev-parse --git-path hooks`（默认只装 `commit-msg`，`--with-pre-push` 选装）；`validate --staged` 删除。
- 工作区接线减到最少：仓库里与流程有关的只剩 skill 目录；删除 `.githooks/`、`.claude/commands/devops-*.md`、`.claude/agents/devops-manager.md`、`quant-devops` skill 与 `devops/`。
- 管理台改为可移植部署：`deploy_service.sh` 登记 / 同步 / 写 `.service/env` / 重启 / 探活；`/api/health` 增加 `stale`，`/api/git/status` 同时返回代码仓库与数据仓库；归档携带数据根，恢复时不覆盖已有数据。
- 一次性迁移脚本 `scripts/migrate_data.py`；自测去耦（CLI 64 项、服务 40 项，全部跑在临时数据根上）。
- 提交：`Refs: META`

### 管理台：固定列宽与自动验收报告查看

- 列表表格改为固定布局（`table.fixed` + `col-*` 宽度类）：需求列表、验收标准、任务、UAT、缺陷（详情与列表）给编号、状态、优先级、计数、时间、Commit、操作列预留固定宽度，文本列占剩余宽度；容器放不下时整表横向滚动。Commit 列显示短 sha（悬停看全值）；看板卡片与事件时间线的编号不再换行。
- 「UAT / 验收」页签新增「自动验收报告」面板：列出每次 `uat-run`（时间、执行人、结果）；报告在弹窗中查看（渲染后的 Markdown + 按检查点开完整日志），点「查看报告」或用例行的「查看报告与日志」打开，点遮罩、按 Esc 或「关闭」收起，切换页签时自动关闭。
- 逐条报告：用例行入口打开该用例自己的 `UAT-xxxx.md`（只列该用例的日志）；索引 `report.md` 里的逐条链接可在弹窗内跳转。旧运行没有逐条报告时退回索引并定位到该用例章节。
- 状态为 `executed` 的用例行显示「通过 / 失败」确认按钮（只对 human 生效），不再出现手工下拉；其余用例仍用下拉 + 记录。
- UAT 列表的「优先级」列在优先级标签下加同款标签显示执行方式（自动 / 人工），两个标签之间留 5px 间距；标签统一不换行，优先级列加宽到 88px、状态列加宽到 120px，避免 `should` 等标签被截断。
- 新增只读接口 `GET /api/requirements/{id}/uat-reports` 与 `GET /api/requirements/{id}/uat-reports/{run}/{name}`：目录名、文件名按正则白名单校验，文件大小上限 1 MB。
- 服务测试新增 4 项（报告列表与读取、非法路径、接口不能写 `executed`、静态资源断言）。
- 提交：`Refs: META`

### 机械 UAT 自动执行与报告

- `uat.yaml` 用例新增 `mode`（`human` 默认 / `auto`）与 `checks[]`（`run`、`cwd`、`expect_exit`、`expect_stdout_contains`、`expect_stdout_not_contains`）；结果新增 `report`。用例状态新增 `executed`（已自动执行、待人工确认）。schema 与模板同步。
- 新增 `devopsctl uat-run --requirement REQ-xxxx [--case …] [--timeout …] [--force]`：在 `acceptance` 阶段逐条执行 auto 用例的检查，写出 `requirements/REQ-xxxx/uat-reports/<时间戳>/`：每条用例一份 `UAT-xxxx.md`（预期、检查明细、输出末尾）、每条检查的完整日志 `UAT-xxxx-NN.log`，以及索引 `report.md`；并把结果、证据、报告路径写回 `uat.yaml`、追加 `uat_result` 事件。
- 口径：检查全部通过只记录 `executed`，有失败记录 `failed`；`passed` 仍只能由 human 记录（`uat-result` 不能写 `executed`）。human 用例不会被触碰；已由 human 标记 `passed` 的用例不会被覆盖；`executed` 默认跳过，`--force` 重跑。
- auto 用例的命令随 UAT 定义进入 `uat_plan_sha256`，计划评审时冻结；未声明 `mode` / `checks` 的存量用例 hash 不变。
- 门禁：auto 用例由非 human 记录的 `executed` / `failed` 必须有证据且报告文件存在；`signoff` 接受时列出仍处于 `executed` 的用例及报告路径。
- `config.yaml` 新增 `uat.auto`（超时、报告保留行数），`roles.agent_may` 增加 `run_auto_uat`。
- 自测新增 16 项（执行、待确认与失败记录、human 用例不受影响、human 确认不被覆盖、跳过与重跑、阶段门禁、校验、hash 冻结与兼容）。
- 同步 `devops/README.md`、`quant-devops` skill、`/devops-uat`、`CLAUDE.md`。
- 提交：`Refs: META`

### 管理台页签路由与原地刷新

- 需求详情二级页签进入路由：`#/requirements/{REQ}/{tab}`（`requirement` / `plan` / `tasks` / `uat` / `defects` / `events`），支持深链、刷新、前进/后退与新标签页打开；页签改用真实链接。
- 路由新增视图实例 `key` 与 `update(ctx)` 生命周期：同一需求切换页签只切换面板，不重新请求、不重建 DOM、不重置滚动。
- 需求详情与缺陷页的写操作改为静默刷新：不再显示整页加载占位，保留当前页签、面板滚动位置和未提交输入；操作后仍在原页签。
- 顶部「刷新」按钮仍走完整重渲染，显式获取最新数据。
- 服务测试新增页签路由、同视图更新与静默刷新静态回归。
- 提交：`Refs: META`

### 管理台门禁提示友好化

- 服务新增 `app/messages.py`：把 `devopsctl` 的 READY / DONE 门禁报错改写成一句原因加下一步，合并重复项并去掉内部字段名。例如「计划还没有通过评审。请先在「实施计划」页签点击「通过计划评审」，再回来点这个按钮。」
- `POST /api/requirements/{id}/transition` 门禁失败时 `message` 返回友好文案，原始报错保留在 `data.detail`；非门禁错误与其他接口不变。
- 覆盖：计划未提交 / 未评审、文档在提交或评审后被改动、文档 / 计划 / UAT 不完整、任务未完成、must UAT 未通过、缺少签收、未关闭 S1/S2 缺陷。
- 按钮文案未改；计划评审仍需在「实施计划」页签单独操作。
- 服务测试新增 10 项（门禁改写 8 项、过渡接口 2 项）。

### 缺陷软删除

- `devopsctl defect-delete`（仅 human）：写 `deleted_at/deleted_by/delete_reason`，追加 `deleted` 事件；不物理删除文件。
- 服务新增 `POST /api/defects/{id}/delete`；界面缺陷列表增加删除按钮与确认。
- 默认缺陷列表、需求详情和看板 open 计数隐藏已删除缺陷；UAT 引用与 `trace` 审计保留。
- schema/template/README/skill 同步；删除后的 S1/S2 不再阻塞验收门禁。
- 提交：`Refs: META`

### 7 态工作流与计划文档化（实现）

- `config.yaml`：需求收敛为 `draft/ready/in_progress/acceptance/done/blocked/cancelled`，看板 7 列一一对应；新增 `documents` 配置。
- schema/template：新增 `requirement.md` / `plan.md` 模板；`plan.yaml` 增加 `document` / `review` / 任务 `ac_ids`；`requirement.yaml` 增加 `approval` / `documents.legacy`。
- `devopsctl`：新增 `plan-submit`、`plan-review`、`migrate-status`；文档与 UAT 定义 hash 冻结；AC/UAT 覆盖门禁；评审仅 human。
- 服务：新增需求文档 API、计划提交/评审 API；看板列与 7 态一致；需求详情增加文档/计划/任务/UAT/缺陷/事件页签与最小 Markdown 渲染器。
- 状态迁移已应用：7 个 `uat→acceptance`、1 个 `accepted→done`；8 个 `draft` 不变；存量缺文档项标记 `legacy` 并输出警告。
- 验证：`devopsctl` 25 项、服务 19 项；`validate/check --strict` 通过（legacy 警告不计失败）。
- 提交：代码/文档 `Refs: META`；状态迁移数据与后续业务补档单独引用 `REQ-xxxx`。

### 元工程/业务边界收紧

- `devopsctl` commit-msg：`Refs: META` 不得包含业务路径；业务路径必须引用 REQ/BUG；禁止 meta+business 混合提交；纯元工程路径必须使用 `Refs: META`。
- `devops/tests/` 归类为元工程路径。
- 更新 `quant-devops` skill、`/devops-plan`、`devops/README.md`、`devops/meta/README.md`、`CLAUDE.md`：Meta 计划不得包含业务补档任务，业务计划用 Claude Plan 模式落各自 REQ。
- 修正 `test_archived_ids_remain_reserved` 的过期断言。
- 提交：`Refs: META`

### 需求/计划文档化与 7 态工作流（方案）

- 新增 `devops/meta/adr/ADR-0002-requirement-plan-workflow.md` 与 `devops/meta/plans/PLAN-0001-requirement-plan-workflow.md`，确定 7 态、Markdown 文档、计划评审与 hash 冻结方案。
- 本轮只落方案，不修改运行逻辑；待 human 批准 PLAN-0001 后实施。
- 提交：`Refs: META`

### 看板泳道布局与滚动条

- 看板默认隐藏 Blocked / Cancelled 泳道，工具栏复选框可切换，偏好保存在 localStorage。
- 泳道改为等宽占满可用宽度；看板占满视口剩余高度，每个泳道内部独立滚动。
- 顶栏与菜单栏固定在视口上方，主内容区独立滚动。
- 所有页面移除 1600px 居中上限，统一 16px 左右边距，内容按视口宽度铺满。
- 移除顶部「仅管理个人投资业务需求…」说明条，主内容区获得更多垂直空间。
- 全局滚动条改为 hover 显示的窄半透明样式；支持 `overflow: overlay` 的浏览器不占用布局宽度。
- 服务测试新增看板布局与滚动条静态回归。
- 提交：`Refs: META`

### Web 管理台身份绑定

- 新增 `GET /api/me`，从平台反代注入的 `X-Platform-User-Id` / `X-Platform-User-Username` / `X-Platform-User-Nickname` 解析当前登录用户；昵称支持 `utf8.b64.*` 解码。
- 所有 HTTP 写接口忽略请求体 `actor`，统一使用服务端解析身份；无法确认身份返回 `401 unauthenticated`。
- 缺陷关闭时 `retest_by` 固定为当前登录用户，前端移除可编辑的 retest-by 输入。
- Web 前端 Actor 输入框改为只读展示，移除 localStorage 持久化；直连 `127.0.0.1` 使用本地回退 `human:local`。
- 新增身份绑定测试：未认证拒绝写入、伪造 `actor` 被覆盖、平台昵称解码。
- CLI `devopsctl --actor` 仍按本地可信通道处理，不属于本次改动。
- 提交：`Refs: META`

### 环境变量模板权限修正

- 收紧 `.claude/settings.json` 的 env deny 规则，移除 `Edit(.env.*)` / `Write(.env.*)`，避免误伤 `.env.example`；真实 env 文件仍由 `guard_write.py` 拦截。
- 提交：`Refs: META`

### Web 管理台 hash 路由

- 管理台改为无依赖 hash 路由，每个页面独立路径：`#/board`、`#/requirements`、`#/requirements/{REQ}`、`#/defects`、`#/validate`、`#/git`；未知路径显示 404。
- 支持深链、刷新、前进/后退；路由切换自动中止上一页未完成请求、释放事件监听并更新浏览器标题。
- 前端拆分为 `core/`（API、actor、UI）与 `views/`（每页一个 ES 模块），路由表集中在 `static/js/app.js`。
- 看板卡片、需求行、缺陷关联需求改为真实链接，便于打开新标签页。
- 服务测试新增静态入口、路由模块与视图模块检查（9 项通过）。
- 提交：`Refs: META`

## 2026-12-12

### 元工程边界修正

- 明确 DevOps 只管理个人投资业务；自身迭代不进入 `requirements/plan/UAT/board`。
- 原 `REQ-0001`、`REQ-0002` 归档到 `devops/meta/archive/`，不参与门禁与追溯。
- `devopsctl` 新增边界校验：拒绝 `scope.modules` 含 `devops`、slug `devops-*`、epic `EPIC-0002-devops*` 的需求。
- 提交规范新增 `Refs: META`，仅允许元工程路径；业务路径仍要求 `REQ/BUG`。
- 归档元需求 ID（REQ-0001/0002、EVT-000001…）继续保留；业务需求从 REQ-0003 起分配，避免冲突。
- 提交：`Refs: META`

### 常驻 Web 管理台

- 新增 `devops/service/`：FastAPI API + 静态看板/需求详情/缺陷/校验/Git 状态。
- 平台服务 `quant-devops`，私有访问，端口由平台分配（当前 8300）。
- 写操作委托 `devopsctl`，事件与门禁一致。
- 源码在 `devops/service/`，部署副本 `/data/app/apps/quant-devops/`，同步脚本 `devops/scripts/deploy_service.sh`。
- 验证：服务 pytest 7 项、`devopsctl check --strict`、`verify.sh` 通过。
- 提交：`Refs: META`

### DevOps-as-code 基础

- 新增 `devops/` YAML/Markdown 数据契约、JSON Schema、模板与 `devopsctl`。
- 新增 Git hooks：commit-msg、pre-commit、pre-push。
- 新增 `quant-devops` Skill、`devops-manager` Agent 与 `/devops-*` 命令。
- 验证：`unittest` 9 项、`validate --all`、`check --strict` 通过。
- 提交：`Refs: META`
