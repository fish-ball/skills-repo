"""Friendly console wording for ``devopsctl`` gate failures.

``devopsctl`` reports a blocked transition as a semicolon-joined list of
technical checks (``plan.status``, ``requirement.approval.*`` ...). The console
shows that text to a human, so this module turns the EXECUTE and DONE gate
failures into one plain sentence plus the next step. The caller keeps the raw
text for diagnostics.

Anything this module does not recognise is returned as ``None`` so the caller
can show the raw message unchanged.
"""

from __future__ import annotations

import re

_ERROR_PREFIX = re.compile(r"^错误:\s*")
_GATE_PREFIX = re.compile(r"^(?P<gate>EXECUTE|DONE) 门禁未通过:\s*")
_GATE_PREFIXES = {"EXECUTE": "还不能进入执行中：", "DONE": "还不能进入 DONE："}
_REQ_PREFIX = re.compile(r"^REQ-\d{4}:\s*")

_TASK_FIELDS = {
    "files": "文件清单",
    "acceptance": "验收项",
    "ac_ids": "关联的验收标准",
}

# (category, pattern, template). A ``None`` template means the item only
# selects the headline and is not repeated as a detail.
_COMMON_RULES = (
    (
        "not_approved",
        re.compile(r"^计划尚未评审通过（plan\.status='(?P<status>[a-z_]+)'）$"),
        None,
    ),
    ("not_approved", re.compile(r"^缺少 human 计划评审"), None),
    ("not_approved", re.compile(r"^缺少 human 需求批准"), None),
    ("not_approved", re.compile(r"^plan\.review\.by 必须是"), None),
    ("not_approved", re.compile(r"^requirement\.approval\.by 必须是"), None),
    ("resubmit", re.compile(r"^plan\.document\.sha256 与当前 plan\.md 不一致$"), None),
    ("resubmit", re.compile(r"^plan\.review\.\w+ 与当前文档不一致$"), None),
    ("rereview", re.compile(r"^requirement\.approval\.\w+ 与当前文档不一致$"), None),
    ("docs", re.compile(r"^缺少 requirement\.md 或内容为空$"), "缺少 requirement.md。"),
    (
        "docs",
        re.compile(r"^requirement\.md 缺少章节: (?P<value>.+)$"),
        "requirement.md 缺少「{value}」章节。",
    ),
    ("docs", re.compile(r"^缺少 plan\.md 或内容为空$"), "缺少 plan.md。"),
    (
        "docs",
        re.compile(r"^plan\.md 缺少章节: (?P<value>.+)$"),
        "plan.md 缺少「{value}」章节。",
    ),
    ("plan", re.compile(r"^计划没有任务$"), "计划里还没有任务。"),
    (
        "plan",
        re.compile(r"^任务 (?P<value>TASK-\d+) 缺少 (?P<field>\w+)$"),
        "任务 {value} 缺少{field}。",
    ),
    (
        "plan",
        re.compile(r"^任务未覆盖 AC: (?P<value>.+)$"),
        "任务没有覆盖验收标准 {value}。",
    ),
)

_EXECUTE_RULES = _COMMON_RULES + (
    ("uat", re.compile(r"^进入执行前必须有 UAT 用例$"), "还没有 UAT 用例。"),
    ("uat", re.compile(r"^至少需要一个 must UAT 用例$"), "至少需要一条 must 用例。"),
    (
        "uat",
        re.compile(r"^UAT 未覆盖 AC: (?P<value>.+)$"),
        "UAT 用例没有覆盖验收标准 {value}。",
    ),
)

_DONE_RULES = _COMMON_RULES + (
    ("tasks", re.compile(r"^未完成任务: (?P<value>.+)$"), "未完成：{value}。"),
    ("uat", re.compile(r"^没有 must UAT 用例$"), "UAT 里还没有 must 用例。"),
    ("uat", re.compile(r"^must UAT 未通过: (?P<value>.+)$"), "未通过：{value}。"),
    ("signoff", re.compile(r"^缺少 human 验收签收$"), None),
    ("signoff", re.compile(r"^签收人必须是 human"), None),
    ("defects", re.compile(r"^未关闭 S1/S2 缺陷: (?P<value>.+)$"), "未关闭：{value}。"),
)

