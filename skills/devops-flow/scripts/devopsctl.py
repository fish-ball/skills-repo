#!/usr/bin/env python3
"""devops-flow CLI.

A file-based delivery flow: requirements, plans, tasks, UAT, defects, events.
The YAML/Markdown files under the *data root* are the single source of truth.
This CLI validates schemas and cross-references, enforces status gates, records
immutable events, checks commit messages, and commits every change it makes to
the data root's own Git repository.

Two roots are resolved on demand:

* ``CODE_ROOT``  the product repository (Git). Checks run here, hooks live here.
* ``DATA_ROOT``  where the flow data lives. ``DEVOPS_DATA_ROOT`` or the local
  Git config ``devops.dataRoot`` (written by ``devopsctl init``).

Usage examples::

    python3 .claude/skills/devops-flow/scripts/devopsctl.py where
    python3 .claude/skills/devops-flow/scripts/devopsctl.py validate --all
    python3 .claude/skills/devops-flow/scripts/devopsctl.py check --strict
    python3 .claude/skills/devops-flow/scripts/devopsctl.py board
    python3 .claude/skills/devops-flow/scripts/devopsctl.py trace REQ-0001
    python3 .claude/skills/devops-flow/scripts/devopsctl.py commit-msg .git/COMMIT_EDITMSG

The script intentionally uses PyYAML plus the standard library only. It is
meant to run from Git hooks without a project virtualenv.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - environment guard
    sys.stderr.write("devopsctl 需要 PyYAML：pip install pyyaml\n")
    raise SystemExit(3)

try:  # POSIX only; without it writes simply are not serialised across processes
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

SCRIPT = Path(__file__).resolve()
SKILL_DIR = SCRIPT.parent.parent
ASSETS_DIR = SKILL_DIR / "assets"
TEMPLATES_DIR = ASSETS_DIR / "templates"
SERVICE_DIR = ASSETS_DIR / "service"
DEFAULTS_CONFIG_PATH = ASSETS_DIR / "defaults" / "config.yaml"

HOOK_MARKER = "managed-by: devops-flow"
DATA_ROOT_CONFIG_KEY = "devops.dataRoot"

SCHEMA_VERSION = 1

REQ_ID_RE = re.compile(r"^REQ-\d{4}$")
BUG_ID_RE = re.compile(r"^BUG-\d{4}$")
TASK_ID_RE = re.compile(r"^TASK-\d{4}$")
UAT_ID_RE = re.compile(r"^UAT-\d{4}$")
AC_ID_RE = re.compile(r"^AC-\d+$")
EVENT_ID_RE = re.compile(r"^EVT-\d{6}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

COMMIT_RE = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[a-z0-9_-]+)\))?: (?P<subject>.+)$"
)

DEFAULT_COMMIT_TYPES = {
    "feat",
    "fix",
    "docs",
    "refactor",
    "test",
    "chore",
    "perf",
    "build",
    "ci",
    "revert",
}

# Paths that are not tied to a managed requirement (tooling, process docs) may
# be committed with `Refs: <meta_ref>`. Which paths count as meta / business is
# project configuration (`paths.meta` / `paths.business`), not a constant.
DEFAULT_META_REF = "META"

# Commands that change data under the data root. They run under the data lock
# and are committed to the data repository afterwards.
WRITE_COMMANDS = {
    "req-new",
    "transition",
    "task-set",
    "plan-submit",
    "plan-review",
    "migrate-status",
    "uat-run",
    "uat-result",
    "signoff",
    "defect-new",
    "defect-set",
    "defect-delete",
    "defect-migrate",
    "land",
    "req-update",
    "plan-update",
    "uat-update",
    "index-rebuild",
}

REQ_STATUSES = {
    "draft",
    "review",
    "in_progress",
    "acceptance",
    "done",
    "abandoned",
}
PLAN_STATUSES = {"draft", "review", "approved", "active", "completed", "superseded"}
TASK_STATUSES = {"todo", "in_progress", "blocked", "done"}
UAT_STATUSES = {"not_started", "in_progress", "passed", "failed", "blocked"}
CASE_STATUSES = {"not_run", "executed", "passed", "failed", "blocked"}
DEFECT_STATUSES = {
    "open",
    "triaged",
    "in_progress",
    "fixed",
    "closed",
    "reopened",
    "wontfix",
}
SEVERITIES = {"S1", "S2", "S3", "S4"}
PRIORITIES = {"P0", "P1", "P2", "P3"}
CASE_PRIORITIES = {"must", "should", "could"}
# UAT 用例的执行方式：human 由人逐项执行；auto 由 devopsctl uat-run 机械执行。
CASE_MODES = {"human", "auto"}
AUTO_UAT_DEFAULT_TIMEOUT = 300
AUTO_UAT_DEFAULT_TAIL_LINES = 40
ACTOR_TYPES = {"human", "agent", "ci"}
REQ_TYPES = {"feature", "improvement", "bugfix", "chore"}

# 需求状态机：需求池 → 评审中（澄清、调整、评审）→ 执行中 → 验收中 → 已完成；
# 废弃可以从任一未完成状态进入，也可以恢复。
REQ_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"review", "abandoned"},
    "review": {"in_progress", "draft", "abandoned"},
    "in_progress": {"acceptance", "review", "abandoned"},
    "acceptance": {"done", "in_progress", "abandoned"},
    "done": {"in_progress"},
    "abandoned": {"draft", "review", "in_progress"},
}

# Documents and plan review are required from execution onward. Draft and
# review items may exist without docs; legacy items are tolerated with warnings
# during backfill.
DOCS_REQUIRED_STATUSES = {"in_progress", "acceptance", "done"}
UAT_REQUIRED_STATUSES = {"in_progress", "acceptance", "done"}
# 打回、恢复、签收后完成与重开：Agent 可以按用户在对话中的明确指示执行，执行时必须带
# --instructed-by human:<name> 记录指示人；human 自己执行不需要。挑选需求进评审中
# （draft -> review）、评审通过后开始执行（review -> in_progress）与其他流转不限角色。
INSTRUCTED_TRANSITIONS = {
    ("acceptance", "done"),
    ("done", "in_progress"),
    ("review", "draft"),
    ("in_progress", "review"),
    ("abandoned", "draft"),
    ("abandoned", "review"),
    ("abandoned", "in_progress"),
}
HASH_FIELDS = ("requirement_sha256", "plan_sha256", "uat_plan_sha256")

# One-time migration of retired requirement statuses, resolved to the current
# model: the old 5-state names, READY (approved, waiting to start) which is now
# part of execution, and blocked / cancelled which merged into abandoned.
STATUS_MIGRATION_MAP = {
    "approved": "in_progress",
    "implemented": "acceptance",
    "uat": "acceptance",
    "accepted": "done",
    "released": "done",
    "ready": "in_progress",
    "blocked": "abandoned",
    "cancelled": "abandoned",
}

TASK_TRANSITIONS: dict[str, set[str]] = {
    "todo": {"in_progress", "blocked", "done"},
    "in_progress": {"todo", "blocked", "done"},
    "blocked": {"todo", "in_progress"},
    "done": {"in_progress"},
}

DEFECT_TRANSITIONS: dict[str, set[str]] = {
    "open": {"triaged", "in_progress", "wontfix"},
    "triaged": {"in_progress", "wontfix"},
    "in_progress": {"fixed", "wontfix"},
    "fixed": {"closed", "reopened"},
    "closed": {"reopened"},
    "reopened": {"triaged", "in_progress"},
    "wontfix": {"reopened"},
}

OPEN_DEFECT_STATUSES = {
    "open",
    "triaged",
    "in_progress",
    "fixed",
    "reopened",
}

# 废弃状态 -> 替代状态。`retesting`（验证中）并入 `fixed`（已修复 · 待验证）；
# 存量数据用 `defect-migrate` 一次性迁移，迁移后校验不再接受旧值。
DEPRECATED_DEFECT_STATUSES = {"retesting": "fixed"}

# 缺陷状态机口径：每个状态的含义、下一步与负责人。CLI 提示、管理台指引与
# API 共用这一份，写在代码里是为了让「下一步 / 谁来做」只有一个事实源。
DEFECT_STATES: dict[str, dict[str, str]] = {
    "open": {
        "label": "待确认",
        "meaning": "缺陷已记录，还没确认是否要修。",
        "next": "确认缺陷并定级，或直接开始修复；决定不修就标记「不修复」。",
        "owner": "agent 或 human",
    },
    "triaged": {
        "label": "已确认",
        "meaning": "已确认是缺陷，严重度与优先级已定。",
        "next": "开始修复；决定不修就标记「不修复」。",
        "owner": "agent 或 human",
    },
    "in_progress": {
        "label": "修复中",
        "meaning": "正在定位与修复。",
        "next": "修复提交后标记「已修复」，填上修复 commit 与根因。",
        "owner": "agent 或 human",
    },
    "fixed": {
        "label": "已修复 · 待验证",
        "meaning": "修复已提交，还没有验证。",
        "next": "由 human 按复现步骤验证：通过就关闭，未通过就重新打开。",
        "owner": "human",
    },
    "closed": {
        "label": "已关闭",
        "meaning": "验证通过，缺陷关闭。",
        "next": "无需处理；问题复发时重新打开。",
        "owner": "—",
    },
    "reopened": {
        "label": "已重开",
        "meaning": "验证未通过或问题复发。",
        "next": "重新确认，或直接开始修复。",
        "owner": "agent 或 human",
    },
    "wontfix": {
        "label": "不修复",
        "meaning": "决定不修，不再阻塞验收。",
        "next": "无需处理；情况变化时重新打开。",
        "owner": "—",
    },
}

# 主路径（用于展示流转顺序）；`reopened` 与 `wontfix` 是分支状态。
DEFECT_MAIN_PATH = ("open", "triaged", "in_progress", "fixed", "closed")

# (from, to) -> 动作。role=human 的动作只能由 human 执行（收紧方向）；放宽方向
# （重开、记录失败）不限角色。requires 是执行该动作必须填的字段。
DEFECT_ACTIONS: dict[tuple[str, str], dict[str, Any]] = {
    ("open", "triaged"): {"label": "确认缺陷", "role": "any", "requires": []},
    ("open", "in_progress"): {"label": "开始修复", "role": "any", "requires": []},
    ("open", "wontfix"): {"label": "标记不修复", "role": "human", "requires": ["reason"]},
    ("triaged", "in_progress"): {"label": "开始修复", "role": "any", "requires": []},
    ("triaged", "wontfix"): {"label": "标记不修复", "role": "human", "requires": ["reason"]},
    ("in_progress", "fixed"): {"label": "标记已修复", "role": "any", "requires": ["fix_commit"]},
    ("in_progress", "wontfix"): {"label": "标记不修复", "role": "human", "requires": ["reason"]},
    ("fixed", "closed"): {"label": "验证通过并关闭", "role": "human", "requires": ["retest"]},
    ("fixed", "reopened"): {
        "label": "验证未通过，重新打开",
        "role": "any",
        "requires": ["reason"],
    },
    ("closed", "reopened"): {"label": "重新打开", "role": "any", "requires": ["reason"]},
    ("reopened", "triaged"): {"label": "重新确认", "role": "any", "requires": []},
    ("reopened", "in_progress"): {"label": "开始修复", "role": "any", "requires": []},
    ("wontfix", "reopened"): {"label": "重新打开", "role": "any", "requires": ["reason"]},
}


def defect_state(status: str) -> dict[str, Any]:
    """Metadata of one defect status; unknown statuses get a bare entry."""
    meta = DEFECT_STATES.get(status)
    if meta is None:
        return {"status": status, "label": status, "meaning": "", "next": "", "owner": ""}
    return {"status": status, **meta}


def defect_actions(current: str) -> list[dict[str, Any]]:
    """Legal next actions from ``current``, main path first."""
    return [
        {"from": current, "to": target, **meta}
        for (source, target), meta in DEFECT_ACTIONS.items()
        if source == current
    ]


def defect_flow() -> dict[str, Any]:
    """The whole defect state machine as data, for API consumers and the console."""
    ordered = list(DEFECT_MAIN_PATH) + [
        status for status in ("reopened", "wontfix") if status in DEFECT_STATUSES
    ]
    return {
        "states": [defect_state(status) for status in ordered],
        "main_path": list(DEFECT_MAIN_PATH),
        "actions": [
            {"from": source, "to": target, **meta} for (source, target), meta in DEFECT_ACTIONS.items()
        ],
    }

SECRET_LINE_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|api[_-]?key|secret|token|cookie|access[_-]?key)\b"
    r"\s*[:=]\s*(.+)$"
)
SECRET_PLACEHOLDERS = {
    "",
    "null",
    "~",
    "none",
    "changeme",
    "change_me",
    "todo",
    "xxx",
    "***",
    '""',
    "''",
}


class DevopsError(Exception):
    """Fatal CLI error with a user-facing message."""


# ------------------------------------------------------------------------ roots
@dataclass(frozen=True)
class Roots:
    code: Path
    data: Path
    code_source: str
    data_source: str


_ROOTS: Roots | None = None


def _git_output(args: list[str], cwd: Path) -> str | None:
    """Run a read-only git command; return stripped stdout, or None on failure."""
    try:
        raw = subprocess.check_output(
            ["git", *args], cwd=str(cwd), text=True, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return raw.strip() or None


def _resolve_code_root() -> tuple[Path, str]:
    env = os.environ.get("DEVOPS_CODE_ROOT")
    if env:
        return Path(env).expanduser().resolve(), "env"
    top = _git_output(["rev-parse", "--show-toplevel"], Path.cwd())
    if top:
        return Path(top).resolve(), "git"
    # <code>/.claude/skills/<skill>/scripts/devopsctl.py
    candidate = SCRIPT.parents[3]
    if (candidate / ".git").exists():
        return candidate, "skill-path"
    raise DevopsError("当前目录不是 Git 仓库；请在代码仓库内运行，或设置 DEVOPS_CODE_ROOT。")


def _resolve_data_root(code: Path) -> tuple[Path, str]:
    env = os.environ.get("DEVOPS_DATA_ROOT")
    if env:
        return Path(env).expanduser().resolve(), "env"
    value = _git_output(["config", "--get", DATA_ROOT_CONFIG_KEY], code)
    if value:
        return Path(value).expanduser().resolve(), "git-config"
    raise DevopsError(
        "未配置数据根。运行 `devopsctl init --project <key> --data-root <path>`，"
        f"或设置 DEVOPS_DATA_ROOT，或 `git config {DATA_ROOT_CONFIG_KEY} <path>`。"
    )


def resolve_roots(*, refresh: bool = False) -> Roots:
    global _ROOTS
    if _ROOTS is None or refresh:
        code, code_source = _resolve_code_root()
        data, data_source = _resolve_data_root(code)
        _ROOTS = Roots(
            code=code, data=data, code_source=code_source, data_source=data_source
        )
    return _ROOTS


def reset_roots() -> None:
    """Forget the cached roots (tests, or after `init` changed the config)."""
    global _ROOTS, _CONFIG_CACHE
    _ROOTS = None
    _CONFIG_CACHE = None


def code_root() -> Path:
    return resolve_roots().code


def data_root() -> Path:
    return resolve_roots().data


def requirements_dir() -> Path:
    return data_root() / "requirements"


def defects_dir() -> Path:
    return data_root() / "defects"


def project_config_path() -> Path:
    return data_root() / "config.yaml"


def display_path(path: Path) -> str:
    """Path relative to the data root when possible; absolute otherwise."""
    try:
        return str(path.relative_to(data_root()))
    except ValueError:
        return str(path)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def is_iso(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    # Require an explicit time component; date-only strings are not accepted for
    # created_at / updated_at / tested_at fields.
    if "T" not in value and " " not in value:
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise DevopsError(f"{path}: YAML 解析失败: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise DevopsError(f"{path}: 顶层必须是映射（mapping）")
    return data


def write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".devops_", suffix=".yaml", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(
                data,
                fh,
                allow_unicode=True,
                sort_keys=False,
                default_flow_style=False,
            )
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


_CONFIG_CACHE: tuple[tuple[Any, ...], dict[str, Any], dict[str, Any]] | None = None


def _cached_config_parts() -> tuple[dict[str, Any], dict[str, Any]]:
    """Parse the two config files only when their on-disk stats change."""
    global _CONFIG_CACHE
    project_path = project_config_path()
    try:
        default_stat = DEFAULTS_CONFIG_PATH.stat()
        default_key: tuple[int, int] | None = (default_stat.st_mtime_ns, default_stat.st_size)
    except OSError:
        default_key = None
    try:
        project_stat = project_path.stat()
        project_key: tuple[int, int] | None = (project_stat.st_mtime_ns, project_stat.st_size)
    except OSError:
        project_key = None
    key = (str(DEFAULTS_CONFIG_PATH), default_key, str(project_path), project_key)
    if _CONFIG_CACHE is not None and _CONFIG_CACHE[0] == key:
        return _CONFIG_CACHE[1], _CONFIG_CACHE[2]
    defaults = load_yaml(DEFAULTS_CONFIG_PATH)
    project = load_yaml(project_path)
    _CONFIG_CACHE = (key, defaults, project)
    return defaults, project


def load_config() -> dict[str, Any]:
    """Method defaults shipped with the skill, overridden by the project config."""
    defaults, project = _cached_config_parts()
    return deep_merge(defaults, project)


def documents_config() -> dict[str, Any]:
    cfg = load_config().get("documents")
    return cfg if isinstance(cfg, dict) else {}


def canonical_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).rstrip("\n") + "\n"


def text_sha256(text: str) -> str:
    return hashlib.sha256(canonical_text(text).encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    return text_sha256(path.read_text(encoding="utf-8"))


def case_mode(case: dict[str, Any]) -> str:
    """用例执行方式；未声明时按 human 处理。"""
    return str(case.get("mode") or "human")


def uat_plan_payload(uat: dict[str, Any]) -> list[dict[str, Any]]:
    """Case definitions only; test results are intentionally excluded.

    ``mode`` 与 ``checks`` 属于定义的一部分：auto 用例要执行的命令在计划评审时
    就被 hash 冻结，评审后改动命令会使评审失效。未声明这两个字段的存量用例，
    其 payload 与升级前逐字节相同，已评审需求的 hash 不受影响。
    """
    cases: list[dict[str, Any]] = []
    for case in uat.get("cases") or []:
        if not isinstance(case, dict):
            continue
        payload = {
            "id": case.get("id"),
            "priority": case.get("priority"),
            "ac_ids": list(case.get("ac_ids") or []),
            "title": case.get("title"),
            "precondition": case.get("precondition"),
            "steps": list(case.get("steps") or []),
            "expected": case.get("expected"),
        }
        if "mode" in case:
            payload["mode"] = case.get("mode")
        if "checks" in case:
            payload["checks"] = case.get("checks")
        cases.append(payload)
    return cases


def uat_plan_sha256(uat: dict[str, Any]) -> str:
    payload = json.dumps(
        uat_plan_payload(uat),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def missing_sections(text: str, sections: list[str]) -> list[str]:
    return [section for section in sections if section and section not in text]


def document_state(
    req_dir: Path,
    req: dict[str, Any],
    uat: dict[str, Any],
) -> dict[str, Any]:
    cfg = documents_config()
    req_name = str(cfg.get("requirement_md") or "requirement.md")
    plan_name = str(cfg.get("plan_md") or "plan.md")
    req_path = req_dir / req_name
    plan_path = req_dir / plan_name
    documents = req.get("documents")
    legacy = bool(documents.get("legacy")) if isinstance(documents, dict) else False
    return {
        "requirement_path": req_path,
        "plan_path": plan_path,
        "requirement_text": req_path.read_text(encoding="utf-8") if req_path.is_file() else "",
        "plan_text": plan_path.read_text(encoding="utf-8") if plan_path.is_file() else "",
        "requirement_sha256": file_sha256(req_path) if req_path.is_file() else None,
        "plan_sha256": file_sha256(plan_path) if plan_path.is_file() else None,
        "uat_plan_sha256": uat_plan_sha256(uat),
        "legacy": legacy,
    }


def config_commit_types() -> set[str]:
    config = load_config()
    values = ((config.get("commit") or {}).get("types") or [])
    return set(values) if values else DEFAULT_COMMIT_TYPES


def config_commit_scopes() -> set[str] | None:
    """Allowed commit scopes; None means the project does not restrict scopes."""
    values = ((load_config().get("commit") or {}).get("scopes") or [])
    return {str(value) for value in values} if values else None


def config_meta_ref() -> str:
    value = (load_config().get("commit") or {}).get("meta_ref")
    return str(value) if value else DEFAULT_META_REF


def path_classes() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(meta prefixes, business prefixes) of staged paths, from project config."""
    paths = load_config().get("paths")
    paths = paths if isinstance(paths, dict) else {}
    meta = tuple(str(item) for item in (paths.get("meta") or []))
    business = tuple(str(item) for item in (paths.get("business") or []))
    return meta, business


def config_max_subject() -> int:
    config = load_config()
    try:
        return int((config.get("commit") or {}).get("max_subject_length") or 72)
    except (TypeError, ValueError):
        return 72


