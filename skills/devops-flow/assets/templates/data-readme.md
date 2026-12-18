# {{PROJECT}} · devops-flow 数据根

这里是 devops-flow 的数据：**需求、计划、任务、UAT、缺陷与事件**的唯一事实源。
它不在代码仓库里，由 `devopsctl` 管理；所有写入都会在数据仓库里留下一条提交。

- 数据根：`{{DATA_ROOT}}`
- 代码仓库：`{{CODE_ROOT}}`

## 目录

```text
config.yaml                 # 项目配置（覆盖 skill 的方法默认值）
requirements/REQ-xxxx-slug/
  requirement.md            # 需求正文
  plan.md                   # 实施计划正文
  requirement.yaml          # 目标 / 范围 / 验收标准 / 状态 / 批准
  plan.yaml                 # 任务 / 评审 / hash
  uat.yaml                  # UAT 用例 + 签收
  uat-reports/              # uat-run 生成的报告与日志
  events/                   # 不可变事件，只增不改
defects/BUG-xxxx.yaml       # 缺陷；事件在 defects/events/
adr/ releases/ risks/       # 架构决策、发布说明、风险登记
meta/archive/               # 退出需求管理的历史条目；ID 仍被占用
generated/                  # 派生索引（不入库）
```

## 规则

- 不手改 `events/`；状态、评审、UAT、签收都通过 `devopsctl` 写入。
- 计划评审、UAT `passed`、验收签收、缺陷关闭只能由 human 执行。
- 不在数据里写密钥、令牌、Cookie。
- 数据根自带 Git 仓库时，历史就是审计链；不要 `--no-verify` 之外的强制改写。

## 常用命令

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py where
python3 .claude/skills/devops-flow/scripts/devopsctl.py board
python3 .claude/skills/devops-flow/scripts/devopsctl.py check --strict
python3 .claude/skills/devops-flow/scripts/devopsctl.py trace REQ-xxxx
```
