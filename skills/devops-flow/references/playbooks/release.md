# 发布：记录已完成需求的发布信息（可选元数据）

> 需求完成后状态是 `done`，没有 `released` 状态。本 playbook 只记录发布元数据与说明。

版本号怎么递增由项目约定，写在数据根 `releases/README.md`；发布前先读它，没有约定再按 SemVer。

前置检查：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py check --strict
python3 .claude/skills/devops-flow/scripts/devopsctl.py trace REQ-xxxx
```

确认：

1. 需求状态为 `done`；
2. 所有任务 `done` 且有 commit / evidence；
3. `must` UAT 全部 `passed`；
4. 无未关闭 S1/S2 缺陷；
5. human 已签收；
6. 文档、迁移、README 已同步。

记录发布信息（可选）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py land --requirement REQ-xxxx \
  --commit <merge-or-release-sha> --tag vX.Y.Z --actor human:<name>
```

发布说明写入数据根 `releases/REL-xxxx-vX.Y.Z.md`，包含范围、需求、缺陷、迁移、回滚与验收结论；
必填项与版本号规则见同目录的 `README.md`。
