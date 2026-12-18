# UAT：生成、执行、记录

1. 读取需求 AC 与 `uat.yaml`；用例应在进入执行前已定义，且每条 AC 至少被一个 `UAT-xxxx` 覆盖（`ac_ids`）。
2. 用例分两种：`mode: auto` 是命令可判定的机械项，`mode: human`（默认）需要人判断或操作界面。
3. Agent 可以：生成用例、准备测试数据、记录 `failed` / `blocked`、附证据。
4. 需求处于 `acceptance` 时，Agent 执行全部 auto 用例并生成报告：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py uat-run \
  --requirement REQ-xxxx --actor agent:claude
```

   报告在 `requirements/REQ-xxxx-*/uat-reports/<时间戳>/report.md`，给出报告路径和失败项。
   检查全部通过的用例只进入 `executed`（待确认），有失败的记 `failed`。
   **Agent 不得**手写 auto 用例结果，也**不得**记录 `passed` 或签收。

5. 用户审查 auto 报告（管理台可直接查看报告与日志）并逐条确认，再逐项测试 human 用例，由 human 执行：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py uat-result --requirement REQ-xxxx \
  --case UAT-xxxx --status passed --actor human:<name> \
  --actual "<实际结果>" --evidence "<日志/截图路径>"
```

6. 失败用例先建缺陷，再继续修复 / 重测（auto 用例修好后用 `--case UAT-xxxx --force` 重跑）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-new --title "<问题>" \
  --requirement REQ-xxxx --uat-case UAT-xxxx --severity S2 \
  --step "<步骤>" --expected "<预期>" --actual "<实际>"
```

7. 所有 `must` 通过后，由 human 签收并进入 `done`；签收前运行 `check --strict`：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py signoff --requirement REQ-xxxx \
  --decision accepted --actor human:<name> --comment "..."
python3 .claude/skills/devops-flow/scripts/devopsctl.py transition REQ-xxxx \
  --to done --actor human:<name>
```

auto 用例的检查命令在代码仓库里执行（`cwd` 相对代码根），环境里有 `DEVOPS_DATA_ROOT` 与
`DEVOPS_CODE_ROOT`；需要引用数据时用 `$DEVOPS_DATA_ROOT`，不要写死路径。
