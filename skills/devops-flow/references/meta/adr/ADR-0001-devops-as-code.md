# ADR-0001: DevOps 数据作为 Git 文件管理

> Meta ADR：这是 DevOps 元工程自身的决策，不进入业务需求、UAT 或看板。

- 状态：accepted
- 日期：2026-12-12
- 决策人：user / agent

## 背景

项目需要管理需求、Agent Plan、任务、UAT、缺陷、提交与发布。候选方案：

1. 独立的 DevOps 数据库 + Web 服务；
2. Git 文件作为事实源，服务只做读写与展示；
3. Git submodule 独立仓库。

## 决策

采用方案 2：`devops/` 作为 monorepo 内的独立目录，YAML 存结构化数据，Markdown 存叙述性内容，JSON 存生成索引/API 数据。Git 是唯一事实源，不引入 DevOps 自有数据库。

不使用 Git submodule，因为代码提交与需求状态需要同一条 Git 历史来保证追溯；子模块指针漂移会破坏 `Refs` → commit → UAT 的链路。

## 后果

正面：

- 所有变更可 diff、可 review、可回滚；
- 需求与代码在同一提交历史中关联；
- 服务无状态，重启/迁移成本低；
- 离线可用。

代价：

- 查询靠内存索引，规模大时性能有限；
- YAML 并发写需要文件锁与 revision 校验；
- `yaml.safe_dump` 回写不保留注释；
- 本地 actor 不是强认证。

## 后续

- Phase 1 接入只读 FastAPI 服务；
- 若规模增长，增加只读 SQLite 索引（生成物，不作为事实源）；
- 引入 CI 侧校验，防止绕过本地 hooks。
