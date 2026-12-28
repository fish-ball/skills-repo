# 新建需求

先向用户确认：

1. 标题与一句话目标；
2. 非目标；
3. Given/When/Then 验收标准（至少一条）；
4. 优先级、依赖、所属 Epic。

然后创建：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py req-new \
  --title "<title>" --slug <short-slug> --goal "<goal>" \
  --ac "<验收标准 1>" --ac "<验收标准 2>" --priority P1
```

创建后补齐 `requirements/REQ-xxxx-<slug>/` 下的内容：

- `requirement.yaml`：优先用 `req-update --requirement REQ-xxxx --patch '{...}'` 只提交
  `acceptance_criteria`、`non_goals`、`risks`、`open_questions` 等变更字段，不必通读/回写整份 YAML；
- `requirement.md`：直接写文件（背景、场景、边界、约束、AC 说明）。

查看当前状态与下一步用 `brief REQ-xxxx`，不要通读 YAML。

需求被挑选、开始澄清时移入评审中（无门禁）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py transition REQ-xxxx \
  --to review --actor agent:claude
```

`plan.md` / `plan.yaml`（见 `plan.md`）与 `uat.yaml`（见 `uat.md`）在评审中完成。
**不要**自行批准计划；`plan-submit` 后由 human 执行 `plan-review`，通过后需求自动进入执行。

流程自身（skill、harness、流程文档）的迭代不要建需求，见 SKILL.md 的「元工程边界」。
