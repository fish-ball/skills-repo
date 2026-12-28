# 实施计划与计划评审

> 只用于**业务需求** `REQ-xxxx`。流程自身的改造不要用本 playbook；需要计划时用 Plan 模式，
> 产物写 skill 的 `references/meta/plans/PLAN-xxxx.md`，不创建 REQ、`plan.yaml` 或 `uat.yaml`。

1. 需求须已在评审中（`transition --to review`）。先 `brief REQ-xxxx` 看状态与门禁缺口；
   需要确认目标、AC、非目标、依赖时再按需读 `requirement.yaml` 与 `requirement.md`。
2. 按 Plan 模式产出实现方案，写入同目录 `plan.md`：
   - 背景与目标、现状与约束、方案总览；
   - 数据模型 / 迁移、API / 契约、前端 / 交互；
   - 任务拆解与依赖（`TASK-xxxx`）；
   - 测试与验收策略、风险与回滚。
3. 更新 `plan.yaml`：用 `plan-update --requirement REQ-xxxx --patch '{...}'` 只写变更字段，
   不必先读整份 YAML：
   - `approach`：路径、边界、关键取舍；
   - `decisions`：需要长期保留的决策；
   - `tasks`：可独立验收的子任务，写清 `files`、`acceptance`、`ac_ids`、`depends_on`；
   - `source_plan`：来源 plan 的标识 / hash（如需保留）。
4. 更新 `uat.yaml`：用 `uat-update --requirement REQ-xxxx --patch '{"cases": [...]}'`；
   至少一条 `must`，每条 AC 被用例覆盖（见 `uat.md`）。
5. 提交评审（先用 `brief` 确认 `plan_gate` 无缺口）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py plan-submit \
  --requirement REQ-xxxx --actor agent:claude
```

6. 请 human 评审并批准：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py plan-review --requirement REQ-xxxx \
  --decision approved --actor human:<name> --comment "..."
```

批准后需求自动进入 `in_progress`，不需要再手动流转；`changes_requested` 则留在评审中，
改完重新 `plan-submit`。执行、验收期间修订计划时同样提交评审，需求状态不变。

不要自行批准，也不要把 `changes_requested` 当成通过。评审后改动 `requirement.md`、`plan.md`
或 UAT 用例定义（含 auto 用例的检查命令）会使评审失效，必须重新 `plan-submit` 并评审。