def next_id(existing: set[str] | list[str], prefix: str, width: int) -> str:
    numbers: list[int] = []
    for value in existing:
        match = re.fullmatch(rf"{prefix}-(\d+)$", str(value))
        if match:
            numbers.append(int(match.group(1)))
    return f"{prefix}-{max(numbers, default=0) + 1:0{width}d}"


def archived_requirement_ids() -> set[str]:
    """Meta requirements are archived but their IDs stay reserved."""
    root = data_root() / "meta" / "archive"
    ids: set[str] = set()
    if not root.is_dir():
        return ids
    for path in root.iterdir():
        if not path.is_dir():
            continue
        match = re.match(r"^(REQ-\d{4})", path.name)
        if match:
            ids.add(match.group(1))
    return ids


def archived_event_ids() -> set[str]:
    """Keep event IDs unique across meta archives and business data."""
    root = data_root() / "meta" / "archive"
    ids: set[str] = set()
    if not root.is_dir():
        return ids
    for path in root.rglob("events/*.yaml"):
        try:
            data = load_yaml(path)
        except DevopsError:
            continue
        if isinstance(data, dict) and data.get("id"):
            ids.add(str(data["id"]))
    return ids


def all_known_requirement_ids(repo: Repo | None = None) -> set[str]:
    current = repo if repo is not None else load_repo()
    return set(current.requirements) | archived_requirement_ids()


def actor_from_text(value: str | None, *, default: str = "agent:claude") -> dict[str, str]:
    text = str(value or default).strip()
    if ":" not in text:
        raise DevopsError(f"actor 格式应为 human:<name> / agent:<name> / ci:<name>，得到 {text!r}")
    actor_type, name = text.split(":", 1)
    actor_type = actor_type.strip().lower()
    name = name.strip()
    if actor_type not in ACTOR_TYPES:
        raise DevopsError(f"actor 类型必须是 {sorted(ACTOR_TYPES)}，得到 {actor_type!r}")
    if not name:
        raise DevopsError("actor 名称不能为空")
    return {"type": actor_type, "name": name}


def actor_text(actor: dict[str, Any]) -> str:
    return f"{actor.get('type', '?')}:{actor.get('name', '?')}"


def parse_task_refs(text: str) -> list[str]:
    return [part for part in re.split(r"[,\s]+", text.strip()) if part]


