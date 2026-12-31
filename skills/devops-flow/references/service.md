# 可选：Web 管理台

同一份数据的 Web 前端：看板、需求详情、任务 / UAT / 缺陷操作、数据校验、Git 状态。
看板/需求/缺陷支持本地搜索、筛选与分页；需求详情的 `requirement.md` / `plan.md` 按页签懒加载。
它是 skill `assets/service/` 的部署副本，**自身不存状态**——读走 `devopsctl`，写委托
`devopsctl` 子进程。CLI 与钩子从不调用服务；服务挂了不影响流程。

品牌图标来自 skill `assets/brand/`（目录与选型见其 `README.md`）。管理台使用
`assets/service/static/icons/`：`index.html` 引用 favicon / apple-touch / mask-icon 与
`site.webmanifest`，页眉、抽屉和手机顶栏使用 `app-icon.svg`；服务端另提供
`/favicon.ico`、`/favicon.svg`、`/apple-touch-icon.png` 同源路由。

界面可直接在手机浏览器使用：窄屏顶栏只留菜单 / 标题 / 刷新，导航、当前用户和服务状态收进
抽屉；看板在手机上是纵向折叠泳道（同时只展开一个，泳道头 sticky 浮动可点），平板仍横向
滑动；列表表格变成卡片式（字段名来自 `data-label`），弹窗为全屏 sheet。触屏按钮点击区与
表单字号按粗指针（`pointer: coarse`）单独放大。入口页与静态资源带 `Cache-Control: no-cache`，
部署后不会继续命中旧 CSS/JS。

## 部署

在代码仓库里运行（先完成 `devopsctl init`）：

```bash
.claude/skills/devops-flow/scripts/deploy_service.sh \
  --name <服务别名> --title "<标题>" --description "<一句话说明>" \
  [--python /path/to/python]
```

脚本做五件事：

1. 服务不存在时调平台 `POST http://127.0.0.1:8080/services` 登记（`kind=http`、
   `command: bash .service/start.sh $PORT`、`access_mode: private`、`auto_start: true`）。
   登记需要 `--title` 与 `--description`，先一次性向用户确认别名 / 标题 / 备注 / 是否启动。
2. 把 `assets/service/{app,static}` 同步到 `/data/app/apps/<name>/`。
3. 把解析出的 CLI、数据根、代码根写进 `$APP_DIR/.service/env`，并写 `.service/skill-stamp`。
   位于 `$WORKSPACE` 下的路径按相对路径保存，服务恢复到别的实例后仍能解析。
4. 解释器：给了 `--python` 就用（需有 `fastapi`、`uvicorn`、`pyyaml`），
   否则在 `$APP_DIR/.venv` 建 venv 并安装这三个包。
5. 重启并探 `/api/health`。

本地直接运行（开发用）：

```bash
cd .claude/skills/devops-flow/assets/service
DEVOPSCTL=$PWD/../scripts/devopsctl.py DEVOPS_DATA_ROOT=<数据根> DEVOPS_CODE_ROOT=<代码根> \
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8100
```

## 运行时约定

| 关注点 | 约定 |
|---|---|
| 状态 | 只有数据根里的 YAML/Markdown 一份事实源；`generated/index.sqlite` 是 CLI 与服务共享的派生读模型，可随时重建；服务不另建数据库 |
| 并发 | 写操作经 `devopsctl`，由数据根的跨进程写锁与 CLI 串行；服务内另有单写锁 |
| 身份 | 写操作绑定平台登录身份（`X-Platform-User-*` + `X-Forwarded-Prefix`），不信任请求体里的 `actor`；直连 `127.0.0.1` 回退为 `human:local`（`DEVOPS_LOCAL_ACTOR` 可覆盖） |
| 版本漂移 | 服务启动时从 skill 加载 `devopsctl`；服务代码是快照。skill 更新后 `/api/health` 的 `stale` 为真，重跑 `deploy_service.sh` |
| 读取性能 | 读接口经派生索引按文件 mtime/size 增量刷新，写后下一次读取自动更新；索引不可用时回退直接解析 YAML |
| 传输与缓存 | JSON GET 响应带 `ETag` / `Cache-Control: no-cache`，支持 `If-None-Match` 返回 304；**不要**启用应用层 gzip（平台代理会触发 HTTP/2 协议错误） |
| 请求指标 | `GET /api/metrics` 返回最近请求的分路径计数、平均 / p50 / p95 / 最大耗时（内存环形缓冲，不落盘） |
| 故障隔离 | `install-check` 失败只挡服务启动；数据根不可用时 `/api/health` 返回 `data_unavailable` |
| 边界 | 一个服务只服务一个数据根；同实例多项目 = 多个数据根 + 多个服务名 |

## 归档与恢复

- `archive` 钩子取数据根写锁后，把数据根打包进归档里的 `app/.service/devops-data/`：
  `data.tar`（工作树，不含 `.git`、`generated/`、`__pycache__`）与 `data.bundle`
  （数据仓库的完整 Git 历史）。管理台与数据一起迁移。
- 快照放在 app 树里而不是 `extra/`：平台只恢复自己发现的 `extra/` 树，而 app 树在 `restore`
  钩子运行前已经恢复到位。平台复制 app 树时会丢掉 `.git`，所以历史用 bundle 携带。
- `restore` 钩子只在目标数据根不存在或为空时写回（有 bundle 就 `git clone`，否则解 tar）；
  已有数据原样保留——旧快照不覆盖活数据。处理完即删除 APP_DIR 里的快照。
- 平台拒绝恢复同名服务，所以恢复只会发生在没有这份数据的实例上。

## API

```text
GET  /api/health                         # 含 cli、data_root、code_root、stale
GET  /api/config                         # 含 defect_flow（缺陷状态机口径）
GET  /api/me
GET  /api/board
GET  /api/requirements
POST /api/requirements
GET  /api/requirements/{id}
GET  /api/requirements/{id}/docs/{requirement|plan}
POST /api/requirements/{id}/plan/submit
POST /api/requirements/{id}/plan/review
POST /api/requirements/{id}/transition
POST /api/requirements/{id}/tasks/{task}/status
POST /api/requirements/{id}/uat/{case}/result
POST /api/requirements/{id}/signoff
GET  /api/requirements/{id}/uat-reports
GET  /api/requirements/{id}/uat-reports/{run}/{name}
GET  /api/defects
POST /api/defects
GET  /api/defects/{id}                  # 缺陷 + 关联需求 / UAT 用例 + 事件 + 当前状态指引与可执行动作
POST /api/defects/{id}/status
POST /api/defects/{id}/delete
GET  /api/validate
GET  /api/metrics                        # 最近接口请求耗时统计（内存）
GET  /api/git/status                     # 代码仓库 + 数据仓库
```

## 安全边界

- 默认私有访问，只监听平台注入的端口。
- `plan-review`、UAT `passed`、签收只允许 `human:` actor，由 `devopsctl` 复核，服务不另开后门。
- 报告与日志按正则白名单读取，单文件上限 1 MB。
- 不读取或写入 `.env`、密钥。