# category -> (headline, next step)
_HEADLINES = {
    "EXECUTE": {
        "not_submitted": (
            "计划还没有提交评审。",
            "请先在「实施计划」页签点击「提交计划评审」，评审通过后需求会自动进入执行。",
        ),
        "not_approved": (
            "计划还没有通过评审。",
            "请先在「实施计划」页签点击「通过计划评审」，需求会自动进入执行。",
        ),
        "resubmit": (
            "文档在提交评审后被改动过。",
            "需要重新提交计划评审，之后才能进入执行。",
        ),
        "rereview": (
            "文档在评审通过后被改动过。",
            "需要重新提交计划评审并再次评审，之后才能进入执行。",
        ),
        "docs": ("需求文档或实施计划还不完整。", "请补齐文档后重新提交计划评审。"),
        "plan": ("实施计划还不完整。", "请补齐计划任务后重新提交计划评审。"),
        "uat": ("UAT 用例还不完整。", "请补齐 UAT 用例后重新提交计划评审。"),
    },
    "DONE": {
        "tasks": ("计划任务还没有全部完成。", "请先完成所有任务，再提交验收。"),
        "uat": (
            "还有 must 用例没有通过。",
            "请在「UAT / 验收」页签逐条记录结果，全部通过后再签收。",
        ),
        "uat_missing": ("UAT 里还没有 must 用例。", "请先补充 must 用例并记录结果。"),
        "signoff": (
            "还没有完成验收签收。",
            "请在「UAT / 验收」页签点击「通过签收」，再进入 DONE。",
        ),
        "defects": ("还有未关闭的 S1/S2 缺陷。", "请先关闭这些缺陷再验收。"),
        "not_approved": ("计划评审记录已失效。", "需要重新提交计划评审并再次评审。"),
        "resubmit": ("文档在提交评审后被改动过。", "需要重新提交计划评审。"),
        "rereview": ("文档在评审通过后被改动过。", "需要重新提交计划评审并再次评审。"),
        "docs": ("需求文档或实施计划还不完整。", "请补齐文档。"),
        "plan": ("实施计划还不完整。", "请补齐计划任务。"),
    },
}

# The first category present becomes the headline; the rest follow as details.
_ORDER = {
    "EXECUTE": ("resubmit", "rereview", "not_approved", "docs", "plan", "uat"),
    "DONE": (
        "tasks",
        "uat",
        "signoff",
        "defects",
        "not_approved",
        "resubmit",
        "rereview",
        "docs",
        "plan",
    ),
}


def _ids(value: str) -> str:
    return "、".join(part.strip() for part in value.split(",") if part.strip())


def _classify(item: str, rules: tuple) -> tuple[str, str | None] | None:
    for category, pattern, template in rules:
        match = pattern.match(item)
        if match is None:
            continue
        if template is None:
            return category, None
        values = {key: _ids(value) for key, value in match.groupdict().items() if value}
        if "field" in values:
            values["field"] = _TASK_FIELDS.get(values["field"], values["field"])
        return category, template.format(**values)
    return None


def friendly_gate_message(raw: str) -> str | None:
    """Plain-language message for a blocked EXECUTE / DONE transition.

    Returns ``None`` when ``raw`` is not a gate failure this module knows how
    to explain.
    """
    text = _ERROR_PREFIX.sub("", (raw or "").strip())
    gate = _GATE_PREFIX.match(text)
    if gate is None:
        return None
    name = gate.group("gate")
    rules = _EXECUTE_RULES if name == "EXECUTE" else _DONE_RULES

    items = [_REQ_PREFIX.sub("", part.strip()) for part in text[gate.end() :].split(";")]
    items = [item for item in items if item]
    approval_missing = any(item.startswith("缺少 human 需求批准") for item in items)
    has_failed_must = any(item.startswith("must UAT 未通过") for item in items)

    found: list[tuple[str, str | None]] = []
    unknown: list[str] = []
    for item in items:
        classified = _classify(item, rules)
        if classified is None:
            unknown.append(item)
            continue
        category, detail = classified
        # Without an approval there is nothing to compare, so the mismatch lines
        # only repeat that the approval is missing.
        if approval_missing and item.startswith("requirement.approval."):
            continue
        found.append((category, detail))
    if not found:
        return None

    categories = {category for category, _ in found}
    primary = next((category for category in _ORDER[name] if category in categories), None)
    headline, hint = _HEADLINES[name][primary]
    if primary == "not_approved" and name == "EXECUTE" and _plan_status(items) == "draft":
        headline, hint = _HEADLINES[name]["not_submitted"]
    if primary == "uat" and name == "DONE" and not has_failed_must:
        headline, hint = _HEADLINES[name]["uat_missing"]

    details: list[str] = []
    for category in _ORDER[name]:
        for found_category, detail in found:
            if found_category == category and detail and detail not in details:
                details.append(detail)

    message = _GATE_PREFIXES.get(name, f"还不能进入 {name}：") + headline + hint
    if details:
        message += "".join(details)
    if unknown:
        message += "（未识别的门禁项：" + "；".join(unknown) + "）"
    return message


def _plan_status(items: list[str]) -> str:
    match = re.search(r"plan\.status='([a-z_]+)'", " ".join(items))
    return match.group(1) if match else ""
