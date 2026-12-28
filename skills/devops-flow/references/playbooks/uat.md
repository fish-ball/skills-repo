# UAT：生成、执行、验收报告

1. `brief REQ-xxxx` 看当前状态与待办；需要时按需读需求 AC 与 `uat.yaml`。用例应在进入执行前已定义，
   且每条 AC 至少被一个 `UAT-xxxx` 覆盖（`ac_ids`）。补/改用例用
   `uat-update --requirement REQ-xxxx --patch '{"cases": [...]}'`，不要为改一条用例重写整份 YAML。
2. 用例分两种：
   - `mode: auto`：命令可判定的机械项，只能由 `uat-run` 执行。
   - `mode: human`（默认）：需要人判断。**不涉及界面的由 Agent 执行**：实际把被测行为跑一遍
     （真实调用、脚本、临时实例、只读副本等），结果写进验收报告。**只有涉及可操作界面的前端
     验收，或明确不适宜自动运行的场合**（需要 owner 的真实凭证、真连外部系统、破坏性操作等），
     才由 human 亲自执行。
3. Agent 可以：生成用例、准备测试数据、执行不涉及界面的 `human` 用例、写验收报告、记录
   `failed` / `blocked`、附证据。Agent **不能**给 UAT 打 `passed`，也**不能**签收。
4. 需求处于 `acceptance` 时，Agent 执行全部 auto 用例并生成报告：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py uat-run \
  --requirement REQ-xxxx --actor agent:claude
```

   报告在 `requirements/REQ-xxxx-*/uat-reports/<时间戳>/report.md`，给出报告路径和失败项。
   检查全部通过的用例只进入 `executed`（待确认），有失败的记 `failed`。
   **Agent 不得**手写 auto 用例结果。

5. Agent 执行不涉及界面的 `human` 用例，并把结果写进验收报告。验收报告是给 human 读的一份
   紧凑文档：`requirements/REQ-xxxx-*/uat-reports/<时间戳>/acceptance.md`。

   - 开头一段结论：哪些通过、哪些要 human 亲自做、哪些没验证。
   - 每条用例一小节：做了什么、怎么做的（命令 / 请求 / 脚本）、结果（关键数字与判定）、证据路径。
   - 需要 human 判断的点单独列出；风险与未覆盖项。
   - 不接受只贴单元测试输出；`report.md`（auto 机械报告）只是证据之一。

6. 用户读验收报告并逐条确认；对需要界面的用例亲自操作，然后由 human 记录 `passed`：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py uat-result --requirement REQ-xxxx \
  --case UAT-xxxx --status passed --actor human:<name> \
  --actual "<实际结果>" --evidence "<验收报告或日志/截图路径>"
```

7. 失败用例先建缺陷，再继续修复 / 重测（auto 用例修好后用 `--case UAT-xxxx --force` 重跑）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-new --title "<问题>" \
  --requirement REQ-xxxx --uat-case UAT-xxxx --severity S2 \
  --step "<步骤>" --expected "<预期>" --actual "<实际>"
```

8. 所有 `must` 通过后，由 human 签收；签收前运行 `check --strict`。进入 `done` 由 human 自己
   执行，或由 Agent 按 owner 在对话中的指示执行并带 `--instructed-by human:<name>`：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py signoff --requirement REQ-xxxx \
  --decision accepted --actor human:<name> --comment "..."
python3 .claude/skills/devops-flow/scripts/devopsctl.py transition REQ-xxxx \
  --to done --actor human:<name>
```

auto 用例的检查命令在代码仓库里执行（`cwd` 相对代码根），环境里有 `DEVOPS_DATA_ROOT` 与
`DEVOPS_CODE_ROOT`；需要引用数据时用 `$DEVOPS_DATA_ROOT`，不要写死路径。
