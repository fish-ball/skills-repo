# 状态：看板、门禁与追溯（只读）

只读，不修改任何文件。

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py board
python3 .claude/skills/devops-flow/scripts/devopsctl.py check --strict
```

若给出需求或缺陷 ID：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py trace REQ-xxxx
```

汇总：

1. 各列需求数量与阻塞项；
2. `check --strict` 的错误 / 警告；
3. 指定需求的 Plan、任务、UAT、缺陷、最近事件；
4. 建议下一步（只给建议，不动状态）。

可选完整验证（数据校验 + 项目验证命令）：

```bash
python3 .claude/skills/devops-flow/scripts/devopsctl.py verify
```

不要自动改状态或放宽校验来让检查通过。
