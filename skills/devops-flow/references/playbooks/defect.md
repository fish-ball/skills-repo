# 缺陷：记录、修复、验证、关闭

## 状态机

```text
open → triaged → in_progress → fixed → closed
                                   ↘ reopened
未关闭的任一状态 → wontfix；closed / wontfix → reopened
```

| 状态 | 含义 | 下一步 | 谁来做 |
|---|---|---|---|
| `open` 待确认 | 已记录，还没确认要不要修 | 确认缺陷 / 开始修复 / 不修复 | agent 或 human |
| `triaged` 已确认 | 已确认是缺陷，级别已定 | 开始修复 / 不修复 | agent 或 human |
| `in_progress` 修复中 | 正在定位与修复 | 标记已修复（带修复 commit） | agent 或 human |
| `fixed` 已修复 · 待验证 | 修复已提交，还没验证 | 按复现步骤验证：通过就关闭，未通过就重开 | **human** |
| `closed` 已关闭 | 验证通过 | 无；复发时重开 | — |
| `reopened` 已重开 | 验证未通过或问题复发 | 重新确认 / 开始修复 | agent 或 human |
| `wontfix` 不修复 | 决定不修，不阻塞验收 | 无；情况变化时重开 | — |

规则：

- 只能走表里的流转。某条缺陷现在能做什么、缺什么，看 `devopsctl brief BUG-xxxx --json`
  （或 `trace BUG-xxxx` / 管理台缺陷详情页；口径都来自 `devopsctl.DEFECT_STATES` /
  `DEFECT_ACTIONS`）。
- 关闭（`closed`）与不修复（`wontfix`）只能由 human 执行：关闭要写验证结论，不修复要写原因。
- 标记已修复必须带修复 commit；重开要说明原因。
- S1/S2 未关闭会阻塞需求验收。不要自行关闭缺陷。

## 新建

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-new \
  --title "<问题>" --requirement REQ-xxxx --uat-case UAT-xxxx \
  --severity S2 --environment "<环境>" --step "<复现步骤>" \
  --expected "<预期>" --actual "<实际>"
```

## 确认与修复

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx --status triaged
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx --status in_progress
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx \
  --status fixed --fix-commit <sha> --root-cause "<根因>"
```

到这里 agent 的工作结束；`fixed` 之后交给 human 验证。

## 验证与关闭（human）

human 按复现步骤验证，把结论写进缺陷：

```bash
# 验证通过 → 关闭
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx \
  --status closed --actor human:<name> \
  --retest-status passed --retest-comment "<验证结论>"

# 验证未通过 → 重开（记录失败结论）
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx \
  --status reopened --retest-status failed --retest-comment "<未通过的现象>"
```

## 重开与不修复

```bash
# 已关闭 / 不修复的缺陷复发：说明原因后重开
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx \
  --status reopened --note "<原因>"

# 决定不修（仅 human，需说明原因）
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-set --id BUG-xxxx \
  --status wontfix --actor human:<name> --note "<原因>"
```

## 误建

软删除（仅 human）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-delete --id BUG-xxxx \
  --actor human:<name> --reason "误建"
```

写 `deleted_at` / `deleted_by` / `delete_reason` 并追加事件；默认列表与需求详情隐藏，审计与 UAT 引用保留。

## 旧数据

`retesting`（验证中）已并入 `fixed`（已修复 · 待验证）。升级后校验会指出仍停在 `retesting` 的缺陷，
用一次性迁移处理（默认 dry-run）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-migrate          # 看要迁哪些
python3 .claude/skills/devops-flow/scripts/devopsctl.py defect-migrate --apply  # 写入并追加事件
```