def git_staged_paths() -> list[str]:
    """Relative staged paths in the code repository, for the commit boundary."""
    try:
        raw = subprocess.check_output(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
            cwd=str(code_root()),
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    return [line.strip() for line in raw.splitlines() if line.strip()]


def _normalized_path(path: str) -> str:
    text = str(path or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text


def _matches_prefix(text: str, prefixes: tuple[str, ...]) -> bool:
    return any(
        text == prefix.rstrip("/") or text.startswith(prefix) for prefix in prefixes
    )


def is_meta_path(path: str) -> bool:
    """Tooling / process paths: committable with the meta ref, not a requirement."""
    return _matches_prefix(_normalized_path(path), path_classes()[0])


def is_business_path(path: str) -> bool:
    """Product paths: commits must reference a requirement or defect."""
    return _matches_prefix(_normalized_path(path), path_classes()[1])


@dataclass
class Repo:
    requirements: dict[str, tuple[Path, dict[str, Any]]] = field(default_factory=dict)
    plans: dict[str, tuple[Path, dict[str, Any]]] = field(default_factory=dict)
    uats: dict[str, tuple[Path, dict[str, Any]]] = field(default_factory=dict)
    defects: dict[str, tuple[Path, dict[str, Any]]] = field(default_factory=dict)
    events: list[tuple[Path, dict[str, Any]]] = field(default_factory=list)

    def task_index(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for rid, (_, plan) in self.plans.items():
            for task in plan.get("tasks") or []:
                if isinstance(task, dict) and task.get("id"):
                    out[str(task["id"])] = rid
        return out

    def uat_index(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for rid, (_, uat) in self.uats.items():
            for case in uat.get("cases") or []:
                if isinstance(case, dict) and case.get("id"):
                    out[str(case["id"])] = rid
        return out

    def event_ids(self) -> set[str]:
        return {str(data.get("id")) for _, data in self.events if data.get("id")}


# --------------------------------------------------------------- read index
# The YAML/Markdown files remain the single source of truth. ``generated/index.sqlite``
# is a disposable read model: it is rebuilt/incrementally refreshed from file
# stats on read, and deleting it is always safe.
INDEX_SCHEMA_VERSION = 1
INDEX_REL_PATH = Path("generated") / "index.sqlite"
INDEX_KIND_ORDER = {
    "requirement": 0,
    "plan": 1,
    "uat": 2,
    "req_event": 3,
    "defect": 4,
    "defect_event": 5,
}


def index_path() -> Path:
    return data_root() / INDEX_REL_PATH


def _index_enabled() -> bool:
    value = os.environ.get("DEVOPS_INDEX", "1").strip().lower()
    return value not in {"0", "off", "false", "no"}


def _load_repo_from_files() -> Repo:
    repo = Repo()

    if requirements_dir().is_dir():
        for req_dir in sorted(p for p in requirements_dir().iterdir() if p.is_dir()):
            req_path = req_dir / "requirement.yaml"
            if not req_path.is_file():
                continue
            req = load_yaml(req_path)
            rid = str(req.get("id") or "").strip()
            if not rid:
                rid = req_dir.name.split("-", 1)[0]
            if rid in repo.requirements:
                raise DevopsError(f"需求 ID 重复: {rid}")
            repo.requirements[rid] = (req_path, req)

            plan_path = req_dir / "plan.yaml"
            if plan_path.is_file():
                repo.plans[rid] = (plan_path, load_yaml(plan_path))

            uat_path = req_dir / "uat.yaml"
            if uat_path.is_file():
                repo.uats[rid] = (uat_path, load_yaml(uat_path))

            events_dir = req_dir / "events"
            if events_dir.is_dir():
                for event_path in sorted(events_dir.glob("*.yaml")):
                    repo.events.append((event_path, load_yaml(event_path)))

    if defects_dir().is_dir():
        for defect_path in sorted(defects_dir().glob("BUG-*.yaml")):
            defect = load_yaml(defect_path)
            did = str(defect.get("id") or defect_path.stem).strip()
            if did in repo.defects:
                raise DevopsError(f"缺陷 ID 重复: {did}")
            repo.defects[did] = (defect_path, defect)

        defect_events = defects_dir() / "events"
        if defect_events.is_dir():
            for event_path in sorted(defect_events.glob("*.yaml")):
                repo.events.append((event_path, load_yaml(event_path)))

    return repo


def _scan_source_files(root: Path) -> list[tuple[str, str]]:
    """Repo-relevant YAML files with their kind, in stable order."""
    found: list[tuple[str, str]] = []

    def add(path: Path, kind: str) -> None:
        found.append((path.relative_to(root).as_posix(), kind))

    req_root = root / "requirements"
    if req_root.is_dir():
        for req_dir in sorted(p for p in req_root.iterdir() if p.is_dir()):
            req_path = req_dir / "requirement.yaml"
            if not req_path.is_file():
                continue
            add(req_path, "requirement")
            plan_path = req_dir / "plan.yaml"
            if plan_path.is_file():
                add(plan_path, "plan")
            uat_path = req_dir / "uat.yaml"
            if uat_path.is_file():
                add(uat_path, "uat")
            events_dir = req_dir / "events"
            if events_dir.is_dir():
                for event_path in sorted(events_dir.glob("*.yaml")):
                    add(event_path, "req_event")
    defect_root = root / "defects"
    if defect_root.is_dir():
        for defect_path in sorted(defect_root.glob("BUG-*.yaml")):
            add(defect_path, "defect")
        defect_events = defect_root / "events"
        if defect_events.is_dir():
            for event_path in sorted(defect_events.glob("*.yaml")):
                add(event_path, "defect_event")
    return found


def _file_stats(root: Path, rels: list[str]) -> dict[str, tuple[int, int]]:
    stats: dict[str, tuple[int, int]] = {}
    for rel in rels:
        try:
            st = (root / rel).stat()
        except OSError:
            continue
        stats[rel] = (st.st_mtime_ns, st.st_size)
    return stats


def _connect_index(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10.0)
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def _ensure_index_schema(con: sqlite3.Connection) -> bool:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS requirements (
            id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plans (
            requirement_id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uats (
            requirement_id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS defects (
            id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
            path TEXT PRIMARY KEY, id TEXT, entity TEXT, payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_entity ON events(entity);
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL
        );
        """
    )
    row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return bool(row and row[0] == str(INDEX_SCHEMA_VERSION))


def _dump_payload(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _req_dir_name(rel: str) -> str:
    return Path(rel).parts[1]


def _store_parsed(
    con: sqlite3.Connection,
    rel: str,
    kind: str,
    data: dict[str, Any],
    rid_by_dir: dict[str, str],
) -> None:
    if kind == "requirement":
        rid = str(data.get("id") or "").strip()
        if not rid:
            rid = _req_dir_name(rel).split("-", 1)[0]
        con.execute("DELETE FROM requirements WHERE id=? OR path=?", (rid, rel))
        con.execute(
            "INSERT INTO requirements(id, path, payload) VALUES (?, ?, ?)",
            (rid, rel, _dump_payload(data)),
        )
        rid_by_dir[_req_dir_name(rel)] = rid
    elif kind in {"plan", "uat"}:
        dirname = _req_dir_name(rel)
        rid = rid_by_dir.get(dirname) or str(data.get("requirement_id") or "").strip()
        if not rid:
            rid = dirname.split("-", 1)[0]
        table = "plans" if kind == "plan" else "uats"
        con.execute(f"DELETE FROM {table} WHERE requirement_id=? OR path=?", (rid, rel))
        con.execute(
            f"INSERT INTO {table}(requirement_id, path, payload) VALUES (?, ?, ?)",
            (rid, rel, _dump_payload(data)),
        )
    elif kind == "defect":
        did = str(data.get("id") or Path(rel).stem).strip()
        con.execute("DELETE FROM defects WHERE id=? OR path=?", (did, rel))
        con.execute(
            "INSERT INTO defects(id, path, payload) VALUES (?, ?, ?)",
            (did, rel, _dump_payload(data)),
        )
    elif kind in {"req_event", "defect_event"}:
        con.execute("DELETE FROM events WHERE path=?", (rel,))
        con.execute(
            "INSERT INTO events(path, id, entity, payload) VALUES (?, ?, ?, ?)",
            (
                rel,
                str(data.get("id")) if data.get("id") is not None else None,
                str(data.get("entity")) if data.get("entity") is not None else None,
                _dump_payload(data),
            ),
        )
    else:  # pragma: no cover - defensive
        raise DevopsError(f"未知索引文件类型: {kind}")


def _delete_paths(con: sqlite3.Connection, rels: set[str]) -> None:
    for rel in rels:
        for table in ("requirements", "plans", "uats", "defects", "events"):
            con.execute(f"DELETE FROM {table} WHERE path=?", (rel,))


def _rebuild_index(con: sqlite3.Connection, root: Path, scanned: list[tuple[str, str]]) -> Repo:
    stats = _file_stats(root, [rel for rel, _ in scanned])
    kinds = {rel: kind for rel, kind in scanned}
    con.execute("BEGIN IMMEDIATE")
    try:
        for table in ("requirements", "plans", "uats", "defects", "events", "files", "meta"):
            con.execute(f"DELETE FROM {table}")
        rid_by_dir = {row[0]: row[1] for row in con.execute("SELECT path, id FROM requirements")}
        for rel, kind in sorted(scanned, key=lambda item: (INDEX_KIND_ORDER.get(item[1], 99), item[0])):
            data = load_yaml(root / rel)
            try:
                _store_parsed(con, rel, kind, data, rid_by_dir)
            except sqlite3.IntegrityError as exc:
                raise DevopsError(f"数据重复或索引写入失败: {exc}") from exc
        con.executemany(
            "INSERT INTO files(path, mtime_ns, size) VALUES (?, ?, ?)",
            [(rel, st[0], st[1]) for rel, st in stats.items()],
        )
        con.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(INDEX_SCHEMA_VERSION),),
        )
        con.execute(
            "INSERT INTO meta(key, value) VALUES ('built_at', ?)", (now_iso(),)
        )
        con.commit()
    except Exception:
        con.rollback()
        raise
    return _repo_from_index(con, root, kinds)


def _refresh_index(con: sqlite3.Connection, root: Path, scanned: list[tuple[str, str]]) -> Repo | None:
    kinds = {rel: kind for rel, kind in scanned}
    current = _file_stats(root, list(kinds))
    stored = {
        row[0]: (row[1], row[2])
        for row in con.execute("SELECT path, mtime_ns, size FROM files")
    }
    changed = {rel for rel, st in current.items() if stored.get(rel) != st}
    removed = set(stored) - set(current)
    if not changed and not removed:
        return _repo_from_index(con, root, kinds)

    # A changed requirement.yaml may change the id that owns its plan/uat.
    changed_dirs = {
        Path(rel).parent for rel in changed if kinds.get(rel) == "requirement"
    }
    for rel, kind in scanned:
        if rel not in changed and kind in {"plan", "uat"} and Path(rel).parent in changed_dirs:
            changed.add(rel)

    con.execute("BEGIN IMMEDIATE")
    try:
        _delete_paths(con, changed | removed)
        for rel in changed | removed:
            con.execute("DELETE FROM files WHERE path=?", (rel,))
        rid_by_dir = {
            Path(row[0]).parent.name: row[1]
            for row in con.execute("SELECT path, id FROM requirements")
        }
        for rel in sorted(changed, key=lambda item: (INDEX_KIND_ORDER.get(kinds.get(item, ""), 99), item)):
            kind = kinds.get(rel)
            if kind is None:
                continue
            data = load_yaml(root / rel)
            try:
                _store_parsed(con, rel, kind, data, rid_by_dir)
            except sqlite3.IntegrityError as exc:
                raise DevopsError(f"数据重复或索引写入失败: {exc}") from exc
        con.executemany(
            "INSERT INTO files(path, mtime_ns, size) VALUES (?, ?, ?)",
            [(rel, current[rel][0], current[rel][1]) for rel in changed if rel in current],
        )
        con.commit()
    except Exception:
        con.rollback()
        raise
    return _repo_from_index(con, root, kinds)


def _repo_from_index(con: sqlite3.Connection, root: Path, kinds: dict[str, str]) -> Repo:
    repo = Repo()
    for rid, rel, payload in con.execute(
        "SELECT id, path, payload FROM requirements ORDER BY id"
    ):
        repo.requirements[rid] = (root / rel, json.loads(payload))
    for rid, rel, payload in con.execute(
        "SELECT requirement_id, path, payload FROM plans ORDER BY requirement_id"
    ):
        repo.plans[rid] = (root / rel, json.loads(payload))
    for rid, rel, payload in con.execute(
        "SELECT requirement_id, path, payload FROM uats ORDER BY requirement_id"
    ):
        repo.uats[rid] = (root / rel, json.loads(payload))
    for did, rel, payload in con.execute(
        "SELECT id, path, payload FROM defects ORDER BY id"
    ):
        repo.defects[did] = (root / rel, json.loads(payload))
    for rel, payload in con.execute("SELECT path, payload FROM events ORDER BY path"):
        repo.events.append((root / rel, json.loads(payload)))
    return repo


def _load_repo_from_index() -> Repo:
    root = data_root()
    scanned = _scan_source_files(root)
    con = _connect_index(index_path())
    try:
        if not _ensure_index_schema(con):
            return _rebuild_index(con, root, scanned)
        refreshed = _refresh_index(con, root, scanned)
        if refreshed is not None:
            return refreshed
        return _repo_from_index(con, root, dict(scanned))
    finally:
        con.close()


def load_repo() -> Repo:
    if not _index_enabled():
        return _load_repo_from_files()
    try:
        return _load_repo_from_index()
    except sqlite3.Error:
        # A corrupt or concurrently locked index is disposable: rebuild once,
        # then fall back to direct parsing if SQLite is still unavailable.
        with contextlib.suppress(OSError):
            for suffix in ("", "-wal", "-shm"):
                Path(str(index_path()) + suffix).unlink()
        try:
            return _load_repo_from_index()
        except sqlite3.Error:
            return _load_repo_from_files()


class Validator:
    def __init__(self, repo: Repo, *, strict: bool = False) -> None:
        self.repo = repo
        self.strict = strict
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.legacy_warnings: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def legacy_warn(self, message: str) -> None:
        """Warnings for legacy backfill; displayed but not fatal under --strict."""
        self.legacy_warnings.append(message)

    def run(self) -> None:
        for rid, (path, data) in self.repo.requirements.items():
            self._validate_requirement(rid, path, data)
        for rid, (path, data) in self.repo.plans.items():
            self._validate_plan(rid, path, data)
        for rid, (path, data) in self.repo.uats.items():
            self._validate_uat(rid, path, data)
        for did, (path, data) in self.repo.defects.items():
            self._validate_defect(did, path, data)
        for path, data in self.repo.events:
            self._validate_event(path, data)
        self._cross_validate()
        self._scan_secrets()

    # ------------------------------------------------------------------ helpers
    def _text(
        self,
        data: dict[str, Any],
        key: str,
        where: str,
        *,
        required: bool = True,
        pattern: re.Pattern[str] | None = None,
        choices: set[str] | None = None,
    ) -> str:
        value = data.get(key)
        if value is None:
            if required:
                self.error(f"{where}: 缺少字段 {key}")
            return ""
        if not isinstance(value, str):
            self.error(f"{where}: {key} 必须是字符串")
            return ""
        if required and not value.strip():
            self.error(f"{where}: {key} 不能为空")
            return ""
        if pattern is not None and value and not pattern.match(value):
            self.error(f"{where}: {key} 格式不合法: {value!r}")
        if choices is not None and value not in choices:
            self.error(f"{where}: {key} 非法: {value!r}，允许 {sorted(choices)}")
        return value

    def _integer(
        self,
        data: dict[str, Any],
        key: str,
        where: str,
        *,
        required: bool = True,
        minimum: int | None = None,
    ) -> int | None:
        value = data.get(key)
        if value is None:
            if required:
                self.error(f"{where}: 缺少字段 {key}")
            return None
        if not isinstance(value, int) or isinstance(value, bool):
            self.error(f"{where}: {key} 必须是整数")
            return None
        if minimum is not None and value < minimum:
            self.error(f"{where}: {key} 必须 >= {minimum}")
        return value

    def _list(self, data: dict[str, Any], key: str, where: str, *, required: bool = False) -> list[Any]:
        value = data.get(key)
        if value is None:
            if required:
                self.error(f"{where}: 缺少字段 {key}")
            return []
        if not isinstance(value, list):
            self.error(f"{where}: {key} 必须是列表")
            return []
        return value

    def _iso_field(self, data: dict[str, Any], key: str, where: str, *, required: bool = True) -> None:
        value = data.get(key)
        if value is None:
            if required:
                self.error(f"{where}: 缺少字段 {key}")
            return
        if not is_iso(value):
            self.error(f"{where}: {key} 必须是 ISO 时间: {value!r}")

    # -------------------------------------------------------------- requirements
    def _validate_requirement(self, rid: str, path: Path, data: dict[str, Any]) -> None:
        where = display_path(path)
        self._integer(data, "schema_version", where, minimum=1)
        if data.get("schema_version") != SCHEMA_VERSION:
            self.error(f"{where}: schema_version 必须为 {SCHEMA_VERSION}")
        self._text(data, "id", where, pattern=REQ_ID_RE)
        if data.get("id") != rid:
            self.error(f"{where}: id 与目录不一致: {data.get('id')!r} != {rid!r}")
        self._text(data, "title", where)
        self._text(data, "slug", where, pattern=SLUG_RE)
        self._text(data, "type", where, choices=REQ_TYPES)
        self._text(data, "status", where, choices=REQ_STATUSES)
        self._text(data, "priority", where, choices=PRIORITIES)
        self._text(data, "owner", where)
        self._iso_field(data, "created_at", where)
        self._iso_field(data, "updated_at", where)
        self._integer(data, "revision", where, minimum=1)
        self._text(data, "goal", where)

        for dep in self._list(data, "depends_on", where):
            if not isinstance(dep, str) or not REQ_ID_RE.match(dep):
                self.error(f"{where}: depends_on 含非法需求 ID: {dep!r}")

        criteria = self._list(data, "acceptance_criteria", where, required=True)
        if not criteria:
            self.error(f"{where}: acceptance_criteria 不能为空")
        seen_ac: set[str] = set()
        for index, item in enumerate(criteria):
            item_where = f"{where}: acceptance_criteria[{index}]"
            if not isinstance(item, dict):
                self.error(f"{item_where} 必须是映射")
                continue
            ac_id = self._text(item, "id", item_where, pattern=AC_ID_RE)
            if ac_id in seen_ac:
                self.error(f"{item_where}: AC ID 重复: {ac_id}")
            seen_ac.add(ac_id)
            for key in ("given", "when", "then"):
                self._text(item, key, item_where)

        meta_cfg = load_config().get("meta")
        meta_cfg = meta_cfg if isinstance(meta_cfg, dict) else {}
        scope = data.get("scope") if isinstance(data.get("scope"), dict) else {}
        modules = {str(item) for item in (scope.get("modules") or [])}
        changelog = str(meta_cfg.get("changelog") or "skill 的 CHANGELOG.md")
        meta_ref = config_meta_ref()
        forbidden_modules = {
            str(item)
            for item in (meta_cfg.get("forbidden_requirement_modules") or [])
        }
        if modules & forbidden_modules:
            self.error(
                f"{where}: 元工程自身迭代不进入 requirements；"
                f"请记录到 {changelog}，提交用 Refs: {meta_ref}"
            )
        slug = str(data.get("slug") or "")
        forbidden_prefixes = tuple(
            str(item) for item in (meta_cfg.get("forbidden_slug_prefixes") or [])
        )
        if slug and forbidden_prefixes and slug.startswith(forbidden_prefixes):
            self.error(
                f"{where}: slug {slug!r} 属于元工程；"
                f"请记录到 {changelog}，提交用 Refs: {meta_ref}"
            )
        epic = str(data.get("epic") or "")
        forbidden_epics = tuple(
            str(item)
            for item in (meta_cfg.get("forbidden_epic_prefixes") or [])
        )
        if epic and forbidden_epics and epic.startswith(forbidden_epics):
            self.error(
                f"{where}: epic {epic!r} 属于元工程；"
                f"请记录到 {changelog}，提交用 Refs: {meta_ref}"
            )

        landed = data.get("landed")
        if landed is not None:
            if not isinstance(landed, dict):
                self.error(f"{where}: landed 必须是映射或 null")
            else:
                for key in ("commit", "tag"):
                    if not isinstance(landed.get(key), str) or not landed.get(key):
                        self.error(f"{where}: landed.{key} 不能为空")

        value = data.get("abandoned_reason")
        if value is not None and not isinstance(value, str):
            self.error(f"{where}: abandoned_reason 必须是字符串或 null")

        documents = data.get("documents")
        if documents is not None:
            if not isinstance(documents, dict):
                self.error(f"{where}: documents 必须是映射或 null")
            else:
                legacy = documents.get("legacy")
                if legacy is not None and not isinstance(legacy, bool):
                    self.error(f"{where}: documents.legacy 必须是布尔值")

        approval = data.get("approval")
        if approval is not None:
            if not isinstance(approval, dict):
                self.error(f"{where}: approval 必须是映射或 null")
            else:
                by = approval.get("by")
                if not isinstance(by, str) or not by.startswith("human:"):
                    self.error(f"{where}: approval.by 必须是 human:<name>")
                self._iso_field(approval, "at", f"{where}: approval")
                decision = approval.get("decision")
                if decision not in {"approved", "changes_requested"}:
                    self.error(f"{where}: approval.decision 非法: {decision!r}")
                for key in HASH_FIELDS:
                    value = approval.get(key)
                    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                        self.error(f"{where}: approval.{key} 必须是 sha256")
                comment = approval.get("comment")
                if comment is not None and not isinstance(comment, str):
                    self.error(f"{where}: approval.comment 必须是字符串或 null")

    # --------------------------------------------------------------------- plan
    def _validate_plan(self, rid: str, path: Path, data: dict[str, Any]) -> None:
        where = display_path(path)
        self._integer(data, "schema_version", where, minimum=1)
        if data.get("schema_version") != SCHEMA_VERSION:
            self.error(f"{where}: schema_version 必须为 {SCHEMA_VERSION}")
        if data.get("requirement_id") != rid:
            self.error(f"{where}: requirement_id 应为 {rid}")
        self._text(data, "status", where, choices=PLAN_STATUSES)
        self._iso_field(data, "updated_at", where, required=False)
        self._integer(data, "revision", where, required=False, minimum=1)

        document = data.get("document")
        if document is not None:
            if not isinstance(document, dict):
                self.error(f"{where}: document 必须是映射或 null")
            else:
                if document.get("path") != "plan.md":
                    self.error(f"{where}: document.path 必须是 plan.md")
                value = document.get("sha256")
                if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                    self.error(f"{where}: document.sha256 必须是 sha256")
                updated_at = document.get("updated_at")
                if updated_at is not None and not is_iso(updated_at):
                    self.error(f"{where}: document.updated_at 必须是 ISO 时间或 null")

        review = data.get("review")
        if review is not None:
            if not isinstance(review, dict):
                self.error(f"{where}: review 必须是映射或 null")
            else:
                status = review.get("status")
                if status not in {"pending", "approved", "changes_requested"}:
                    self.error(f"{where}: review.status 非法: {status!r}")
                by = review.get("by")
                if by is not None and (not isinstance(by, str) or not by.startswith("human:")):
                    self.error(f"{where}: review.by 必须是 human:<name> 或 null")
                at = review.get("at")
                if at is not None and not is_iso(at):
                    self.error(f"{where}: review.at 必须是 ISO 时间或 null")
                for key in HASH_FIELDS:
                    value = review.get(key)
                    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                        self.error(f"{where}: review.{key} 必须是 sha256")
                comment = review.get("comment")
                if comment is not None and not isinstance(comment, str):
                    self.error(f"{where}: review.comment 必须是字符串或 null")

        tasks = self._list(data, "tasks", where)
        seen: set[str] = set()
        for index, task in enumerate(tasks):
            task_where = f"{where}: tasks[{index}]"
            if not isinstance(task, dict):
                self.error(f"{task_where} 必须是映射")
                continue
            task_id = self._text(task, "id", task_where, pattern=TASK_ID_RE)
            if task_id in seen:
                self.error(f"{task_where}: 任务 ID 重复: {task_id}")
            seen.add(task_id)
            self._text(task, "title", task_where)
            self._text(task, "status", task_where, choices=TASK_STATUSES)
            for dep in self._list(task, "depends_on", task_where):
                if not isinstance(dep, str) or not TASK_ID_RE.match(dep):
                    self.error(f"{task_where}: depends_on 含非法任务 ID: {dep!r}")
            for key in ("files", "acceptance", "evidence"):
                values = self._list(task, key, task_where)
                if any(not isinstance(value, str) for value in values):
                    self.error(f"{task_where}: {key} 只能包含字符串")
            for ac_id in self._list(task, "ac_ids", task_where):
                if not isinstance(ac_id, str) or not AC_ID_RE.match(ac_id):
                    self.error(f"{task_where}: ac_ids 含非法 AC ID: {ac_id!r}")
            commit = task.get("commit")
            if commit is not None and not isinstance(commit, str):
                self.error(f"{task_where}: commit 必须是字符串或 null")
            for key in ("started_at", "done_at"):
                value = task.get(key)
                if value is not None and not is_iso(value):
                    self.error(f"{task_where}: {key} 必须是 ISO 时间或 null")

    # ---------------------------------------------------------------------- uat
    def _validate_uat(self, rid: str, path: Path, data: dict[str, Any]) -> None:
        where = display_path(path)
        self._integer(data, "schema_version", where, minimum=1)
        if data.get("schema_version") != SCHEMA_VERSION:
            self.error(f"{where}: schema_version 必须为 {SCHEMA_VERSION}")
        if data.get("requirement_id") != rid:
            self.error(f"{where}: requirement_id 应为 {rid}")
        self._text(data, "status", where, choices=UAT_STATUSES)

        cases = self._list(data, "cases", where)
        seen: set[str] = set()
        for index, case in enumerate(cases):
            case_where = f"{where}: cases[{index}]"
            if not isinstance(case, dict):
                self.error(f"{case_where} 必须是映射")
                continue
            case_id = self._text(case, "id", case_where, pattern=UAT_ID_RE)
            if case_id in seen:
                self.error(f"{case_where}: 用例 ID 重复: {case_id}")
            seen.add(case_id)
            self._text(case, "title", case_where)
            self._text(case, "priority", case_where, choices=CASE_PRIORITIES)
            self._text(case, "status", case_where, choices=CASE_STATUSES)
            for ac_id in self._list(case, "ac_ids", case_where):
                if not isinstance(ac_id, str) or not AC_ID_RE.match(ac_id):
                    self.error(f"{case_where}: ac_ids 含非法 AC ID: {ac_id!r}")
            for defect_id in self._list(case, "defect_ids", case_where):
                if not isinstance(defect_id, str) or not BUG_ID_RE.match(defect_id):
                    self.error(f"{case_where}: defect_ids 含非法缺陷 ID: {defect_id!r}")
            for key in ("steps", "evidence"):
                values = self._list(case, key, case_where)
                if any(not isinstance(value, str) for value in values):
                    self.error(f"{case_where}: {key} 只能包含字符串")
            self._text(case, "expected", case_where)
            self._validate_case_checks(case, case_where)
            tested_by = case.get("tested_by")
            if tested_by is not None and not isinstance(tested_by, str):
                self.error(f"{case_where}: tested_by 必须是字符串或 null")
            tested_at = case.get("tested_at")
            if tested_at is not None and not is_iso(tested_at):
                self.error(f"{case_where}: tested_at 必须是 ISO 时间或 null")
            report = case.get("report")
            if report is not None and not isinstance(report, str):
                self.error(f"{case_where}: report 必须是字符串或 null")

        signoff = data.get("signoff")
        if signoff is not None:
            if not isinstance(signoff, dict):
                self.error(f"{where}: signoff 必须是映射或 null")
            else:
                if not isinstance(signoff.get("required"), bool):
                    self.error(f"{where}: signoff.required 必须是布尔值")
                decision = signoff.get("decision")
                if decision not in (None, "accepted", "rejected"):
                    self.error(f"{where}: signoff.decision 非法: {decision!r}")
                by = signoff.get("by")
                if by is not None and not isinstance(by, str):
                    self.error(f"{where}: signoff.by 必须是字符串或 null")
                at = signoff.get("at")
                if at is not None and not is_iso(at):
                    self.error(f"{where}: signoff.at 必须是 ISO 时间或 null")

    def _validate_case_checks(self, case: dict[str, Any], where: str) -> None:
        """auto 用例必须声明可机械执行的 checks；human 用例不得声明。"""
        mode = case.get("mode")
        if mode is not None:
            self._text(case, "mode", where, choices=CASE_MODES)
        checks = self._list(case, "checks", where)
        if mode == "auto" and not checks:
            self.error(f"{where}: auto 用例必须声明 checks")
        if mode != "auto" and checks:
            self.error(f"{where}: 只有 auto 用例可以声明 checks")
        for index, check in enumerate(checks):
            check_where = f"{where}: checks[{index}]"
            if not isinstance(check, dict):
                self.error(f"{check_where} 必须是映射")
                continue
            run = check.get("run")
            if not isinstance(run, str) or not run.strip():
                self.error(f"{check_where}: run 必须是非空字符串")
            cwd = check.get("cwd")
            if cwd is not None:
                if not isinstance(cwd, str) or not cwd.strip():
                    self.error(f"{check_where}: cwd 必须是非空字符串")
                elif Path(cwd).is_absolute() or ".." in Path(cwd).parts:
                    self.error(f"{check_where}: cwd 必须是仓库内的相对路径")
            expect_exit = check.get("expect_exit")
            if expect_exit is not None and (
                not isinstance(expect_exit, int) or isinstance(expect_exit, bool)
            ):
                self.error(f"{check_where}: expect_exit 必须是整数")
            for key in ("expect_stdout_contains", "expect_stdout_not_contains"):
                values = self._list(check, key, check_where)
                if any(not isinstance(value, str) for value in values):
                    self.error(f"{check_where}: {key} 只能包含字符串")

    # ------------------------------------------------------------------- defect
    def _validate_defect(self, did: str, path: Path, data: dict[str, Any]) -> None:
        where = display_path(path)
        self._integer(data, "schema_version", where, minimum=1)
        if data.get("schema_version") != SCHEMA_VERSION:
            self.error(f"{where}: schema_version 必须为 {SCHEMA_VERSION}")
        self._text(data, "id", where, pattern=BUG_ID_RE)
        if data.get("id") != did:
            self.error(f"{where}: id 与文件名不一致: {data.get('id')!r} != {did!r}")
        self._text(data, "title", where)
        if data.get("status") in DEPRECATED_DEFECT_STATUSES:
            self.error(
                f"{where}: status={data.get('status')} 已废弃"
                "（验证中并入「已修复 · 待验证」），运行 `devopsctl defect-migrate --apply` 迁移"
            )
        else:
            self._text(data, "status", where, choices=DEFECT_STATUSES)
        self._text(data, "severity", where, choices=SEVERITIES)
        self._text(data, "priority", where, choices=PRIORITIES)
        self._text(data, "requirement_id", where, pattern=REQ_ID_RE)
        uat_case = data.get("uat_case_id")
        if uat_case is not None and not isinstance(uat_case, str):
            self.error(f"{where}: uat_case_id 必须是字符串或 null")
        self._text(data, "environment", where)
        for key in ("steps",):
            values = self._list(data, key, where, required=True)
            if any(not isinstance(value, str) for value in values):
                self.error(f"{where}: {key} 只能包含字符串")
        for key in ("expected", "actual"):
            self._text(data, key, where)
        self._iso_field(data, "created_at", where)
        self._iso_field(data, "updated_at", where)
        self._integer(data, "revision", where, minimum=1)
        for key in ("root_cause", "fix_commit"):
            value = data.get(key)
            if value is not None and not isinstance(value, str):
                self.error(f"{where}: {key} 必须是字符串或 null")
        retest = data.get("retest")
        if retest is not None:
            if not isinstance(retest, dict):
                self.error(f"{where}: retest 必须是映射或 null")
            else:
                status = retest.get("status")
                if status not in (None, "passed", "failed"):
                    self.error(f"{where}: retest.status 非法: {status!r}")
                by = retest.get("by")
                if by is not None and not isinstance(by, str):
                    self.error(f"{where}: retest.by 必须是字符串或 null")
                at = retest.get("at")
                if at is not None and not is_iso(at):
                    self.error(f"{where}: retest.at 必须是 ISO 时间或 null")

        deleted_at = data.get("deleted_at")
        if deleted_at is not None and not is_iso(deleted_at):
            self.error(f"{where}: deleted_at 必须是 ISO 时间或 null")
        for key in ("deleted_by", "delete_reason"):
            value = data.get(key)
            if value is not None and not isinstance(value, str):
                self.error(f"{where}: {key} 必须是字符串或 null")
        deleted_by = data.get("deleted_by")
        if deleted_by is not None and not str(deleted_by).startswith("human:"):
            self.error(f"{where}: deleted_by 必须是 human:<name>")

    # -------------------------------------------------------------------- event
    def _validate_event(self, path: Path, data: dict[str, Any]) -> None:
        where = display_path(path)
        self._integer(data, "schema_version", where, minimum=1)
        self._text(data, "id", where, pattern=EVENT_ID_RE)
        self._text(data, "entity", where)
        self._text(data, "type", where)
        actor = data.get("actor")
        if not isinstance(actor, dict):
            self.error(f"{where}: actor 必须是映射")
        else:
            actor_type = actor.get("type")
            if actor_type not in ACTOR_TYPES:
                self.error(f"{where}: actor.type 非法: {actor_type!r}")
            if not isinstance(actor.get("name"), str) or not actor.get("name"):
                self.error(f"{where}: actor.name 不能为空")
        self._iso_field(data, "at", where)
        refs = data.get("refs")
        if refs is not None and not isinstance(refs, dict):
            self.error(f"{where}: refs 必须是映射或 null")

    def _check_documents(
        self,
        rid: str,
        req: dict[str, Any],
        plan: dict[str, Any],
        doc_state: dict[str, Any],
        *,
        legacy: bool,
    ) -> None:
        cfg = documents_config()
        problems: list[str] = []

        requirement_text = str(doc_state.get("requirement_text") or "")
        plan_text = str(doc_state.get("plan_text") or "")
        if not requirement_text.strip():
            problems.append("缺少 requirement.md 或内容为空")
        else:
            missing = missing_sections(
                requirement_text,
                [str(item) for item in (cfg.get("requirement_sections") or [])],
            )
            if missing:
                problems.append(f"requirement.md 缺少章节: {', '.join(missing)}")
        if not plan_text.strip():
            problems.append("缺少 plan.md 或内容为空")
        else:
            missing = missing_sections(
                plan_text,
                [str(item) for item in (cfg.get("plan_sections") or [])],
            )
            if missing:
                problems.append(f"plan.md 缺少章节: {', '.join(missing)}")

        document = plan.get("document") if isinstance(plan.get("document"), dict) else {}
        review = plan.get("review") if isinstance(plan.get("review"), dict) else {}
        approval = req.get("approval") if isinstance(req.get("approval"), dict) else {}

        if document.get("sha256") != doc_state.get("plan_sha256"):
            problems.append("plan.document.sha256 与当前 plan.md 不一致")
        if review.get("status") != "approved":
            problems.append("缺少 human 计划评审（plan.review.status=approved）")
        if approval.get("decision") != "approved":
            problems.append("缺少 human 需求批准（requirement.approval.decision=approved）")
        for key in HASH_FIELDS:
            expected = doc_state.get(key)
            if review.get(key) != expected:
                problems.append(f"plan.review.{key} 与当前文档不一致")
            if approval.get(key) != expected:
                problems.append(f"requirement.approval.{key} 与当前文档不一致")
        if review and not str(review.get("by") or "").startswith("human:"):
            problems.append("plan.review.by 必须是 human:<name>")
        if approval and not str(approval.get("by") or "").startswith("human:"):
            problems.append("requirement.approval.by 必须是 human:<name>")

        if not problems:
            return
        message = f"{rid}: " + "; ".join(problems)
        if legacy:
            self.legacy_warn(message + "（legacy，补档后转 error）")
        else:
            self.error(message)

    # ------------------------------------------------------------ cross checks
    def _cross_validate(self) -> None:
        task_ids: dict[str, str] = {}
        uat_ids: dict[str, str] = {}

        for rid, (_, plan) in self.repo.plans.items():
            for task in plan.get("tasks") or []:
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id") or "").strip()
                if not task_id:
                    continue
                if task_id in task_ids:
                    self.error(f"任务 ID 全局重复: {task_id}（{task_ids[task_id]} / {rid}）")
                task_ids[task_id] = rid

        for rid, (_, uat) in self.repo.uats.items():
            for case in uat.get("cases") or []:
                if not isinstance(case, dict):
                    continue
                case_id = str(case.get("id") or "").strip()
                if not case_id:
                    continue
                if case_id in uat_ids:
                    self.error(f"UAT ID 全局重复: {case_id}（{uat_ids[case_id]} / {rid}）")
                uat_ids[case_id] = rid

        for rid, (path, req) in self.repo.requirements.items():
            req_dir = path.parent
            status = str(req.get("status") or "")
            plan_entry = self.repo.plans.get(rid)
            uat_entry = self.repo.uats.get(rid)
            plan = plan_entry[1] if plan_entry else {}
            uat = uat_entry[1] if uat_entry else {}
            tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
            cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
            defects = [
                d
                for _, (_, d) in self.repo.defects.items()
                if d.get("requirement_id") == rid
            ]

            for dep in req.get("depends_on") or []:
                if dep not in self.repo.requirements:
                    self.error(f"{rid}: 依赖的需求不存在: {dep}")

            ac_ids = {
                str(item.get("id"))
                for item in (req.get("acceptance_criteria") or [])
                if isinstance(item, dict)
            }
            doc_state = document_state(req_dir, req, uat)
            legacy = bool(doc_state.get("legacy"))
            docs_required = status in DOCS_REQUIRED_STATUSES
            uat_required = status in UAT_REQUIRED_STATUSES

            # 需求池、评审中与废弃不要求计划：从执行起才要求计划与任务。
            if status in {"in_progress", "acceptance", "done"}:
                if not plan_entry:
                    self.error(f"{rid}: 状态 {status} 需要 plan.yaml")
                else:
                    if status in {"in_progress", "acceptance"}:
                        # Allow a plan amendment / legacy backfill to be under
                        # review while implementation or acceptance continues.
                        allowed_plan_status = {
                            "approved",
                            "active",
                            "completed",
                            "review",
                        }
                    else:  # done
                        allowed_plan_status = {"approved", "active", "completed"}
                        if legacy:
                            allowed_plan_status.add("review")
                    if plan.get("status") not in allowed_plan_status:
                        self.error(
                            f"{rid}: 计划状态不满足 {status} 门禁"
                            f"（plan.status={plan.get('status')!r}）"
                        )
                    if not tasks:
                        self.error(f"{rid}: 计划没有任务")

            if status == "in_progress" and tasks and not any(
                t.get("status") in {"in_progress", "done"} for t in tasks
            ):
                self.warn(f"{rid}: in_progress 但没有任何任务开始")

            if status in {"acceptance", "done"}:
                unfinished = [str(t.get("id")) for t in tasks if t.get("status") != "done"]
                if unfinished:
                    self.error(f"{rid}: 仍有未完成任务: {', '.join(unfinished)}")

            for task in tasks:
                if task.get("status") == "done":
                    if not task.get("commit") and not (task.get("evidence") or []):
                        message = f"{rid}: 任务 {task.get('id')} 已 done 但没有 commit/evidence"
                        if self.strict:
                            self.error(message)
                        else:
                            self.warn(message)

            if docs_required:
                covered_ac: set[str] = set()
                for task in tasks:
                    task_ac = [str(item) for item in (task.get("ac_ids") or [])]
                    covered_ac.update(task_ac)
                    if legacy:
                        continue
                    if not task.get("files"):
                        self.error(f"{rid}: 任务 {task.get('id')} 缺少 files")
                    if not task.get("acceptance"):
                        self.error(f"{rid}: 任务 {task.get('id')} 缺少 acceptance")
                    if not task_ac:
                        self.error(f"{rid}: 任务 {task.get('id')} 缺少 ac_ids")
                missing_ac = sorted(ac_ids - covered_ac)
                if missing_ac:
                    message = f"{rid}: 任务未覆盖 AC: {', '.join(missing_ac)}"
                    if legacy:
                        self.legacy_warn(message)
                    else:
                        self.error(message)

            if uat_required:
                must = [c for c in cases if c.get("priority") == "must"]
                if not cases:
                    message = f"{rid}: 状态 {status} 需要 UAT 用例"
                    if legacy:
                        self.legacy_warn(message)
                    else:
                        self.error(message)
                if not must:
                    message = f"{rid}: 至少需要一个 must UAT 用例"
                    if legacy:
                        self.legacy_warn(message)
                    else:
                        self.error(message)
                covered_uat: set[str] = set()
                for case in cases:
                    covered_uat.update(str(item) for item in (case.get("ac_ids") or []))
                missing_uat = sorted(ac_ids - covered_uat)
                if missing_uat:
                    message = f"{rid}: UAT 未覆盖 AC: {', '.join(missing_uat)}"
                    if legacy:
                        self.legacy_warn(message)
                    else:
                        self.error(message)

            if docs_required:
                self._check_documents(rid, req, plan, doc_state, legacy=legacy)

            if status == "done":
                must = [c for c in cases if c.get("priority") == "must"]
                if not must:
                    self.error(f"{rid}: 验收至少需要一个 must UAT 用例")
                failed = [str(c.get("id")) for c in must if c.get("status") != "passed"]
                if failed:
                    self.error(f"{rid}: must UAT 未通过: {', '.join(failed)}")
                signoff = uat.get("signoff") or {}
                if signoff.get("decision") != "accepted":
                    self.error(f"{rid}: 缺少 human 验收签收（signoff.decision=accepted）")
                signer = str(signoff.get("by") or "")
                if signer and not signer.startswith("human:"):
                    self.error(f"{rid}: 验收签收人必须是 human:<name>，得到 {signer!r}")
                blocking = [
                    str(d.get("id"))
                    for d in defects
                    if d.get("severity") in {"S1", "S2"}
                    and d.get("status") in OPEN_DEFECT_STATUSES
                    and not d.get("deleted_at")
                ]
                if blocking:
                    self.error(f"{rid}: 存在未关闭 S1/S2 缺陷: {', '.join(blocking)}")

            if status == "abandoned" and not req.get("abandoned_reason"):
                self.warn(f"{rid}: abandoned 但没有 abandoned_reason")

            for case in cases:
                case_id = case.get("id")
                case_status = case.get("status")
                tested_by = str(case.get("tested_by") or "")
                by_machine = bool(tested_by) and not tested_by.startswith("human:")
                if case_status == "passed" and by_machine:
                    self.warn(f"{rid}: UAT {case_id} 标为 passed 但 tested_by 不是 human:<name>")
                if case_status == "executed" and case_mode(case) != "auto":
                    self.error(f"{rid}: UAT {case_id} 状态 executed 只适用于 auto 用例")
                if case_mode(case) == "auto" and by_machine and case_status in {"executed", "failed"}:
                    if not (case.get("evidence") or []):
                        self.error(
                            f"{rid}: auto UAT {case_id} 由 {tested_by} 记录 {case_status} 但没有 evidence"
                        )
                    elif not report_path_exists(req_dir, case.get("report")):
                        self.error(
                            f"{rid}: auto UAT {case_id} 由 {tested_by} 记录 {case_status} "
                            f"但报告不存在: {case.get('report')!r}"
                        )
                for defect_id in case.get("defect_ids") or []:
                    if defect_id not in self.repo.defects:
                        self.error(f"{rid}: UAT {case.get('id')} 引用了不存在的缺陷 {defect_id}")

        for rid, (path, plan) in self.repo.plans.items():
            if rid not in self.repo.requirements:
                self.error(f"{path}: 计划对应的需求不存在: {rid}")
            for task in plan.get("tasks") or []:
                if isinstance(task, dict):
                    for dep in task.get("depends_on") or []:
                        if dep not in task_ids:
                            self.error(f"{path}: 任务 {task.get('id')} 依赖不存在的任务 {dep}")

        for rid, (path, uat) in self.repo.uats.items():
            if rid not in self.repo.requirements:
                self.error(f"{path}: UAT 对应的需求不存在: {rid}")
            for case in uat.get("cases") or []:
                if isinstance(case, dict):
                    for ac_id in case.get("ac_ids") or []:
                        req = self.repo.requirements.get(rid, (None, {}))[1]
                        valid = {
                            str(item.get("id"))
                            for item in (req.get("acceptance_criteria") or [])
                            if isinstance(item, dict)
                        }
                        if ac_id not in valid:
                            self.error(f"{path}: UAT {case.get('id')} 引用了不存在的 AC {ac_id}")

        for did, (path, defect) in self.repo.defects.items():
            rid = str(defect.get("requirement_id") or "")
            if rid not in self.repo.requirements:
                self.error(f"{path}: 缺陷关联的需求不存在: {rid}")
            case_id = defect.get("uat_case_id")
            if case_id and case_id not in uat_ids:
                self.error(f"{path}: 缺陷关联的 UAT 不存在: {case_id}")
            status = str(defect.get("status") or "")
            if status in {"fixed", "closed"} and not defect.get("fix_commit"):
                message = f"{did}: 状态 {status} 但没有 fix_commit"
                if self.strict:
                    self.error(message)
                else:
                    self.warn(message)
            if status == "closed":
                retest = defect.get("retest") or {}
                if retest.get("status") != "passed":
                    self.error(f"{did}: closed 需要 retest.status=passed")
                if not str(retest.get("by") or "").startswith("human:"):
                    self.warn(f"{did}: closed 但 retest.by 不是 human:<name>")

        for path, event in self.repo.events:
            entity = str(event.get("entity") or "")
            if entity.startswith("REQ-") and entity not in self.repo.requirements:
                self.error(f"{path}: 事件引用了不存在的需求 {entity}")
            elif entity.startswith("BUG-") and entity not in self.repo.defects:
                self.error(f"{path}: 事件引用了不存在的缺陷 {entity}")
            refs = event.get("refs") or {}
            if isinstance(refs, dict):
                task_id = refs.get("task")
                if task_id and task_id not in task_ids:
                    self.error(f"{path}: 事件引用了不存在的任务 {task_id}")
                defect_id = refs.get("defect")
                if defect_id and defect_id not in self.repo.defects:
                    self.error(f"{path}: 事件引用了不存在的缺陷 {defect_id}")

        event_ids: set[str] = set()
        for path, event in self.repo.events:
            event_id = str(event.get("id") or "")
            if event_id in event_ids:
                self.error(f"{path}: 事件 ID 重复: {event_id}")
            event_ids.add(event_id)

    # ------------------------------------------------------------------ secrets
    def _scan_secrets(self) -> None:
        root = data_root()
        skip_dirs = {"generated", ".git", "__pycache__"}
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if any(part in skip_dirs for part in relative.parts):
                continue
            if path.suffix.lower() not in {".yaml", ".yml", ".md", ".json"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if "-----BEGIN " in text and "PRIVATE KEY-----" in text:
                self.error(f"{display_path(path)}: 发现私钥内容，禁止写入数据区")
            for line_no, line in enumerate(text.splitlines(), start=1):
                if line.lstrip().startswith("#"):
                    continue
                match = SECRET_LINE_RE.search(line)
                if not match:
                    continue
                value = match.group(2).strip().strip("'\"")
                lowered = value.lower()
                if lowered in SECRET_PLACEHOLDERS or lowered.startswith(("${", "<", "env:", "secret:")):
                    continue
                if value in {"|", ">"}:
                    continue
                self.error(
                    f"{display_path(path)}:{line_no}: 疑似明文密钥 {match.group(1)}，"
                    "请改用环境变量引用"
                )


# ---------------------------------------------------------------- commit message
def validate_commit_message(
    text: str,
    repo: Repo,
    *,
    staged_paths: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    subject = next((line.strip() for line in lines if line.strip()), "")
    if not subject:
        return ["提交信息为空"], warnings
    if subject.startswith(("Merge ", "Revert ")):
        return errors, warnings

    match = COMMIT_RE.match(subject)
    if not match:
        errors.append("提交标题必须符合 `<type>(<scope>): <subject>`")
        return errors, warnings

    commit_type = match.group("type")
    scope = match.group("scope")
    title = match.group("subject").strip()
    if commit_type not in config_commit_types():
        errors.append(f"非法提交类型 {commit_type!r}")
    scopes = config_commit_scopes()
    if scope and scopes is not None and scope not in scopes:
        errors.append(f"非法 scope {scope!r}，允许 {sorted(scopes)}")
    max_subject = config_max_subject()
    if len(subject) > max_subject:
        errors.append(f"提交标题超过 {max_subject} 字符（当前 {len(subject)}）")
    if title.endswith("."):
        errors.append("提交标题不要以句号结尾")
    if not title:
        errors.append("提交标题不能为空")

    refs: list[str] = []
    for line in lines:
        if re.match(r"(?i)^refs:\s*", line):
            refs.extend(parse_task_refs(line.split(":", 1)[1]))
    if not refs:
        errors.append("提交信息缺少 `Refs: REQ-xxxx`（或 BUG/TASK）")
        return errors, warnings

    has_business_ref = any(
        REQ_ID_RE.match(ref) or BUG_ID_RE.match(ref) for ref in refs
    )
    meta_ref = config_meta_ref()
    if staged_paths:
        meta_paths = [path for path in staged_paths if is_meta_path(path)]
        business_paths = [path for path in staged_paths if is_business_path(path)]
        unclassified = [
            path
            for path in staged_paths
            if not is_meta_path(path) and not is_business_path(path)
        ]

        if meta_paths and business_paths:
            errors.append(
                "元工程变更与业务变更请分开提交：staged 同时包含 "
                f"元工程路径（{', '.join(sorted(set(meta_paths))[:3])}）"
                f"与业务路径（{', '.join(sorted(set(business_paths))[:3])}）"
            )
        if meta_ref in refs and business_paths:
            errors.append(
                f"Refs: {meta_ref} 提交不得包含业务路径；业务变更请引用 REQ/BUG"
            )
        if business_paths and not has_business_ref:
            errors.append("业务路径提交必须引用 REQ-xxxx 或 BUG-xxxx")
        if meta_paths and not business_paths:
            if meta_ref not in refs:
                errors.append(f"元工程路径提交请使用 `Refs: {meta_ref}`")
            elif has_business_ref:
                errors.append(
                    f"元工程路径提交不要引用业务 REQ/BUG；请使用 `Refs: {meta_ref}`"
                )
        if unclassified:
            warnings.append(
                "以下路径未归类为元工程或业务路径（检查项目配置的 paths.meta / "
                "paths.business），请确认提交边界: "
                + ", ".join(sorted(set(unclassified)))
            )

    task_ids = repo.task_index()
    for ref in refs:
        if ref == meta_ref:
            continue
        if REQ_ID_RE.match(ref):
            if ref not in repo.requirements:
                errors.append(f"Refs 中的需求不存在: {ref}")
        elif BUG_ID_RE.match(ref):
            if ref not in repo.defects:
                errors.append(f"Refs 中的缺陷不存在: {ref}")
        elif TASK_ID_RE.match(ref):
            if ref not in task_ids:
                errors.append(f"Refs 中的任务不存在: {ref}")
        else:
            errors.append(f"Refs 含非法 ID: {ref!r}")

    return errors, warnings


def commit_msg_command(path: str) -> int:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"无法读取提交信息: {exc}\n")
        return 2
    repo = load_repo()
    errors, warnings = validate_commit_message(
        text,
        repo,
        staged_paths=git_staged_paths(),
    )
    for warning in warnings:
        print(f"警告: {warning}", file=sys.stderr)
    for error in errors:
        print(f"错误: {error}", file=sys.stderr)
    if errors:
        return 1
    return 0


# ----------------------------------------------------------------------- events
def append_event(
    repo: Repo,
    *,
    entity: str,
    event_type: str,
    actor: dict[str, str],
    note: str = "",
    from_status: str | None = None,
    to_status: str | None = None,
    refs: dict[str, Any] | None = None,
    target_dir: Path | None = None,
) -> Path:
    event_id = next_id(repo.event_ids() | archived_event_ids(), "EVT", 6)
    stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%z")
    data = {
        "schema_version": SCHEMA_VERSION,
        "id": event_id,
        "entity": entity,
        "type": event_type,
        "from": from_status,
        "to": to_status,
        "actor": actor,
        "at": now_iso(),
        "note": note,
        "refs": refs or {"commit": None, "task": None, "defect": None},
    }
    if target_dir is None:
        if entity.startswith("REQ-") and entity in repo.requirements:
            target_dir = repo.requirements[entity][0].parent / "events"
        elif entity.startswith("BUG-"):
            target_dir = defects_dir() / "events"
        else:
            raise DevopsError(f"无法确定事件目录: {entity}")
    target = target_dir / f"{stamp}-{event_id}.yaml"
    write_yaml(target, data)
    repo.events.append((target, data))
    return target


def _requirement_dir(repo: Repo, rid: str) -> Path:
    if rid not in repo.requirements:
        raise DevopsError(f"需求不存在: {rid}")
    return repo.requirements[rid][0].parent


def _save_requirement(repo: Repo, rid: str, data: dict[str, Any]) -> None:
    path = repo.requirements[rid][0]
    data["updated_at"] = now_iso()
    data["revision"] = int(data.get("revision") or 0) + 1
    write_yaml(path, data)


def _save_plan(repo: Repo, rid: str, data: dict[str, Any]) -> None:
    path = repo.plans[rid][0]
    data["updated_at"] = now_iso()
    data["revision"] = int(data.get("revision") or 0) + 1
    write_yaml(path, data)


def _save_uat(repo: Repo, rid: str, data: dict[str, Any]) -> None:
    path = repo.uats[rid][0]
    data["updated_at"] = now_iso()
    data["revision"] = int(data.get("revision") or 0) + 1
    write_yaml(path, data)


def _save_defect(repo: Repo, did: str, data: dict[str, Any]) -> None:
    path = repo.defects[did][0]
    data["updated_at"] = now_iso()
    data["revision"] = int(data.get("revision") or 0) + 1
    write_yaml(path, data)


# -------------------------------------------------------------------- reporting
def print_issues(errors: list[str], warnings: list[str], *, quiet: bool = False) -> None:
    if quiet:
        for warning in warnings:
            print(f"警告: {warning}")
        for error in errors:
            print(f"错误: {error}")
        if errors:
            print(f"汇总: {len(errors)} 个错误，{len(warnings)} 个警告。")
        elif warnings:
            print(f"OK（{len(warnings)} 个警告）")
        else:
            print("OK")
        return
    for warning in warnings:
        print(f"警告: {warning}")
    for error in errors:
        print(f"错误: {error}")
    if not errors and not warnings:
        print("校验通过，无错误或警告。")
    else:
        print(f"汇总: {len(errors)} 个错误，{len(warnings)} 个警告。")


def run_validation(*, strict: bool, quiet: bool = False) -> int:
    try:
        repo = load_repo()
    except DevopsError as exc:
        print(f"错误: {exc}")
        return 1
    validator = Validator(repo, strict=strict)
    validator.run()
    warnings = validator.warnings + validator.legacy_warnings
    print_issues(validator.errors, warnings, quiet=quiet)
    if validator.errors:
        return 1
    if strict and warnings:
        return 1
    return 0


def command_board(args: argparse.Namespace | None = None) -> int:
    repo = load_repo()
    columns = (load_config().get("board") or {}).get("columns") or []
    if args is not None and getattr(args, "json", False):
        payload = {"columns": [], "total": len(repo.requirements)}
        for column in columns:
            if not isinstance(column, dict):
                continue
            statuses = {str(item) for item in (column.get("statuses") or [])}
            items = [
                {
                    "id": rid,
                    "title": req.get("title"),
                    "status": req.get("status"),
                    "priority": req.get("priority"),
                }
                for rid, (_, req) in sorted(repo.requirements.items())
                if req.get("status") in statuses
            ]
            payload["columns"].append(
                {
                    "key": column.get("key"),
                    "title": column.get("title"),
                    "items": items,
                }
            )
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return 0
    print("DevOps Board")
    print("=" * 60)
    for column in columns:
        if not isinstance(column, dict):
            continue
        title = str(column.get("title") or column.get("key") or "?")
        statuses = {str(item) for item in (column.get("statuses") or [])}
        rows = [
            f"{rid} [{req.get('priority')}] {req.get('title')}"
            for rid, (_, req) in sorted(repo.requirements.items())
            if req.get("status") in statuses
        ]
        print(f"\n{title} ({len(rows)})")
        for row in rows or ["-"]:
            print(f"  {row}")
    return 0


def _limit_events(events: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    if limit is None:
        return events
    if limit <= 0:
        return []
    return events[-limit:]


def command_trace(entity: str, as_json: bool = False, event_limit: int | None = None) -> int:
    repo = load_repo()
    if entity.startswith("REQ-"):
        if entity not in repo.requirements:
            print(f"需求不存在: {entity}")
            return 1
        req = repo.requirements[entity][1]
        plan = repo.plans.get(entity, (None, {}))[1]
        uat = repo.uats.get(entity, (None, {}))[1]
        defects = [
            d for _, (_, d) in repo.defects.items() if d.get("requirement_id") == entity
        ]
        all_events = [
            e for _, e in repo.events if e.get("entity") == entity
        ]
        events = _limit_events(all_events, event_limit)
        if as_json:
            print(
                json.dumps(
                    {
                        "requirement": req,
                        "plan": plan,
                        "uat": uat,
                        "defects": defects,
                        "events": events,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        print(f"{entity} [{req.get('status')}] {req.get('title')}")
        print(f"  priority: {req.get('priority')}  owner: {req.get('owner')}")
        print(f"  goal: {req.get('goal')}")
        print(f"  plan: {plan.get('status') or '-'}")
        review = plan.get("review") or {}
        print(f"  plan review: {review.get('status') or '-'} by {review.get('by') or '-'}")
        approval = req.get("approval") or {}
        print(f"  approval: {approval.get('decision') or '-'} by {approval.get('by') or '-'}")
        for task in plan.get("tasks") or []:
            print(
                f"    {task.get('id')} [{task.get('status')}] {task.get('title')}"
                f"  commit={task.get('commit') or '-'}"
            )
        cases = uat.get("cases") or []
        print(f"  uat: {uat.get('status') or '-'} ({len(cases)} cases)")
        for case in cases:
            print(f"    {case.get('id')} [{case.get('status')}] {case.get('title')}")
        signoff = uat.get("signoff") or {}
        print(f"  signoff: {signoff.get('decision') or '-'} by {signoff.get('by') or '-'}")
        print(f"  defects: {', '.join(d.get('id', '?') for d in defects) or '-'}")
        suffix = "" if event_limit is None else f"（显示 {len(events)}/{len(all_events)} 条，--events 可调整）"
        print(f"  events{suffix}:")
        for event in events:
            print(
                f"    {event.get('at')} {event.get('id')} {event.get('type')}"
                f" {event.get('from') or '-'} -> {event.get('to') or '-'}"
            )
        return 0

    if entity.startswith("BUG-"):
        if entity not in repo.defects:
            print(f"缺陷不存在: {entity}")
            return 1
        defect = repo.defects[entity][1]
        if as_json:
            print(json.dumps(defect, ensure_ascii=False, indent=2))
            return 0
        status = str(defect.get("status") or "")
        state = defect_state(status)
        print(f"{entity} [{_defect_label(status)}] {defect.get('title')}")
        if defect.get("deleted_at"):
            print(
                f"  deleted: {defect.get('deleted_at')} by {defect.get('deleted_by')}"
            )
            if defect.get("delete_reason"):
                print(f"  reason: {defect.get('delete_reason')}")
        print(f"  severity: {defect.get('severity')}  priority: {defect.get('priority')}")
        print(f"  requirement: {defect.get('requirement_id')}  uat: {defect.get('uat_case_id')}")
        print(f"  fix_commit: {defect.get('fix_commit') or '-'}")
        print(f"  retest: {defect.get('retest')}")
        if state["next"] and not defect.get("deleted_at"):
            print(f"  下一步: {state['next']}（{state['owner']}）")
            actions = defect_actions(status)
            if actions:
                print("  可执行: " + "；".join(f"{item['label']} -> {item['to']}" for item in actions))
        return 0

    print(f"未知实体: {entity}")
    return 1


# ---------------------------------------------------------------------- commands
def _documents_changed_since_review(
    req: dict[str, Any], plan: dict[str, Any], doc_state: dict[str, Any]
) -> bool | None:
    recorded: dict[str, Any] | None = None
    approval = req.get("approval")
    review = plan.get("review")
    if isinstance(approval, dict) and approval.get("plan_sha256"):
        recorded = approval
    elif isinstance(review, dict) and review.get("plan_sha256"):
        recorded = review
    if not recorded:
        return None
    return any(recorded.get(key) != doc_state.get(key) for key in HASH_FIELDS)


def _brief_requirement(repo: Repo, rid: str, event_limit: int) -> dict[str, Any]:
    req_path, req = repo.requirements[rid]
    plan = repo.plans.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    req_dir = req_path.parent
    status = str(req.get("status") or "")
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    must = [c for c in cases if c.get("priority") == "must"]
    unfinished = [
        {"id": t.get("id"), "status": t.get("status"), "title": t.get("title")}
        for t in tasks
        if t.get("status") != "done"
    ]
    pending_must = [
        {"id": c.get("id"), "status": c.get("status"), "mode": case_mode(c)}
        for c in must
        if c.get("status") != "passed"
    ]
    auto_pending = [
        str(c.get("id"))
        for c in cases
        if case_mode(c) == "auto" and c.get("status") in {"not_run", "failed"}
    ]
    executed_pending = [
        str(c.get("id")) for c in cases if c.get("status") == "executed"
    ]
    open_defects = [
        {
            "id": did,
            "severity": d.get("severity"),
            "status": d.get("status"),
            "title": d.get("title"),
        }
        for did, (_, d) in sorted(repo.defects.items())
        if d.get("requirement_id") == rid
        and d.get("status") not in {"closed", "wontfix"}
        and not d.get("deleted_at")
    ]
    doc_state = document_state(req_dir, req, uat)
    review = plan.get("review") if isinstance(plan.get("review"), dict) else {}
    plan_gate_errors: list[str] = []
    next_steps: list[str] = []
    if status == "draft":
        next_steps.append(f"transition {rid} --to review --actor agent:claude")
    elif status == "review":
        if plan.get("status") == "review" and review.get("status") == "pending":
            next_steps.append(
                f"plan-review --requirement {rid} --decision approved "
                "--actor human:<name> --comment \"<评审意见>\""
            )
        else:
            gate_errors, _ = _plan_submit_errors(req_dir, req, plan, uat)
            plan_gate_errors = gate_errors
            next_steps.append(f"plan-submit --requirement {rid} --actor agent:claude")
    elif status == "in_progress":
        if unfinished:
            first = unfinished[0]
            next_steps.append(
                f"task-set --requirement {rid} --task {first['id']} "
                "--status done --commit <sha> --actor agent:claude"
            )
            if len(unfinished) > 1:
                next_steps.append(f"其余未完成任务: {', '.join(str(t['id']) for t in unfinished[1:])}")
        else:
            next_steps.append(f"transition {rid} --to acceptance --actor agent:claude")
    elif status == "acceptance":
        if auto_pending:
            next_steps.append(f"uat-run --requirement {rid} --actor agent:claude")
        signoff = uat.get("signoff") if isinstance(uat.get("signoff"), dict) else {}
        if pending_must:
            for item in pending_must:
                if item["mode"] == "auto":
                    continue
                next_steps.append(
                    f"执行/编写验收报告后由 human 记录: uat-result --requirement {rid} "
                    f"--case {item['id']} --status passed --actor human:<name>"
                )
            if executed_pending:
                next_steps.append(
                    f"human 审查报告并确认 executed 用例: {', '.join(executed_pending)}"
                )
        elif signoff.get("decision") != "accepted":
            next_steps.append(
                f"signoff --requirement {rid} --decision accepted --actor human:<name> --comment \"<结论>\""
            )
        else:
            next_steps.append(f"transition {rid} --to done --actor human:<name>")
    elif status == "done":
        if not req.get("landed"):
            next_steps.append(f"land --requirement {rid} --commit <sha> --tag <tag> --actor agent:claude")
        else:
            next_steps.append("已完成；无需操作")
    elif status == "abandoned":
        next_steps.append(f"transition {rid} --to draft --actor human:<name> --reason \"<原因>\"")
    events = [
        {
            "at": e.get("at"),
            "type": e.get("type"),
            "from": e.get("from"),
            "to": e.get("to"),
            "note": e.get("note"),
        }
        for _, e in repo.events
        if e.get("entity") == rid
    ]
    return {
        "id": rid,
        "title": req.get("title"),
        "status": status,
        "priority": req.get("priority"),
        "goal": req.get("goal"),
        "plan": {
            "status": plan.get("status"),
            "review": review.get("status"),
            "review_comment": review.get("comment"),
            "tasks_total": len(tasks),
            "tasks_done": sum(1 for t in tasks if t.get("status") == "done"),
            "unfinished": unfinished,
        },
        "uat": {
            "status": uat.get("status"),
            "total": len(cases),
            "must_total": len(must),
            "must_passed": sum(1 for c in must if c.get("status") == "passed"),
            "pending_must": pending_must,
            "executed_pending": executed_pending,
        },
        "defects_open": open_defects,
        "documents": {
            "requirement_present": bool(doc_state.get("requirement_text")),
            "plan_present": bool(doc_state.get("plan_text")),
            "changed_since_review": _documents_changed_since_review(req, plan, doc_state),
        },
        "plan_gate_errors": plan_gate_errors,
        "next": next_steps,
        "events": _limit_events(events, event_limit),
    }


def command_brief(args: argparse.Namespace) -> int:
    repo = load_repo()
    entity = args.entity
    if entity.startswith("REQ-"):
        if entity not in repo.requirements:
            raise DevopsError(f"需求不存在: {entity}")
        data = _brief_requirement(repo, entity, args.events)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            return 0
        plan_info = data["plan"]
        uat_info = data["uat"]
        print(f"{data['id']} [{data['status']}] {data['title']}")
        print(f"goal: {data['goal']}")
        print(
            f"plan: {plan_info['status'] or '-'}"
            f" / review={plan_info['review'] or '-'}"
            f" / tasks {plan_info['tasks_done']}/{plan_info['tasks_total']}"
        )
        if plan_info["unfinished"]:
            for task in plan_info["unfinished"]:
                print(f"  task {task['id']} [{task['status']}] {task['title']}")
        print(
            f"uat: {uat_info['status'] or '-'}"
            f" / must {uat_info['must_passed']}/{uat_info['must_total']}"
        )
        if uat_info["pending_must"]:
            print(
                "  pending: "
                + ", ".join(
                    f"{item['id']}[{item['status']}]" for item in uat_info["pending_must"]
                )
            )
        if data["defects_open"]:
            print(
                "defects: "
                + ", ".join(
                    f"{d['id']}[{d['severity']}/{d['status']}]" for d in data["defects_open"]
                )
            )
        else:
            print("defects: -")
        print(
            "documents:"
            f" requirement={'ok' if data['documents']['requirement_present'] else 'missing'}"
            f" plan={'ok' if data['documents']['plan_present'] else 'missing'}"
            f" changed_since_review={data['documents']['changed_since_review']}"
        )
        if data["plan_gate_errors"]:
            print("plan_gate:")
            for error in data["plan_gate_errors"]:
                print(f"  - {error}")
        if data["next"]:
            print("next:")
            for step in data["next"]:
                print(f"  {step}")
        if data["events"]:
            print(f"events (last {len(data['events'])}):")
            for event in data["events"]:
                print(
                    f"  {event['at']} {event['type']}"
                    f" {event['from'] or '-'} -> {event['to'] or '-'}"
                )
        return 0
    if entity.startswith("BUG-"):
        if entity not in repo.defects:
            raise DevopsError(f"缺陷不存在: {entity}")
        defect = repo.defects[entity][1]
        status = str(defect.get("status") or "")
        state = defect_state(status)
        events = [
            {"at": e.get("at"), "type": e.get("type"), "note": e.get("note")}
            for _, e in repo.events
            if e.get("entity") == entity
        ]
        data = {
            "id": entity,
            "title": defect.get("title"),
            "status": status,
            "severity": defect.get("severity"),
            "priority": defect.get("priority"),
            "requirement_id": defect.get("requirement_id"),
            "uat_case_id": defect.get("uat_case_id"),
            "deleted": bool(defect.get("deleted_at")),
            "next": state.get("next"),
            "owner": state.get("owner"),
            "actions": defect_actions(status) if not defect.get("deleted_at") else [],
            "events": _limit_events(events, args.events),
        }
        if args.json:
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            return 0
        print(f"{entity} [{status}] {data['title']}")
        print(f"severity: {data['severity']}  priority: {data['priority']}")
        print(f"requirement: {data['requirement_id']}  uat: {data['uat_case_id']}")
        print(f"next: {data['next'] or '-'}（{data['owner'] or '-'}）")
        if data["actions"]:
            print("actions: " + "; ".join(f"{a['label']} -> {a['to']}" for a in data["actions"]))
        return 0
    raise DevopsError(f"未知实体: {entity}")


def _load_patch_object(args: argparse.Namespace) -> dict[str, Any]:
    raw = getattr(args, "patch", None)
    patch_file = getattr(args, "patch_file", None)
    if patch_file is not None:
        if patch_file == "-":
            text = sys.stdin.read()
        else:
            text = Path(patch_file).expanduser().read_text(encoding="utf-8")
    else:
        text = str(raw or "")
        if text.startswith("@"):
            text = Path(text[1:]).expanduser().read_text(encoding="utf-8")
        elif text == "-":
            text = sys.stdin.read()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DevopsError(f"patch 不是合法 JSON: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise DevopsError("patch 必须是非空 JSON 对象")
    return data


def _validate_patch_keys(patch: dict[str, Any], allowed: set[str], label: str) -> None:
    illegal = sorted(set(patch) - allowed)
    if illegal:
        raise DevopsError(
            f"{label} 不允许直接修改字段: {', '.join(illegal)}（可用: {', '.join(sorted(allowed))}）"
        )


REQ_PATCH_KEYS = {
    "title",
    "type",
    "priority",
    "epic",
    "owner",
    "depends_on",
    "goal",
    "non_goals",
    "acceptance_criteria",
    "scope",
    "risks",
    "open_questions",
}
PLAN_PATCH_KEYS = {"approach", "decisions", "tasks", "source_plan"}
UAT_PATCH_KEYS = {"cases"}


def command_req_update(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.requirements:
        raise DevopsError(f"需求不存在: {rid}")
    patch = _load_patch_object(args)
    _validate_patch_keys(patch, REQ_PATCH_KEYS, "requirement.yaml")
    req = repo.requirements[rid][1]
    req.update(patch)
    _save_requirement(repo, rid, req)
    fields = ", ".join(sorted(patch))
    append_event(
        repo,
        entity=rid,
        event_type="requirement_updated",
        actor=actor_from_text(args.actor),
        note=args.note or f"更新字段: {fields}",
    )
    print(f"{rid}: 更新 {fields}")
    return 0


def command_plan_update(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.plans:
        raise DevopsError(f"计划不存在: {rid}")
    patch = _load_patch_object(args)
    _validate_patch_keys(patch, PLAN_PATCH_KEYS, "plan.yaml")
    plan = repo.plans[rid][1]
    plan.update(patch)
    _save_plan(repo, rid, plan)
    fields = ", ".join(sorted(patch))
    append_event(
        repo,
        entity=rid,
        event_type="plan_updated",
        actor=actor_from_text(args.actor),
        note=args.note or f"更新字段: {fields}",
    )
    print(f"{rid}: 更新 {fields}")
    return 0


def command_uat_update(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.uats:
        raise DevopsError(f"UAT 不存在: {rid}")
    patch = _load_patch_object(args)
    _validate_patch_keys(patch, UAT_PATCH_KEYS, "uat.yaml")
    uat = repo.uats[rid][1]
    uat.update(patch)
    _save_uat(repo, rid, uat)
    append_event(
        repo,
        entity=rid,
        event_type="uat_updated",
        actor=actor_from_text(args.actor),
        note=args.note or "更新字段: cases",
    )
    print(f"{rid}: 更新 cases")
    return 0


def command_index_rebuild(args: argparse.Namespace | None = None) -> int:
    root = data_root()
    path = index_path()
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            Path(str(path) + suffix).unlink()
    scanned = _scan_source_files(root)
    con = _connect_index(path)
    try:
        _ensure_index_schema(con)
        repo = _rebuild_index(con, root, scanned)
        print(
            f"索引已重建: {display_path(path)}"
            f"（需求 {len(repo.requirements)}，缺陷 {len(repo.defects)}，事件 {len(repo.events)}）"
        )
    finally:
        con.close()
    return 0


def command_req_new(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = next_id(all_known_requirement_ids(repo), "REQ", 4)
    slug = args.slug.strip()
    if not SLUG_RE.match(slug):
        raise DevopsError(f"slug 非法: {slug!r}")
    title = args.title.strip()
    if not title:
        raise DevopsError("title 不能为空")
    goal = args.goal.strip()
    if not goal:
        raise DevopsError("goal 不能为空")
    criteria = list(args.ac or [])
    if not criteria:
        raise DevopsError("至少提供一个 --ac 验收标准")

    now = now_iso()
    req = {
        "schema_version": SCHEMA_VERSION,
        "id": rid,
        "title": title,
        "slug": slug,
        "type": args.type,
        "status": "draft",
        "priority": args.priority,
        "epic": args.epic or None,
        "owner": args.owner,
        "created_at": now,
        "updated_at": now,
        "revision": 1,
        "depends_on": list(args.depends_on or []),
        "goal": goal,
        "non_goals": [],
        "acceptance_criteria": [
            {
                "id": f"AC-{index + 1}",
                "given": "待补充",
                "when": "待补充",
                "then": text.strip(),
            }
            for index, text in enumerate(criteria)
        ],
        "scope": {"modules": []},
        "risks": [],
        "open_questions": [],
        "documents": {"legacy": False},
        "approval": None,
        "landed": None,
    }
    plan = {
        "schema_version": SCHEMA_VERSION,
        "requirement_id": rid,
        "status": "draft",
        "source_plan": {"origin": "claude-plan", "captured_at": now, "ref": None},
        "document": None,
        "review": None,
        "approach": "",
        "decisions": [],
        "tasks": [],
        "updated_at": now,
        "revision": 1,
    }
    uat = {
        "schema_version": SCHEMA_VERSION,
        "requirement_id": rid,
        "status": "not_started",
        "cases": [],
        "signoff": {
            "required": True,
            "by": None,
            "at": None,
            "decision": None,
            "comment": None,
        },
        "updated_at": now,
        "revision": 1,
    }

    req_dir = requirements_dir() / f"{rid}-{slug}"
    if req_dir.exists():
        raise DevopsError(f"需求目录已存在: {req_dir}")
    req_dir.mkdir(parents=True)
    (req_dir / "events").mkdir()
    write_yaml(req_dir / "requirement.yaml", req)
    write_yaml(req_dir / "plan.yaml", plan)
    write_yaml(req_dir / "uat.yaml", uat)

    ac_lines = "\n".join(
        f"- `AC-{index + 1}`：{text.strip()}"
        for index, text in enumerate(criteria)
    )
    requirement_md = f"""# {rid} {title}

## 1. 背景与问题

待补充。

## 2. 目标与非目标

- 目标：{goal}
- 非目标：待补充。

## 3. 用户场景与业务流程

待补充。

## 4. 范围与边界

待补充。

## 5. 验收标准说明

{ac_lines}

## 6. 约束、假设与依赖

待补充。

## 7. 风险与开放问题

待补充。
"""
    plan_md = f"""# {rid} 实施计划

## 1. 背景与目标

{goal}

## 2. 现状与约束

待补充。

## 3. 方案总览与边界

待补充。

## 4. 数据模型与迁移

待补充。

## 5. API / 契约变更

待补充。

## 6. 前端 / 交互

待补充。

## 7. 任务拆解与依赖

待补充。

## 8. 测试与验收策略

待补充。

## 9. 风险、回滚与未决问题

待补充。

## 10. Plan 来源与版本

- Claude Plan 来源：待补充。
"""
    (req_dir / "requirement.md").write_text(requirement_md, encoding="utf-8")
    (req_dir / "plan.md").write_text(plan_md, encoding="utf-8")

    repo.requirements[rid] = (req_dir / "requirement.yaml", req)
    repo.plans[rid] = (req_dir / "plan.yaml", plan)
    repo.uats[rid] = (req_dir / "uat.yaml", uat)
    append_event(
        repo,
        entity=rid,
        event_type="created",
        actor=actor_from_text(args.actor),
        note=f"创建需求：{title}",
        to_status="draft",
    )
    print(f"已创建 {rid}: {req_dir}")
    args.entity_summary = rid
    return 0


def _acceptance_errors(repo: Repo, rid: str) -> list[str]:
    errors: list[str] = []
    plan = repo.plans.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    unfinished = [str(t.get("id")) for t in tasks if t.get("status") != "done"]
    if unfinished:
        errors.append(f"未完成任务: {', '.join(unfinished)}")
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    must = [c for c in cases if c.get("priority") == "must"]
    if not must:
        errors.append("没有 must UAT 用例")
    failed = [str(c.get("id")) for c in must if c.get("status") != "passed"]
    if failed:
        errors.append(f"must UAT 未通过: {', '.join(failed)}")
    signoff = uat.get("signoff") or {}
    if signoff.get("decision") != "accepted":
        errors.append("缺少 human 验收签收")
    signer = str(signoff.get("by") or "")
    if signer and not signer.startswith("human:"):
        errors.append(f"签收人必须是 human:<name>，得到 {signer!r}")
    blocking = [
        str(d.get("id"))
        for _, (_, d) in repo.defects.items()
        if d.get("requirement_id") == rid
        and d.get("severity") in {"S1", "S2"}
        and d.get("status") in OPEN_DEFECT_STATUSES
        and not d.get("deleted_at")
    ]
    if blocking:
        errors.append(f"未关闭 S1/S2 缺陷: {', '.join(blocking)}")
    return errors


def _execute_errors(repo: Repo, rid: str) -> list[str]:
    """Gate for entering execution: plan approved by a human and complete."""
    errors: list[str] = []
    req_path, req = repo.requirements[rid]
    plan = repo.plans.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    ac_ids = {
        str(item.get("id"))
        for item in (req.get("acceptance_criteria") or [])
        if isinstance(item, dict)
    }

    if not tasks:
        errors.append("计划没有任务")
    if plan.get("status") != "approved":
        errors.append(f"计划尚未评审通过（plan.status={plan.get('status')!r}）")

    doc_state = document_state(req_path.parent, req, uat)
    legacy = bool(doc_state.get("legacy"))
    checker = Validator(repo, strict=True)
    checker._check_documents(rid, req, plan, doc_state, legacy=legacy)
    errors.extend(checker.errors)

    covered_ac: set[str] = set()
    for task in tasks:
        task_ac = [str(item) for item in (task.get("ac_ids") or [])]
        covered_ac.update(task_ac)
        if legacy:
            continue
        if not task.get("files"):
            errors.append(f"任务 {task.get('id')} 缺少 files")
        if not task.get("acceptance"):
            errors.append(f"任务 {task.get('id')} 缺少 acceptance")
        if not task_ac:
            errors.append(f"任务 {task.get('id')} 缺少 ac_ids")
    missing_ac = sorted(ac_ids - covered_ac)
    if missing_ac and not legacy:
        errors.append(f"任务未覆盖 AC: {', '.join(missing_ac)}")

    if not cases:
        errors.append("进入执行前必须有 UAT 用例")
    must = [c for c in cases if c.get("priority") == "must"]
    if not must:
        errors.append("至少需要一个 must UAT 用例")
    covered_uat: set[str] = set()
    for case in cases:
        covered_uat.update(str(item) for item in (case.get("ac_ids") or []))
    missing_uat = sorted(ac_ids - covered_uat)
    if missing_uat and not legacy:
        errors.append(f"UAT 未覆盖 AC: {', '.join(missing_uat)}")

    return errors


def _document_errors(
    repo: Repo, rid: str, *, strict_legacy: bool = False
) -> list[str]:
    req_path, req = repo.requirements[rid]
    plan = repo.plans.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    doc_state = document_state(req_path.parent, req, uat)
    checker = Validator(repo, strict=True)
    legacy = bool(doc_state.get("legacy")) and not strict_legacy
    checker._check_documents(rid, req, plan, doc_state, legacy=legacy)
    return checker.errors


def _clear_signoff(repo: Repo, rid: str) -> None:
    entry = repo.uats.get(rid)
    if not entry:
        return
    uat = entry[1]
    uat["signoff"] = {
        "required": True,
        "by": None,
        "at": None,
        "decision": None,
        "comment": None,
    }
    uat["status"] = "in_progress"
    _save_uat(repo, rid, uat)


def _reset_plan(
    repo: Repo,
    rid: str,
    plan_entry: tuple[Path, dict[str, Any]] | None,
    plan: dict[str, Any],
    req: dict[str, Any],
) -> None:
    """打回需求池或评审中：计划回到草稿，清掉评审与批准记录。"""
    if plan_entry:
        plan["status"] = "draft"
        plan["review"] = None
        _save_plan(repo, rid, plan)
    req["approval"] = None


def command_transition(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.requirements:
        raise DevopsError(f"需求不存在: {rid}")
    req_path, req = repo.requirements[rid]
    current = str(req.get("status") or "")
    target = args.to
    if target not in REQ_TRANSITIONS.get(current, set()):
        raise DevopsError(f"非法状态转换: {current} -> {target}")

    actor = actor_from_text(args.actor)
    instructed_by = (args.instructed_by or "").strip()
    if instructed_by and actor_from_text(instructed_by)["type"] != "human":
        raise DevopsError("--instructed-by 必须是 human:<name>")
    if (
        (current, target) in INSTRUCTED_TRANSITIONS
        and actor["type"] != "human"
        and not instructed_by
    ):
        raise DevopsError(
            f"{current} -> {target} 需要人工指示：Agent 执行时带 "
            "--instructed-by human:<name>（在对话里给出指示的人）"
        )

    plan_entry = repo.plans.get(rid)
    plan = plan_entry[1] if plan_entry else {}
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]

    if target == "review":
        # 挑选需求进评审中没有门禁；从执行、废弃回来重做计划时清掉批准记录。
        if current != "draft":
            _reset_plan(repo, rid, plan_entry, plan, req)
    elif target == "in_progress":
        if current == "review":
            # 手动开始执行（评审通过时通常已自动进入）。
            errors = _execute_errors(repo, rid)
            if errors:
                raise DevopsError("EXECUTE 门禁未通过: " + "; ".join(errors))
        else:
            if plan.get("status") not in {"approved", "active"}:
                raise DevopsError("计划尚未批准，不能进入 in_progress")
            if not tasks:
                raise DevopsError("计划没有任务")
            errors = _document_errors(repo, rid)
            if errors:
                raise DevopsError("文档/计划门禁未通过: " + "; ".join(errors))
            if current in {"acceptance", "done", "abandoned"}:
                _clear_signoff(repo, rid)
        if plan_entry:
            plan["status"] = "active"
            _save_plan(repo, rid, plan)
    elif target == "acceptance":
        unfinished = [str(t.get("id")) for t in tasks if t.get("status") != "done"]
        if unfinished:
            raise DevopsError(f"仍有未完成任务: {', '.join(unfinished)}")
        if not (repo.uats.get(rid, (None, {}))[1].get("cases") or []):
            raise DevopsError("进入 acceptance 前必须写 UAT 用例")
        errors = _document_errors(repo, rid)
        if errors:
            raise DevopsError("文档/计划门禁未通过: " + "; ".join(errors))
        if plan_entry:
            plan["status"] = "completed"
            _save_plan(repo, rid, plan)
    elif target == "done":
        errors = _acceptance_errors(repo, rid) + _document_errors(
            repo, rid, strict_legacy=True
        )
        if errors:
            raise DevopsError("DONE 门禁未通过: " + "; ".join(errors))
        if plan_entry:
            plan["status"] = "completed"
            _save_plan(repo, rid, plan)
    elif target == "draft":
        _reset_plan(repo, rid, plan_entry, plan, req)
    elif target == "abandoned":
        if not args.reason:
            raise DevopsError("abandoned 需要 --reason")
        req["abandoned_reason"] = args.reason

    previous = current
    req["status"] = target
    _save_requirement(repo, rid, req)
    append_event(
        repo,
        entity=rid,
        event_type="status_changed",
        actor=actor,
        note=args.note or "",
        from_status=previous,
        to_status=target,
        refs={
            "commit": None,
            "task": None,
            "defect": None,
            "instructed_by": instructed_by or None,
        },
    )
    print(f"{rid}: {previous} -> {target}")
    return 0


def command_task_set(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.plans:
        raise DevopsError(f"计划不存在: {rid}")
    plan = repo.plans[rid][1]
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    task = next((t for t in tasks if t.get("id") == args.task), None)
    if task is None:
        raise DevopsError(f"任务不存在: {args.task}")
    current = str(task.get("status") or "todo")
    target = args.status
    if target not in TASK_TRANSITIONS.get(current, set()):
        raise DevopsError(f"非法任务状态转换: {current} -> {target}")
    if target == "done" and not args.commit and not (args.evidence or []):
        raise DevopsError("任务 done 需要 --commit 或至少一个 --evidence")
    task["status"] = target
    if target == "in_progress" and not task.get("started_at"):
        task["started_at"] = now_iso()
    if target == "done":
        task["done_at"] = now_iso()
        if args.commit:
            task["commit"] = args.commit
        if args.evidence:
            task["evidence"] = list(task.get("evidence") or []) + list(args.evidence)
    if target == "done" and args.note:
        task["notes"] = args.note
    _save_plan(repo, rid, plan)
    append_event(
        repo,
        entity=rid,
        event_type="task_status_changed",
        actor=actor_from_text(args.actor),
        note=args.note or f"{args.task}: {current} -> {target}",
        from_status=current,
        to_status=target,
        refs={"commit": args.commit, "task": args.task, "defect": None},
    )
    print(f"{rid}/{args.task}: {current} -> {target}")
    return 0


def _plan_submit_errors(
    req_dir: Path,
    req: dict[str, Any],
    plan: dict[str, Any],
    uat: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    doc_state = document_state(req_dir, req, uat)
    cfg = documents_config()

    requirement_text = str(doc_state.get("requirement_text") or "")
    plan_text = str(doc_state.get("plan_text") or "")
    if not requirement_text.strip():
        errors.append("缺少 requirement.md 或内容为空")
    else:
        missing = missing_sections(
            requirement_text,
            [str(item) for item in (cfg.get("requirement_sections") or [])],
        )
        if missing:
            errors.append(f"requirement.md 缺少章节: {', '.join(missing)}")
    if not plan_text.strip():
        errors.append("缺少 plan.md 或内容为空")
    else:
        missing = missing_sections(
            plan_text,
            [str(item) for item in (cfg.get("plan_sections") or [])],
        )
        if missing:
            errors.append(f"plan.md 缺少章节: {', '.join(missing)}")

    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    if not tasks:
        errors.append("计划没有任务")
    ac_ids = {
        str(item.get("id"))
        for item in (req.get("acceptance_criteria") or [])
        if isinstance(item, dict)
    }
    covered_ac: set[str] = set()
    for task in tasks:
        task_ac = [str(item) for item in (task.get("ac_ids") or [])]
        covered_ac.update(task_ac)
        if not task.get("files"):
            errors.append(f"任务 {task.get('id')} 缺少 files")
        if not task.get("acceptance"):
            errors.append(f"任务 {task.get('id')} 缺少 acceptance")
        if not task_ac:
            errors.append(f"任务 {task.get('id')} 缺少 ac_ids")
    missing_ac = sorted(ac_ids - covered_ac)
    if missing_ac:
        errors.append(f"任务未覆盖 AC: {', '.join(missing_ac)}")

    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    if not cases:
        errors.append("进入执行前必须有 UAT 用例")
    must = [c for c in cases if c.get("priority") == "must"]
    if not must:
        errors.append("至少需要一个 must UAT 用例")
    covered_uat: set[str] = set()
    for case in cases:
        covered_uat.update(str(item) for item in (case.get("ac_ids") or []))
    missing_uat = sorted(ac_ids - covered_uat)
    if missing_uat:
        errors.append(f"UAT 未覆盖 AC: {', '.join(missing_uat)}")

    return errors, doc_state


def command_plan_submit(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.requirements:
        raise DevopsError(f"需求不存在: {rid}")
    if rid not in repo.plans or rid not in repo.uats:
        raise DevopsError(f"{rid}: 缺少 plan.yaml 或 uat.yaml")
    req_path, req = repo.requirements[rid]
    plan = repo.plans[rid][1]
    uat = repo.uats[rid][1]
    status = str(req.get("status") or "")
    documents = req.get("documents") if isinstance(req.get("documents"), dict) else {}
    # 评审中提交评审；执行、验收期间可以提交计划修订。需求池里的需求要先被挑选。
    legacy_done = status == "done" and bool(documents.get("legacy"))
    if status not in {"review", "in_progress", "acceptance"} and not legacy_done:
        if status == "draft":
            raise DevopsError(f"{rid}: 先把需求移入评审中（transition --to review）再提交计划")
        raise DevopsError(f"{rid}: {status} 状态不能提交计划")

    errors, doc_state = _plan_submit_errors(req_path.parent, req, plan, uat)
    if errors:
        raise DevopsError("计划提交门禁未通过: " + "; ".join(errors))

    now = now_iso()
    plan["status"] = "review"
    plan["document"] = {
        "path": "plan.md",
        "sha256": doc_state["plan_sha256"],
        "updated_at": now,
    }
    plan["review"] = {
        "status": "pending",
        "by": None,
        "at": None,
        "plan_sha256": doc_state["plan_sha256"],
        "requirement_sha256": doc_state["requirement_sha256"],
        "uat_plan_sha256": doc_state["uat_plan_sha256"],
        "comment": None,
    }
    _save_plan(repo, rid, plan)

    req["approval"] = None
    _save_requirement(repo, rid, req)

    append_event(
        repo,
        entity=rid,
        event_type="plan_submitted",
        actor=actor_from_text(args.actor),
        note=args.note or "提交计划评审",
        to_status="review",
        refs={
            "commit": None,
            "task": None,
            "defect": None,
            "plan_sha256": doc_state["plan_sha256"],
            "requirement_sha256": doc_state["requirement_sha256"],
            "uat_plan_sha256": doc_state["uat_plan_sha256"],
        },
    )
    print(f"{rid}: plan submitted for review")
    return 0


def command_plan_review(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.requirements:
        raise DevopsError(f"需求不存在: {rid}")
    if rid not in repo.plans or rid not in repo.uats:
        raise DevopsError(f"{rid}: 缺少 plan.yaml 或 uat.yaml")
    actor = actor_from_text(args.actor)
    if actor["type"] != "human":
        raise DevopsError("计划评审只能由 human 执行")

    req_path, req = repo.requirements[rid]
    plan = repo.plans[rid][1]
    uat = repo.uats[rid][1]
    review = plan.get("review") if isinstance(plan.get("review"), dict) else {}
    if plan.get("status") != "review" or not review:
        raise DevopsError("计划不在 review 状态；请先运行 plan-submit")

    doc_state = document_state(req_path.parent, req, uat)
    submitted = plan.get("document") if isinstance(plan.get("document"), dict) else {}
    if submitted.get("sha256") != doc_state["plan_sha256"]:
        raise DevopsError("plan.md 已变化，请重新运行 plan-submit")
    for key in HASH_FIELDS:
        if review.get(key) != doc_state.get(key):
            raise DevopsError(f"{key} 已变化，请重新运行 plan-submit")

    now = now_iso()
    decision = args.decision
    entered_execution = False
    if decision == "approved":
        plan["status"] = "approved"
        plan["review"] = {
            "status": "approved",
            "by": actor_text(actor),
            "at": now,
            "plan_sha256": doc_state["plan_sha256"],
            "requirement_sha256": doc_state["requirement_sha256"],
            "uat_plan_sha256": doc_state["uat_plan_sha256"],
            "comment": args.comment,
        }
        req["approval"] = {
            "by": actor_text(actor),
            "at": now,
            "decision": "approved",
            "requirement_sha256": doc_state["requirement_sha256"],
            "plan_sha256": doc_state["plan_sha256"],
            "uat_plan_sha256": doc_state["uat_plan_sha256"],
            "comment": args.comment,
        }
        documents = req.get("documents")
        if isinstance(documents, dict):
            documents["legacy"] = False
        if str(req.get("status") or "") == "review":
            # 评审通过即进入执行。先按批准后的状态过一遍执行门禁；
            # 不通过就什么都不写，human 修正后重新提交评审。
            errors = _execute_errors(repo, rid)
            if errors:
                raise DevopsError("评审通过前门禁未通过: " + "; ".join(errors))
            entered_execution = True
            req["status"] = "in_progress"
            plan["status"] = "active"
        _save_requirement(repo, rid, req)
    else:
        plan["status"] = "draft"
        plan["review"] = {
            "status": "changes_requested",
            "by": actor_text(actor),
            "at": now,
            "plan_sha256": doc_state["plan_sha256"],
            "requirement_sha256": doc_state["requirement_sha256"],
            "uat_plan_sha256": doc_state["uat_plan_sha256"],
            "comment": args.comment,
        }
        req["approval"] = None
        _save_requirement(repo, rid, req)

    _save_plan(repo, rid, plan)
    append_event(
        repo,
        entity=rid,
        event_type="plan_reviewed",
        actor=actor,
        note=args.comment or f"计划评审: {decision}",
        to_status=decision,
        refs={
            "commit": None,
            "task": None,
            "defect": None,
            "plan_sha256": doc_state["plan_sha256"],
            "requirement_sha256": doc_state["requirement_sha256"],
            "uat_plan_sha256": doc_state["uat_plan_sha256"],
        },
    )
    if entered_execution:
        append_event(
            repo,
            entity=rid,
            event_type="status_changed",
            actor=actor,
            note="计划评审通过，进入执行",
            from_status="review",
            to_status="in_progress",
        )
    print(f"{rid}: plan review {decision}" + ("；review -> in_progress" if entered_execution else ""))
    return 0


def command_migrate_status(args: argparse.Namespace) -> int:
    repo = load_repo()
    cfg = documents_config()
    requirement_name = str(cfg.get("requirement_md") or "requirement.md")
    plan_name = str(cfg.get("plan_md") or "plan.md")
    changed: list[tuple[str, str, str]] = []
    cleaned: list[str] = []

    for rid, (path, req) in sorted(repo.requirements.items()):
        current = str(req.get("status") or "")
        target = STATUS_MIGRATION_MAP.get(current)
        # blocked / cancelled 合并为废弃后，只保留一个原因字段。
        old_reason = req.get("cancelled_reason") or req.get("blocked_reason")
        has_old_fields = "blocked_reason" in req or "cancelled_reason" in req
        if not target and not has_old_fields:
            continue

        if target:
            changed.append((rid, current, target))
            req_dir = path.parent
            documents = req.get("documents")
            if not isinstance(documents, dict):
                documents = {}
            has_docs = (req_dir / requirement_name).is_file() and (req_dir / plan_name).is_file()
            documents["legacy"] = bool(documents.get("legacy")) or not has_docs
            req["documents"] = documents
            req["approval"] = None
            req["status"] = target
            if target == "abandoned":
                req["abandoned_reason"] = old_reason
            marker = " (legacy)" if documents["legacy"] else ""
            print(f"{rid}: {current} -> {target}{marker}")
        if has_old_fields:
            req.pop("blocked_reason", None)
            req.pop("cancelled_reason", None)
            if not target:
                cleaned.append(rid)
                print(f"{rid}: 清理旧字段 blocked_reason / cancelled_reason")
        if not args.apply:
            continue
        _save_requirement(repo, rid, req)
        if target:
            append_event(
                repo,
                entity=rid,
                event_type="status_migrated",
                actor=actor_from_text(args.actor),
                note=f"状态迁移: {current} -> {target}",
                from_status=current,
                to_status=target,
            )

    if not changed and not cleaned:
        print("无需迁移。")
        return 0
    if not args.apply:
        print(f"dry-run: {len(changed)} 个需求待迁移，{len(cleaned)} 个待清理旧字段（加 --apply 写入）")
    else:
        print(f"已迁移 {len(changed)} 个需求，清理 {len(cleaned)} 个需求的旧字段")
    return 0


def report_path_exists(req_dir: Path, report: Any) -> bool:
    """auto 用例的报告路径相对需求目录，且必须落在目录内。"""
    if not isinstance(report, str) or not report.strip():
        return False
    relative = Path(report)
    if relative.is_absolute() or ".." in relative.parts:
        return False
    return (req_dir / relative).is_file()


def _refresh_uat_status(uat: dict[str, Any], cases: list[dict[str, Any]]) -> None:
    if any(c.get("status") == "failed" for c in cases):
        uat["status"] = "failed"
    elif any(c.get("status") == "blocked" for c in cases):
        uat["status"] = "blocked"
    elif cases and all(c.get("status") == "passed" for c in cases if c.get("priority") == "must"):
        uat["status"] = "passed"
    elif any(c.get("status") in {"executed", "passed", "failed", "blocked"} for c in cases):
        uat["status"] = "in_progress"
    else:
        uat["status"] = "not_started"


def _auto_uat_settings() -> tuple[int, int]:
    """(单条检查超时秒数, 报告内保留的输出行数)。"""
    section = load_config().get("uat")
    auto = section.get("auto") if isinstance(section, dict) else None
    auto = auto if isinstance(auto, dict) else {}
    timeout = auto.get("timeout_seconds", AUTO_UAT_DEFAULT_TIMEOUT)
    tail = auto.get("report_tail_lines", AUTO_UAT_DEFAULT_TAIL_LINES)
    return (
        timeout if isinstance(timeout, int) and timeout > 0 else AUTO_UAT_DEFAULT_TIMEOUT,
        tail if isinstance(tail, int) and tail > 0 else AUTO_UAT_DEFAULT_TAIL_LINES,
    )


def _check_env() -> dict[str, str]:
    """Environment for project commands: both roots are visible to them."""
    roots = resolve_roots()
    env = dict(os.environ)
    env["DEVOPS_DATA_ROOT"] = str(roots.data)
    env["DEVOPS_CODE_ROOT"] = str(roots.code)
    return env


def _execute_check(check: dict[str, Any], timeout: int) -> dict[str, Any]:
    """执行一条机械检查，返回退出码、耗时、输出与未满足的期望。"""
    run = str(check["run"])
    cwd = str(check.get("cwd") or ".")
    expected_exit = int(check.get("expect_exit", 0))
    started = time.monotonic()
    timed_out = False
    exit_code: int | None = None
    try:
        completed = subprocess.run(
            run,
            shell=True,
            cwd=str(code_root() / cwd),
            env=_check_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        exit_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode(
            "utf-8", "replace"
        )
        stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode(
            "utf-8", "replace"
        )
    duration = time.monotonic() - started

    problems: list[str] = []
    if timed_out:
        problems.append(f"超时（>{timeout}s）")
    elif exit_code != expected_exit:
        problems.append(f"退出码 {exit_code}，期望 {expected_exit}")
    for needle in check.get("expect_stdout_contains") or []:
        if needle not in stdout:
            problems.append(f"stdout 缺少 {needle!r}")
    for needle in check.get("expect_stdout_not_contains") or []:
        if needle in stdout:
            problems.append(f"stdout 不应出现 {needle!r}")
    return {
        "run": run,
        "cwd": cwd,
        "exit_code": exit_code,
        "expected_exit": expected_exit,
        "duration": duration,
        "stdout": stdout,
        "stderr": stderr,
        "problems": problems,
        "ok": not problems,
    }


def _one_line(text: str, limit: int = 160) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def _tail(text: str, lines: int) -> str:
    parts = text.splitlines()
    if len(parts) <= lines:
        return "\n".join(parts)
    return "\n".join([f"…（前 {len(parts) - lines} 行省略，见完整日志）", *parts[-lines:]])


def _render_check_log(result: dict[str, Any]) -> str:
    exit_text = "timeout" if result["exit_code"] is None else str(result["exit_code"])
    return (
        f"$ {result['run']}\n"
        f"[cwd={result['cwd']} exit={exit_text} duration={result['duration']:.2f}s]\n"
        "--- stdout ---\n"
        f"{result['stdout']}"
        "\n--- stderr ---\n"
        f"{result['stderr']}"
    )


def _render_case_report(
    rid: str,
    actor: dict[str, str],
    stamp: str,
    run_at: str,
    item: dict[str, Any],
    tail_lines: int,
) -> str:
    """单条 auto 用例的报告：预期、检查明细与输出末尾。"""
    total = len(item["checks"])
    ok = sum(1 for check in item["checks"] if check["ok"])
    verdict = "待确认" if item["status"] == "executed" else "失败"
    lines = [
        f"# {item['id']} {item['title']}",
        "",
        f"- 需求：{rid}",
        f"- 运行：`uat-reports/{stamp}/`（执行人 {actor_text(actor)}，{run_at}）",
        f"- 优先级：{item['priority']}；AC：{', '.join(item['ac_ids']) or '-'}",
        f"- 结果：{verdict}（检查 {ok}/{total} 通过）",
        f"- 实际：{item['actual']}",
        "- 说明：检查全部通过只进入 `executed`（待确认），`passed` 由 human 审查本报告后记录",
        "",
        "## 预期",
        "",
        item["expected"] or "（未填写）",
        "",
        "## 检查",
        "",
        "| # | 命令 | 退出码 | 耗时 | 结论 |",
        "|---|---|---|---|---|",
    ]
    for index, check in enumerate(item["checks"], start=1):
        exit_text = "timeout" if check["exit_code"] is None else str(check["exit_code"])
        check_verdict = "通过" if check["ok"] else "失败：" + "；".join(check["problems"])
        command = _one_line(check["run"]).replace("|", "\\|")
        lines.append(
            f"| {index} | `{command}` | {exit_text} | {check['duration']:.1f}s | {check_verdict} |"
        )
    lines.append("")
    for index, check in enumerate(item["checks"], start=1):
        lines.extend(
            [
                f"### 检查 {index} 输出（末尾 {tail_lines} 行，完整日志 `{check['log']}`）",
                "",
                "```text",
                _tail(check["stdout"], tail_lines) or "（无输出）",
                "```",
                "",
            ]
        )
        if check["stderr"].strip():
            lines.extend(
                [
                    "stderr：",
                    "",
                    "```text",
                    _tail(check["stderr"], tail_lines),
                    "```",
                    "",
                ]
            )
    return "\n".join(lines).rstrip() + "\n"


def _render_run_summary(
    rid: str,
    actor: dict[str, str],
    stamp: str,
    run_at: str,
    results: list[dict[str, Any]],
    skipped: list[tuple[str, str, str]],
) -> str:
    """一次运行的索引：每条用例一行，链接到各自的报告。"""
    executed = sum(1 for item in results if item["status"] == "executed")
    failed = len(results) - executed
    lines = [
        f"# UAT 自动执行报告 · {rid}",
        "",
        f"- 执行人：{actor_text(actor)}",
        f"- 执行时间：{run_at}",
        f"- 结果：{executed} 待确认 / {failed} 失败 / {len(skipped)} 未执行",
        "- 说明：检查全部通过只进入 `executed`（待确认），`passed` 由 human 审查后记录",
        f"- 报告目录：`uat-reports/{stamp}/`：本文件是索引，每条用例各有一份 `UAT-xxxx.md` 与完整日志",
        "",
        "| 用例 | 优先级 | AC | 结果 | 检查 | 耗时 | 报告 |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in results:
        total = len(item["checks"])
        ok = sum(1 for check in item["checks"] if check["ok"])
        duration = sum(check["duration"] for check in item["checks"])
        lines.append(
            f"| {item['id']} | {item['priority']} | {', '.join(item['ac_ids']) or '-'} "
            f"| {'待确认' if item['status'] == 'executed' else '失败'} | {ok}/{total} "
            f"| {duration:.1f}s | [{item['id']}.md]({item['id']}.md) |"
        )
    for case_id, _title, reason in skipped:
        lines.append(f"| {case_id} | - | - | 未执行 | {reason} | - | - |")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def command_uat_run(args: argparse.Namespace) -> int:
    """机械执行 auto UAT 用例，写出带证据的报告并记录结果。

    auto 用例的检查命令在计划评审时随 UAT 定义一起 hash 冻结；这里只执行，
    不解释、不改写。human 用例不会被触碰。
    """
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.uats:
        raise DevopsError(f"UAT 不存在: {rid}")
    req = repo.requirements.get(rid, (None, {}))[1]
    status = str(req.get("status") or "")
    if status != "acceptance":
        raise DevopsError(f"UAT 结果只在 acceptance 阶段记录，当前状态: {status or '未知'}")
    uat = repo.uats[rid][1]
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    known = {str(c.get("id")) for c in cases}
    unknown = sorted(set(args.case or []) - known)
    if unknown:
        raise DevopsError(f"UAT 用例不存在: {', '.join(unknown)}")
    selected = set(args.case or [])
    actor = actor_from_text(args.actor)
    default_timeout, tail_lines = _auto_uat_settings()
    timeout = args.timeout or default_timeout

    stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%z")
    report_root = repo.uats[rid][0].parent / "uat-reports"
    report_dir = report_root / stamp
    index = 2
    while report_dir.exists():  # 同一秒内重跑时换目录，不覆盖上一次报告
        report_dir = report_root / f"{stamp}-{index}"
        index += 1
    stamp = report_dir.name
    results: list[dict[str, Any]] = []
    skipped: list[tuple[str, str, str]] = []

    for case in cases:
        case_id = str(case.get("id"))
        title = str(case.get("title") or "")
        if selected and case_id not in selected:
            continue
        if case_mode(case) != "auto":
            skipped.append((case_id, title, "human 用例，需人工执行"))
            continue
        if case.get("status") == "passed" and str(case.get("tested_by") or "").startswith("human:"):
            # human 已确认的结果不被自动执行覆盖；要重跑先由 human 改回 not_run / failed。
            skipped.append((case_id, title, "已由 human 标记 passed，不重跑"))
            continue
        if case.get("status") == "executed" and not args.force:
            skipped.append((case_id, title, "已 executed（--force 可重跑）"))
            continue
        checks = [c for c in (case.get("checks") or []) if isinstance(c, dict)]
        report_dir.mkdir(parents=True, exist_ok=True)
        check_results: list[dict[str, Any]] = []
        for index, check in enumerate(checks, start=1):
            result = _execute_check(check, timeout)
            log_name = f"{case_id}-{index:02d}.log"
            (report_dir / log_name).write_text(_render_check_log(result), encoding="utf-8")
            result["log"] = log_name
            check_results.append(result)
        ok_count = sum(1 for result in check_results if result["ok"])
        # 全部检查通过只代表"已执行、待人工确认"；passed 只能由 human 记录。
        case_status = "executed" if ok_count == len(check_results) else "failed"
        failures = [
            f"检查 {index} {'；'.join(result['problems'])}"
            for index, result in enumerate(check_results, start=1)
            if not result["ok"]
        ]
        actual = f"自动执行：{ok_count}/{len(check_results)} 检查通过"
        if failures:
            actual += "；" + "，".join(failures)
        results.append(
            {
                "case": case,
                "id": case_id,
                "title": title,
                "priority": str(case.get("priority") or ""),
                "ac_ids": [str(item) for item in (case.get("ac_ids") or [])],
                "expected": str(case.get("expected") or ""),
                "checks": check_results,
                "status": case_status,
                "actual": actual,
            }
        )

    if not results:
        print(f"{rid}: 没有可执行的 auto 用例")
        for case_id, _title, reason in skipped:
            print(f"  {case_id}: {reason}")
        return 0

    run_at = now_iso()
    for item in results:
        case = item["case"]
        report_rel = f"uat-reports/{stamp}/{item['id']}.md"
        (report_dir / f"{item['id']}.md").write_text(
            _render_case_report(rid, actor, stamp, run_at, item, tail_lines), encoding="utf-8"
        )
        case["status"] = item["status"]
        case["actual"] = item["actual"]
        case["tested_by"] = actor_text(actor)
        case["tested_at"] = run_at
        case["report"] = report_rel
        evidence = list(case.get("evidence") or [])
        evidence.append(report_rel)
        for index, check in enumerate(item["checks"], start=1):
            evidence.append(f"check {index:02d} exit={check['exit_code']}: {_one_line(check['run'])}")
        case["evidence"] = evidence
        append_event(
            repo,
            entity=rid,
            event_type="uat_result",
            actor=actor,
            note=f"auto: {item['id']} {item['status']}（{item['actual']}） report={report_rel}",
            to_status=item["status"],
            refs={"commit": None, "task": None, "defect": None},
        )
    _refresh_uat_status(uat, cases)
    _save_uat(repo, rid, uat)

    (report_dir / "report.md").write_text(
        _render_run_summary(rid, actor, stamp, run_at, results, skipped), encoding="utf-8"
    )
    for item in results:
        print(f"{rid}/{item['id']}: {item['status']}（{item['actual']}）")
    for case_id, _title, reason in skipped:
        print(f"{rid}/{case_id}: 未执行（{reason}）")
    try:
        report_path = report_dir.relative_to(data_root()) / "report.md"
    except ValueError:
        report_path = report_dir / "report.md"
    print(f"报告: {report_path}")
    return 0 if all(item["status"] != "failed" for item in results) else 1


def command_uat_result(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.uats:
        raise DevopsError(f"UAT 不存在: {rid}")
    uat = repo.uats[rid][1]
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    case = next((c for c in cases if c.get("id") == args.case), None)
    if case is None:
        raise DevopsError(f"UAT 用例不存在: {args.case}")
    actor = actor_from_text(args.actor)
    if args.status == "passed" and actor["type"] != "human":
        raise DevopsError("UAT passed 只能由 human 记录；Agent 只能记录 failed/blocked 或提供证据")
    case["status"] = args.status
    if args.actual is not None:
        case["actual"] = args.actual
    if args.evidence:
        case["evidence"] = list(case.get("evidence") or []) + list(args.evidence)
    if args.defect:
        case["defect_ids"] = sorted(set(list(case.get("defect_ids") or []) + list(args.defect)))
    if args.status in {"passed", "failed", "blocked"}:
        case["tested_by"] = actor_text(actor)
        case["tested_at"] = now_iso()

    _refresh_uat_status(uat, cases)
    _save_uat(repo, rid, uat)
    append_event(
        repo,
        entity=rid,
        event_type="uat_result",
        actor=actor,
        note=args.note or f"{args.case}: {args.status}",
        to_status=args.status,
        refs={"commit": None, "task": None, "defect": (args.defect or [None])[0]},
    )
    print(f"{rid}/{args.case}: {args.status}")
    return 0


def command_signoff(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.uats:
        raise DevopsError(f"UAT 不存在: {rid}")
    actor = actor_from_text(args.actor)
    if actor["type"] != "human":
        raise DevopsError("验收签收只能由 human 执行")
    uat = repo.uats[rid][1]
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    if args.decision == "accepted":
        must = [c for c in cases if c.get("priority") == "must"]
        failed = [str(c.get("id")) for c in must if c.get("status") != "passed"]
        if failed:
            raise DevopsError(f"must UAT 未通过: {', '.join(failed)}")
        blocking = [
            str(d.get("id"))
            for _, (_, d) in repo.defects.items()
            if d.get("requirement_id") == rid
            and d.get("severity") in {"S1", "S2"}
            and d.get("status") in OPEN_DEFECT_STATUSES
            and not d.get("deleted_at")
        ]
        if blocking:
            raise DevopsError(f"存在未关闭 S1/S2 缺陷: {', '.join(blocking)}")
    uat["signoff"] = {
        "required": True,
        "by": actor_text(actor),
        "at": now_iso(),
        "decision": args.decision,
        "comment": args.comment,
    }
    _save_uat(repo, rid, uat)
    append_event(
        repo,
        entity=rid,
        event_type="signoff",
        actor=actor,
        note=args.comment or "",
        to_status=args.decision,
    )
    print(f"{rid}: signoff {args.decision}")
    if args.decision == "accepted":
        awaiting = [c for c in cases if c.get("status") == "executed"]
        if awaiting:
            print("以下 auto 用例已自动执行、尚未人工确认，请审查报告后逐条标记通过或失败：")
            for case in awaiting:
                print(f"  {case.get('id')}: {case.get('report') or '（缺少报告）'}")
    return 0


def command_defect_new(args: argparse.Namespace) -> int:
    repo = load_repo()
    did = next_id(set(repo.defects), "BUG", 4)
    now = now_iso()
    defect = {
        "schema_version": SCHEMA_VERSION,
        "id": did,
        "title": args.title,
        "status": "open",
        "severity": args.severity,
        "priority": args.priority,
        "requirement_id": args.requirement,
        "uat_case_id": args.uat_case or None,
        "environment": args.environment,
        "steps": list(args.step or []),
        "expected": args.expected,
        "actual": args.actual,
        "root_cause": None,
        "fix_commit": None,
        "retest": {"status": None, "by": None, "at": None, "comment": None},
        "deleted_at": None,
        "deleted_by": None,
        "delete_reason": None,
        "created_at": now,
        "updated_at": now,
        "revision": 1,
    }
    path = defects_dir() / f"{did}.yaml"
    write_yaml(path, defect)
    repo.defects[did] = (path, defect)
    append_event(
        repo,
        entity=did,
        event_type="created",
        actor=actor_from_text(args.actor),
        note=args.title,
        to_status="open",
    )
    print(f"已创建 {did}: {path}")
    args.entity_summary = did
    return 0


def command_defect_set(args: argparse.Namespace) -> int:
    repo = load_repo()
    did = args.id
    if did not in repo.defects:
        raise DevopsError(f"缺陷不存在: {did}")
    defect = repo.defects[did][1]
    if defect.get("deleted_at"):
        raise DevopsError(f"缺陷已删除，不能更新状态: {did}")
    current = str(defect.get("status") or "open")
    target = args.status

    if current in DEPRECATED_DEFECT_STATUSES:
        raise DevopsError(
            f"{did} 处于已废弃状态 {current}: 先运行 `devopsctl defect-migrate --apply` 迁移"
        )
    action = DEFECT_ACTIONS.get((current, target))
    if action is None:
        allowed = "、".join(_defect_label(item["to"]) for item in defect_actions(current))
        hint = f"（{_defect_label(current)} 只能到 {allowed}）" if allowed else ""
        raise DevopsError(f"非法缺陷状态转换: {current} -> {target}{hint}")

    actor = actor_from_text(args.actor)
    if action["role"] == "human" and actor["type"] != "human":
        raise DevopsError(
            f"「{action['label']}」只能由 human 执行（当前 actor: {actor_text(actor)}）"
        )

    note = str(args.note or "").strip()
    retest_comment = str(args.retest_comment or "").strip()

    if args.fix_commit:
        defect["fix_commit"] = str(args.fix_commit).strip()
    if args.root_cause:
        defect["root_cause"] = str(args.root_cause).strip()
    if "fix_commit" in action["requires"] and not defect.get("fix_commit"):
        raise DevopsError("标记「已修复」需要修复 commit（--fix-commit）")

    # 收紧方向要留下依据：关闭要有验证结论，不修复与重开要说明原因。
    if target == "closed":
        if args.retest_status != "passed":
            raise DevopsError("关闭缺陷前必须记录 retest.status=passed（--retest-status passed）")
        if not retest_comment:
            raise DevopsError("关闭缺陷需要填写验证结论（--retest-comment）")
    elif target == "wontfix":
        if not note:
            raise DevopsError("标记「不修复」需要说明原因（--note）")
    elif target == "reopened":
        if not (note or retest_comment):
            raise DevopsError(
                "重新打开需要说明原因（--note，或 --retest-status failed --retest-comment）"
            )

    if args.retest_status:
        defect["retest"] = {
            "status": args.retest_status,
            "by": args.retest_by or actor_text(actor),
            "at": now_iso(),
            "comment": retest_comment or None,
        }
    if target == "closed":
        retest = defect.get("retest") or {}
        if retest.get("status") != "passed":
            raise DevopsError("关闭缺陷前必须记录 retest.status=passed")
        if not str(retest.get("by") or "").startswith("human:"):
            raise DevopsError("关闭缺陷的 retest.by 必须是 human:<name>")
    defect["status"] = target
    _save_defect(repo, did, defect)
    append_event(
        repo,
        entity=did,
        event_type="status_changed",
        actor=actor,
        note=note or retest_comment,
        from_status=current,
        to_status=target,
        refs={"commit": args.fix_commit, "task": None, "defect": did},
    )
    print(f"{did}: {current} -> {target}（{action['label']}）")
    return 0


def _defect_label(status: str) -> str:
    meta = DEFECT_STATES.get(status)
    return f"{status}（{meta['label']}）" if meta else status


def command_defect_migrate(args: argparse.Namespace) -> int:
    """One-time migration of deprecated defect statuses (default: dry-run)."""
    repo = load_repo()
    actor = actor_from_text(args.actor)
    changed: list[tuple[str, str, str]] = []

    for did, (_path, defect) in sorted(repo.defects.items()):
        current = str(defect.get("status") or "")
        target = DEPRECATED_DEFECT_STATUSES.get(current)
        if not target:
            continue
        changed.append((did, current, target))
        print(f"{did}: {current} -> {target}")
        if not args.apply:
            continue
        defect["status"] = target
        _save_defect(repo, did, defect)
        append_event(
            repo,
            entity=did,
            event_type="status_migrated",
            actor=actor,
            note=f"废弃状态迁移: {current} -> {target}（待验证）",
            from_status=current,
            to_status=target,
            refs={"commit": None, "task": None, "defect": did},
        )

    if not changed:
        print("无需迁移。")
        return 0
    if not args.apply:
        print(f"dry-run: {len(changed)} 个缺陷待迁移（加 --apply 写入）")
    else:
        print(f"已迁移 {len(changed)} 个缺陷")
    return 0


def command_defect_delete(args: argparse.Namespace) -> int:
    repo = load_repo()
    did = args.id
    if did not in repo.defects:
        raise DevopsError(f"缺陷不存在: {did}")
    defect = repo.defects[did][1]
    if defect.get("deleted_at"):
        raise DevopsError(f"缺陷已删除: {did}")
    actor = actor_from_text(args.actor)
    if actor["type"] != "human":
        raise DevopsError("删除缺陷只能由 human 执行")

    now = now_iso()
    defect["deleted_at"] = now
    defect["deleted_by"] = actor_text(actor)
    defect["delete_reason"] = args.reason or None
    _save_defect(repo, did, defect)
    append_event(
        repo,
        entity=did,
        event_type="deleted",
        actor=actor,
        note=args.reason or "软删除缺陷",
        to_status="deleted",
        refs={"commit": None, "task": None, "defect": did},
    )
    print(f"{did}: deleted（软删除，保留审计）")
    return 0


def command_land(args: argparse.Namespace) -> int:
    repo = load_repo()
    rid = args.requirement
    if rid not in repo.requirements:
        raise DevopsError(f"需求不存在: {rid}")
    req = repo.requirements[rid][1]
    if req.get("status") != "done":
        raise DevopsError("只有 done 的需求可以记录落地信息（可选元数据）")
    req["landed"] = {
        "commit": args.commit,
        "tag": args.tag,
        "released_at": args.released_at or now_iso(),
    }
    _save_requirement(repo, rid, req)
    append_event(
        repo,
        entity=rid,
        event_type="landed",
        actor=actor_from_text(args.actor),
        note=args.note or "",
        refs={"commit": args.commit, "task": None, "defect": None},
    )
    print(f"{rid}: landed {args.tag} @ {args.commit}")
    return 0


# ------------------------------------------------------------- data repository
def data_lock_path(root: Path) -> Path:
    """Lock file shared by every writer of one data root (CLI and console)."""
    git_dir = root / ".git"
    return git_dir / "devops-flow.lock" if git_dir.is_dir() else root / ".lock"


@contextlib.contextmanager
def data_lock():
    """Serialise writers across processes for the duration of one command."""
    root = data_root()
    if not root.is_dir():
        raise DevopsError(f"数据根不存在: {root}")
    if fcntl is None:  # pragma: no cover - non-POSIX fallback
        yield
        return
    fd = os.open(data_lock_path(root), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _entity_summary(args: argparse.Namespace) -> str:
    explicit = getattr(args, "entity_summary", None)
    if explicit:
        return str(explicit)
    parts = [
        str(getattr(args, key, None))
        for key in ("requirement", "id", "task", "case")
        if getattr(args, key, None)
    ]
    return " ".join(parts)


def _git_identity_env(actor: str) -> dict[str, str]:
    email = f"{re.sub(r'[^A-Za-z0-9_.-]', '-', actor)}@devops-flow.local"
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME=actor,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=actor,
        GIT_COMMITTER_EMAIL=email,
    )
    return env


def _commit_data(args: argparse.Namespace) -> None:
    """Commit what the command changed in the data root's own Git repository.

    Data is already on disk when this runs; a failing commit only loses the
    history entry, never the change, so it warns instead of raising.
    """
    root = data_root()
    if not (root / ".git").exists():
        return
    data_repo = load_config().get("data_repo")
    auto = data_repo.get("auto_commit", True) if isinstance(data_repo, dict) else True
    if not auto or not _git_output(["status", "--porcelain"], root):
        return
    actor = str(getattr(args, "actor", "") or "agent:claude")
    summary = _entity_summary(args)
    message = f"devopsctl {args.command}" + (f" {summary}" if summary else "")
    env = _git_identity_env(actor)
    try:
        subprocess.run(
            ["git", "add", "-A"], cwd=str(root), env=env, check=True, capture_output=True
        )
        done = subprocess.run(
            ["git", "commit", "--no-verify", "-q", "-m", message],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"警告: 数据仓库提交失败（数据已写入）: {exc}", file=sys.stderr)
        return
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        print(f"警告: 数据仓库提交失败（数据已写入）: {detail}", file=sys.stderr)


# ------------------------------------------------------------------- git hooks
HOOK_BODIES = {
    "commit-msg": 'exec python3 "$CLI" commit-msg "$1"',
    "pre-push": 'exec python3 "$CLI" verify',
}


def hooks_dir(code: Path) -> Path:
    """The hooks directory git actually uses (honours core.hooksPath)."""
    out = _git_output(["rev-parse", "--git-path", "hooks"], code)
    if not out:
        raise DevopsError("无法定位 Git hooks 目录；请确认代码根是 Git 仓库。")
    path = Path(out)
    return path if path.is_absolute() else (code / path).resolve()


def _cli_reference(code: Path) -> str:
    """How a hook finds devopsctl: relative to the repo when the skill is in it."""
    try:
        return "$ROOT/" + str(SCRIPT.relative_to(code))
    except ValueError:
        return str(SCRIPT)


def _hook_script(name: str, cli_ref: str) -> str:
    return (
        "#!/usr/bin/env sh\n"
        f"# {HOOK_MARKER}\n"
        "set -eu\n"
        'ROOT="$(git rev-parse --show-toplevel)"\n'
        f'CLI="${{DEVOPSCTL:-{cli_ref}}}"\n'
        'if [ ! -f "$CLI" ]; then\n'
        f'  echo "{HOOK_MARKER}: 找不到 devopsctl: $CLI（重新安装 skill，或设置 DEVOPSCTL）" >&2\n'
        "  exit 1\n"
        "fi\n"
        f"{HOOK_BODIES[name]}\n"
    )


def _hook_state(path: Path) -> str:
    if not path.exists():
        return "missing"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "foreign"
    return "managed" if HOOK_MARKER in text else "foreign"


def command_install_hooks(args: argparse.Namespace) -> int:
    code = code_root()
    directory = hooks_dir(code)
    if args.uninstall:
        removed: list[str] = []
        for name in HOOK_BODIES:
            target = directory / name
            if _hook_state(target) == "managed":
                target.unlink()
                removed.append(name)
        print(f"已移除 devops-flow 钩子: {', '.join(removed) or '无'}")
        return 0

    names = ["commit-msg"] + (["pre-push"] if args.with_pre_push else [])
    foreign = [name for name in names if _hook_state(directory / name) == "foreign"]
    if foreign and not args.force:
        raise DevopsError(
            f"以下 hook 已存在且不是 devops-flow 生成的: {', '.join(foreign)}"
            "（加 --force 覆盖）"
        )
    directory.mkdir(parents=True, exist_ok=True)
    cli_ref = _cli_reference(code)
    for name in names:
        target = directory / name
        target.write_text(_hook_script(name, cli_ref), encoding="utf-8")
        target.chmod(0o755)
        print(f"已安装 {name}: {target}")
    return 0


# ------------------------------------------------------------------- bootstrap
PROJECT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
DATA_DIRS = (
    "requirements",
    "defects",
    "adr",
    "releases",
    "risks",
    "meta/archive",
    "generated",
)
DATA_GITIGNORE = "generated/\n__pycache__/\n.lock\n"


def _render_template(name: str, **values: str) -> str:
    path = TEMPLATES_DIR / name
    if not path.is_file():
        raise DevopsError(f"skill 缺少模板: {path}")
    text = path.read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def command_init(args: argparse.Namespace) -> int:
    """Create the data root, point this repository at it, install the hook."""
    code = code_root()
    project = args.project.strip()
    if not PROJECT_KEY_RE.match(project):
        raise DevopsError(f"project 非法: {project!r}（只用小写字母、数字、-、_）")
    data = Path(args.data_root).expanduser()
    data = (data if data.is_absolute() else Path.cwd() / data).resolve()
    if data == code or code in data.parents:
        raise DevopsError("数据根不能放在代码仓库内；数据要脱离代码仓库管理。")
    if data.exists() and any(data.iterdir()) and not args.force:
        raise DevopsError(f"数据根已存在且非空: {data}（确认要接着用就加 --force）")

    for name in DATA_DIRS:
        (data / name).mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    if not (data / ".gitignore").exists():
        (data / ".gitignore").write_text(DATA_GITIGNORE, encoding="utf-8")
        created.append(".gitignore")
    if not (data / "config.yaml").exists():
        (data / "config.yaml").write_text(
            _render_template("project-config.yaml", PROJECT=project), encoding="utf-8"
        )
        created.append("config.yaml")
    if not (data / "README.md").exists():
        (data / "README.md").write_text(
            _render_template(
                "data-readme.md", PROJECT=project, DATA_ROOT=str(data), CODE_ROOT=str(code)
            ),
            encoding="utf-8",
        )
        created.append("README.md")

    subprocess.check_call(
        ["git", "config", DATA_ROOT_CONFIG_KEY, str(data)], cwd=str(code)
    )
    if not args.no_git:
        if not (data / ".git").exists():
            try:
                subprocess.check_call(["git", "init", "-q", "-b", "main"], cwd=str(data))
            except subprocess.CalledProcessError:
                subprocess.check_call(["git", "init", "-q"], cwd=str(data))
        env = _git_identity_env("devopsctl")
        subprocess.run(
            ["git", "add", "-A"], cwd=str(data), env=env, check=True, capture_output=True
        )
        done = subprocess.run(
            ["git", "commit", "--no-verify", "-q", "-m", f"devopsctl init {project}"],
            cwd=str(data),
            env=env,
            capture_output=True,
            text=True,
        )
        if done.returncode != 0 and "nothing to commit" not in (done.stderr or ""):
            detail = (done.stderr or done.stdout).strip()
            print(f"警告: 数据仓库初始提交失败: {detail}", file=sys.stderr)

    reset_roots()
    print(f"数据根: {data}" + (f"（新建 {', '.join(created)}）" if created else "（沿用现有内容）"))
    print(f"已写入 git config {DATA_ROOT_CONFIG_KEY} = {data}")
    if not args.no_hooks:
        command_install_hooks(
            argparse.Namespace(
                with_pre_push=args.with_pre_push, force=args.force, uninstall=False
            )
        )
    print("下一步: 填写数据根 config.yaml 的 paths / commit.scopes / verification.commands。")
    return 0


def command_where(args: argparse.Namespace) -> int:
    code, code_source = _resolve_code_root()
    info: dict[str, Any] = {
        "skill_dir": str(SKILL_DIR),
        "code_root": str(code),
        "code_source": code_source,
        "data_root": None,
        "data_source": None,
        "project": None,
        "data_repo": False,
        "data_repo_dirty": None,
        "hooks": {},
        "hint": None,
    }
    try:
        data, data_source = _resolve_data_root(code)
    except DevopsError as exc:
        info["hint"] = str(exc)
    else:
        info["data_root"] = str(data)
        info["data_source"] = data_source
        if (data / ".git").exists():
            info["data_repo"] = True
            info["data_repo_dirty"] = bool(_git_output(["status", "--porcelain"], data))
        if (data / "config.yaml").is_file():
            info["project"] = load_config().get("project")
    try:
        directory = hooks_dir(code)
    except DevopsError:
        directory = None
    if directory is not None:
        info["hooks"] = {name: _hook_state(directory / name) for name in HOOK_BODIES}

    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"skill:     {info['skill_dir']}")
    print(f"code_root: {info['code_root']}（{code_source}）")
    if info["data_root"]:
        repo = "有 Git 仓库" if info["data_repo"] else "无 Git 仓库"
        dirty = "，有未提交变更" if info["data_repo_dirty"] else ""
        print(f"data_root: {info['data_root']}（{info['data_source']}；{repo}{dirty}）")
        print(f"project:   {info['project'] or '未设置'}")
    else:
        print(f"data_root: 未配置——{info['hint']}")
    for name, state in info["hooks"].items():
        print(f"hook:      {name} = {state}")
    return 0


def command_verify(args: argparse.Namespace) -> int:
    """Data validation, then the project's own verification commands."""
    print("==> devops validate")
    code = run_validation(strict=True)
    if code != 0:
        return code
    if args.data_only:
        return 0
    commands = (load_config().get("verification") or {}).get("commands") or []
    root = code_root()
    env = _check_env()
    for item in commands:
        if not isinstance(item, dict) or not str(item.get("run") or "").strip():
            continue
        run = str(item["run"])
        when = item.get("when_exists")
        if when and not (root / str(when)).exists():
            print(f"==> 跳过（缺少 {when}）: {run}")
            continue
        cwd = str(item.get("cwd") or ".")
        print(f"==> [{cwd}] {run}")
        done = subprocess.run(run, shell=True, cwd=str(root / cwd), env=env, check=False)
        if done.returncode != 0:
            print(f"验证失败（退出码 {done.returncode}）: {run}")
            return 1
    print("验证通过。")
    return 0


def service_stamp() -> str:
    """Content hash of the console assets plus the CLI, for staleness checks."""
    digest = hashlib.sha256()
    for path in sorted(p for p in SERVICE_DIR.rglob("*") if p.is_file()):
        if "__pycache__" in path.parts:
            continue
        digest.update(str(path.relative_to(SERVICE_DIR)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    digest.update(b"devopsctl\0")
    digest.update(SCRIPT.read_bytes())
    return digest.hexdigest()


def command_stamp(_args: argparse.Namespace) -> int:
    print(service_stamp())
    return 0


def command_lock_run(args: argparse.Namespace) -> int:
    """Run a command under the data lock (used by the console's archive hook)."""
    command = list(args.cmd)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise DevopsError("lock-run 需要一条命令，例如: lock-run -- tar -cf - .")
    with data_lock():
        return subprocess.call(command, cwd=str(data_root()))


# ------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="devops-flow CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="初始化数据根并接入当前代码仓库")
    p_init.add_argument("--project", required=True, help="项目标识（小写字母、数字、-、_）")
    p_init.add_argument("--data-root", required=True, help="数据根目录（必须在代码仓库之外）")
    p_init.add_argument("--no-git", action="store_true", help="数据根不建 Git 仓库")
    p_init.add_argument("--no-hooks", action="store_true", help="不安装 Git hooks")
    p_init.add_argument("--with-pre-push", action="store_true", help="同时安装 pre-push 验证钩子")
    p_init.add_argument("--force", action="store_true", help="数据根非空时继续（不覆盖已有配置）")

    p_where = sub.add_parser("where", help="显示解析到的代码根、数据根与钩子状态")
    p_where.add_argument("--json", action="store_true")

    p_validate = sub.add_parser("validate", help="校验数据根下的全部数据")
    p_validate.add_argument("--all", action="store_true", help="校验全部（兼容旧调用，默认即全量）")
    p_validate.add_argument("--strict", action="store_true", help="警告也视为失败")
    p_validate.add_argument("--quiet", action="store_true", help="只输出错误/汇总，适合 Agent 调用")

    p_check = sub.add_parser("check", help="全量校验 + 门禁检查")
    p_check.add_argument("--strict", action="store_true")
    p_check.add_argument("--quiet", action="store_true", help="只输出错误/汇总，适合 Agent 调用")

    p_verify = sub.add_parser("verify", help="数据校验 + 项目验证命令（verification.commands）")
    p_verify.add_argument("--data-only", action="store_true", help="只跑数据校验")

    p_board = sub.add_parser("board", help="打印文本看板")
    p_board.add_argument("--json", action="store_true", help="输出精简 JSON")
    p_trace = sub.add_parser("trace", help="打印追溯链")
    p_trace.add_argument("entity")
    p_trace.add_argument("--json", action="store_true")
    p_trace.add_argument(
        "--events", type=int, default=None, help="只显示最近 N 条事件（0 表示不显示）"
    )
    p_brief = sub.add_parser("brief", help="紧凑输出当前状态、门禁缺口与下一步命令")
    p_brief.add_argument("entity", help="REQ-xxxx 或 BUG-xxxx")
    p_brief.add_argument("--json", action="store_true")
    p_brief.add_argument("--events", type=int, default=5, help="显示最近 N 条事件，默认 5")

    p_commit = sub.add_parser("commit-msg", help="校验提交信息")
    p_commit.add_argument("path")

    for name, help_text in (
        ("req-update", "按 JSON patch 更新需求字段（只写变更字段）"),
        ("plan-update", "按 JSON patch 更新计划字段（tasks/approach/decisions）"),
        ("uat-update", "按 JSON patch 更新 UAT 用例定义（cases）"),
    ):
        p_patch = sub.add_parser(name, help=help_text)
        p_patch.add_argument("--requirement", required=True)
        group = p_patch.add_mutually_exclusive_group(required=True)
        group.add_argument("--patch", help="JSON 对象；@file 或 - 读取文件/标准输入")
        group.add_argument("--patch-file", help="JSON 文件路径；- 表示标准输入")
        p_patch.add_argument("--actor", default="agent:claude")
        p_patch.add_argument("--note", default="")

    sub.add_parser("index-rebuild", help="重建 generated/index.sqlite 派生读模型")

    p_new = sub.add_parser("req-new", help="新建需求")
    p_new.add_argument("--title", required=True)
    p_new.add_argument("--slug", required=True)
    p_new.add_argument("--goal", required=True)
    p_new.add_argument("--ac", action="append", default=[], help="验收标准，可重复")
    p_new.add_argument("--type", default="feature", choices=sorted(REQ_TYPES))
    p_new.add_argument("--priority", default="P1", choices=sorted(PRIORITIES))
    p_new.add_argument("--epic", default=None)
    p_new.add_argument("--owner", default="user")
    p_new.add_argument("--depends-on", action="append", default=[])
    p_new.add_argument("--actor", default="agent:claude")

    p_transition = sub.add_parser("transition", help="需求状态转换")
    p_transition.add_argument("requirement")
    p_transition.add_argument("--to", required=True, choices=sorted(REQ_STATUSES))
    p_transition.add_argument("--actor", default="agent:claude")
    p_transition.add_argument("--note", default="")
    p_transition.add_argument("--reason", default="")
    p_transition.add_argument(
        "--instructed-by",
        default="",
        help="打回、恢复、签收后完成或重开由 Agent 执行时，给出指示的 human:<name>",
    )

    p_task = sub.add_parser("task-set", help="更新任务状态")
    p_task.add_argument("--requirement", required=True)
    p_task.add_argument("--task", required=True)
    p_task.add_argument("--status", required=True, choices=sorted(TASK_STATUSES))
    p_task.add_argument("--actor", default="agent:claude")
    p_task.add_argument("--commit", default=None)
    p_task.add_argument("--evidence", action="append", default=[])
    p_task.add_argument("--note", default="")

    p_plan_submit = sub.add_parser("plan-submit", help="提交计划评审（agent）")
    p_plan_submit.add_argument("--requirement", required=True)
    p_plan_submit.add_argument("--actor", default="agent:claude")
    p_plan_submit.add_argument("--note", default="")

    p_plan_review = sub.add_parser("plan-review", help="计划评审（human）")
    p_plan_review.add_argument("--requirement", required=True)
    p_plan_review.add_argument(
        "--decision", required=True, choices=["approved", "changes_requested"]
    )
    p_plan_review.add_argument("--actor", default="human:user")
    p_plan_review.add_argument("--comment", default="")

    p_migrate = sub.add_parser("migrate-status", help="一键迁移到 7 态（默认 dry-run）")
    p_migrate.add_argument("--apply", action="store_true", help="写入迁移结果")
    p_migrate.add_argument("--actor", default="ci:migration-2026-12-13")

    p_uat = sub.add_parser("uat-result", help="记录 UAT 结果")
    p_uat.add_argument("--requirement", required=True)
    p_uat.add_argument("--case", required=True)
    p_uat.add_argument(
        "--status",
        required=True,
        choices=sorted(CASE_STATUSES - {"executed"}),
        help="executed 只能由 uat-run 写入",
    )
    p_uat.add_argument("--actor", default="human:user")
    p_uat.add_argument("--actual", default=None)
    p_uat.add_argument("--evidence", action="append", default=[])
    p_uat.add_argument("--defect", action="append", default=[])
    p_uat.add_argument("--note", default="")

    p_run = sub.add_parser("uat-run", help="机械执行 auto UAT 用例并生成报告")
    p_run.add_argument("--requirement", required=True)
    p_run.add_argument("--case", action="append", default=[])
    p_run.add_argument("--actor", default="agent:claude")
    p_run.add_argument("--timeout", type=int, default=None, help="单条检查超时秒数")
    p_run.add_argument("--force", action="store_true", help="重跑已 passed 的 auto 用例")

    p_sign = sub.add_parser("signoff", help="记录 human 验收签收")
    p_sign.add_argument("--requirement", required=True)
    p_sign.add_argument("--decision", required=True, choices=["accepted", "rejected"])
    p_sign.add_argument("--actor", default="human:user")
    p_sign.add_argument("--comment", default="")

    p_def_new = sub.add_parser("defect-new", help="新建缺陷")
    p_def_new.add_argument("--title", required=True)
    p_def_new.add_argument("--requirement", required=True)
    p_def_new.add_argument("--severity", default="S2", choices=sorted(SEVERITIES))
    p_def_new.add_argument("--priority", default="P1", choices=sorted(PRIORITIES))
    p_def_new.add_argument("--uat-case", default=None)
    p_def_new.add_argument("--environment", default="dev")
    p_def_new.add_argument("--step", action="append", default=[])
    p_def_new.add_argument("--expected", required=True)
    p_def_new.add_argument("--actual", required=True)
    p_def_new.add_argument("--actor", default="agent:claude")

    p_def_set = sub.add_parser("defect-set", help="更新缺陷状态")
    p_def_set.add_argument("--id", required=True)
    p_def_set.add_argument("--status", required=True, choices=sorted(DEFECT_STATUSES))
    p_def_set.add_argument("--actor", default="agent:claude")
    p_def_set.add_argument("--note", default="")
    p_def_set.add_argument("--fix-commit", default=None)
    p_def_set.add_argument("--root-cause", default=None)
    p_def_set.add_argument("--retest-status", default=None, choices=["passed", "failed"])
    p_def_set.add_argument("--retest-by", default=None)
    p_def_set.add_argument("--retest-comment", default=None)

    p_def_del = sub.add_parser("defect-delete", help="软删除缺陷（human）")
    p_def_del.add_argument("--id", required=True)
    p_def_del.add_argument("--actor", default="human:user")
    p_def_del.add_argument("--reason", default="")

    p_def_mig = sub.add_parser("defect-migrate", help="迁移已废弃的缺陷状态（默认 dry-run）")
    p_def_mig.add_argument("--apply", action="store_true", help="写入迁移结果")
    p_def_mig.add_argument("--actor", default="ci:migration")

    p_land = sub.add_parser("land", help="记录正式落地 commit/tag")
    p_land.add_argument("--requirement", required=True)
    p_land.add_argument("--commit", required=True)
    p_land.add_argument("--tag", required=True)
    p_land.add_argument("--released-at", default=None)
    p_land.add_argument("--actor", default="agent:claude")
    p_land.add_argument("--note", default="")

    p_hooks = sub.add_parser("install-hooks", help="安装 Git hooks（默认只装 commit-msg）")
    p_hooks.add_argument("--with-pre-push", action="store_true", help="同时安装 pre-push 验证钩子")
    p_hooks.add_argument("--force", action="store_true", help="覆盖已存在的非 devops-flow 钩子")
    p_hooks.add_argument("--uninstall", action="store_true", help="移除 devops-flow 生成的钩子")

    sub.add_parser("stamp", help="打印 skill 的服务 + CLI 内容 hash（管理台陈旧检测用）")

    p_lock = sub.add_parser("lock-run", help="持有数据根写锁运行一条命令")
    p_lock.add_argument("cmd", nargs=argparse.REMAINDER, help="命令，建议以 -- 开头")

    return parser


def _dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "init":
        return command_init(args)
    if args.command == "where":
        return command_where(args)
    if args.command == "validate":
        return run_validation(strict=args.strict, quiet=args.quiet)
    if args.command == "check":
        return run_validation(strict=args.strict, quiet=args.quiet)
    if args.command == "verify":
        return command_verify(args)
    if args.command == "board":
        return command_board(args)
    if args.command == "trace":
        return command_trace(args.entity, as_json=args.json, event_limit=args.events)
    if args.command == "brief":
        return command_brief(args)
    if args.command == "commit-msg":
        return commit_msg_command(args.path)
    if args.command == "req-new":
        return command_req_new(args)
    if args.command == "req-update":
        return command_req_update(args)
    if args.command == "plan-update":
        return command_plan_update(args)
    if args.command == "uat-update":
        return command_uat_update(args)
    if args.command == "index-rebuild":
        return command_index_rebuild(args)
    if args.command == "transition":
        return command_transition(args)
    if args.command == "task-set":
        return command_task_set(args)
    if args.command == "plan-submit":
        return command_plan_submit(args)
    if args.command == "plan-review":
        return command_plan_review(args)
    if args.command == "migrate-status":
        return command_migrate_status(args)
    if args.command == "uat-run":
        return command_uat_run(args)
    if args.command == "uat-result":
        return command_uat_result(args)
    if args.command == "signoff":
        return command_signoff(args)
    if args.command == "defect-new":
        return command_defect_new(args)
    if args.command == "defect-set":
        return command_defect_set(args)
    if args.command == "defect-delete":
        return command_defect_delete(args)
    if args.command == "defect-migrate":
        return command_defect_migrate(args)
    if args.command == "land":
        return command_land(args)
    if args.command == "install-hooks":
        return command_install_hooks(args)
    if args.command == "stamp":
        return command_stamp(args)
    if args.command == "lock-run":
        return command_lock_run(args)

    parser.print_help()
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command in WRITE_COMMANDS:
            # One writer at a time per data root; the change is committed to the
            # data repository before the lock is released.
            with data_lock():
                code = _dispatch(args, parser)
                _commit_data(args)
                return code
        return _dispatch(args, parser)
    except DevopsError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
