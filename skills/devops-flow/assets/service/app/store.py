"""Read model and CLI bridge for the devops-flow console.

The files under the data root remain the single source of truth. This module
only shapes them for HTTP and delegates writes to ``devopsctl`` so the same
schema, state machine, gates, and event log are used everywhere.

The console is a deployed copy of the skill's ``assets/service``. It finds
everything through the environment written by ``scripts/deploy_service.sh``:
``DEVOPSCTL`` (the skill's CLI), ``DEVOPS_DATA_ROOT`` and ``DEVOPS_CODE_ROOT``.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parent.parent
STAMP_PATH = SERVICE_DIR / ".service" / "skill-stamp"


def _cli_path() -> Path:
    raw = (os.environ.get("DEVOPSCTL") or "").strip()
    if not raw:
        raise RuntimeError(
            "DEVOPSCTL 未设置：需要 devops-flow skill 的 devopsctl.py 路径"
            "（scripts/deploy_service.sh 会把它写进 .service/env）"
        )
    path = Path(raw).expanduser().resolve()
    if not path.is_file():
        raise RuntimeError(f"DEVOPSCTL 指向的文件不存在: {path}")
    return path


CLI_PATH = _cli_path()
_SCRIPTS = str(CLI_PATH.parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import devopsctl  # noqa: E402  (path is prepared above)

_WRITE_LOCK = threading.Lock()


def code_root() -> Path:
    return devopsctl.code_root()


def data_root() -> Path:
    return devopsctl.data_root()


def stale() -> bool:
    """True when the deployed copy no longer matches the installed skill."""
    try:
        deployed = STAMP_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return True
    try:
        return deployed != devopsctl.service_stamp()
    except OSError:
        return True


def load() -> devopsctl.Repo:
    return devopsctl.load_repo()


def _is_deleted(entity: dict[str, Any]) -> bool:
    return bool(entity.get("deleted_at"))


def _defects_for(repo: devopsctl.Repo, req_id: str) -> list[dict[str, Any]]:
    return [
        defect
        for _, (_, defect) in repo.defects.items()
        if defect.get("requirement_id") == req_id and not _is_deleted(defect)
    ]


def _summary(rid: str, repo: devopsctl.Repo) -> dict[str, Any]:
    req = repo.requirements[rid][1]
    plan = repo.plans.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict)]
    cases = [c for c in (uat.get("cases") or []) if isinstance(c, dict)]
    defects = _defects_for(repo, rid)
    return {
        "id": rid,
        "title": req.get("title"),
        "status": req.get("status"),
        "priority": req.get("priority"),
        "epic": req.get("epic"),
        "owner": req.get("owner"),
        "goal": req.get("goal"),
        "updated_at": req.get("updated_at"),
        "plan_status": plan.get("status"),
        "plan_review_status": (plan.get("review") or {}).get("status")
        if isinstance(plan.get("review"), dict)
        else None,
        "docs_legacy": bool((req.get("documents") or {}).get("legacy"))
        if isinstance(req.get("documents"), dict)
        else False,
        "task_total": len(tasks),
        "task_done": sum(1 for t in tasks if t.get("status") == "done"),
        "uat_status": uat.get("status"),
        "uat_total": len(cases),
        "uat_passed": sum(1 for c in cases if c.get("status") == "passed"),
        "defects_open": sum(
            1 for d in defects if d.get("status") not in {"closed", "wontfix"}
        ),
    }


def requirements() -> list[dict[str, Any]]:
    repo = load()
    return [
        _summary(rid, repo)
        for rid in sorted(repo.requirements)
    ]


def board() -> dict[str, Any]:
    repo = load()
    config = devopsctl.load_config()
    configured = (config.get("board") or {}).get("columns") or []
    columns: list[dict[str, Any]] = []
    for column in configured:
        statuses = set(column.get("statuses") or [])
        items = [
            _summary(rid, repo)
            for rid in sorted(repo.requirements)
            if repo.requirements[rid][1].get("status") in statuses
        ]
        columns.append(
            {
                "key": column.get("key"),
                "title": column.get("title"),
                "items": items,
            }
        )
    return {"columns": columns, "total": len(repo.requirements)}


def requirement_detail(rid: str) -> dict[str, Any] | None:
    repo = load()
    if rid not in repo.requirements:
        return None
    req_path, req = repo.requirements[rid]
    plan = repo.plans.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    events = [
        event
        for _, event in repo.events
        if event.get("entity") == rid
    ]
    events.sort(key=lambda item: str(item.get("at") or ""))
    doc_state = devopsctl.document_state(req_path.parent, req, uat)
    return {
        "requirement": req,
        "plan": plan,
        "uat": uat,
        "documents": {
            "requirement_sha256": doc_state.get("requirement_sha256"),
            "plan_sha256": doc_state.get("plan_sha256"),
            "uat_plan_sha256": doc_state.get("uat_plan_sha256"),
            "legacy": doc_state.get("legacy"),
            "requirement_present": bool(doc_state.get("requirement_text")),
            "plan_present": bool(doc_state.get("plan_text")),
        },
        "defects": sorted(_defects_for(repo, rid), key=lambda d: str(d.get("id"))),
        "events": events,
        "allowed_transitions": sorted(
            devopsctl.REQ_TRANSITIONS.get(str(req.get("status") or ""), set())
        ),
        "task_transitions": devopsctl.TASK_TRANSITIONS,
        "case_transitions": sorted(devopsctl.CASE_STATUSES),
        "defect_flow": devopsctl.defect_flow(),
    }


def requirement_doc(rid: str, name: str) -> dict[str, Any] | None:
    repo = load()
    if rid not in repo.requirements:
        return None
    cfg = devopsctl.documents_config()
    key = {"requirement": "requirement_md", "plan": "plan_md"}.get(name)
    if not key:
        return None
    default = "requirement.md" if name == "requirement" else "plan.md"
    path = repo.requirements[rid][0].parent / str(cfg.get(key) or default)
    if not path.is_file():
        return {
            "name": name,
            "path": devopsctl.display_path(path),
            "markdown": "",
            "sha256": None,
            "present": False,
        }
    return {
        "name": name,
        "path": devopsctl.display_path(path),
        "markdown": path.read_text(encoding="utf-8"),
        "sha256": devopsctl.file_sha256(path),
        "present": True,
    }


UAT_REPORT_RUN_RE = re.compile(r"^\d{8}T\d{6}[+-]\d{4}(?:-\d+)?$")
UAT_REPORT_FILE_RE = re.compile(r"^(?:report\.md|UAT-\d{4}\.md|UAT-\d{4}-\d{2}\.log)$")
MAX_REPORT_FILE_BYTES = 1_000_000


def _uat_reports_dir(repo: devopsctl.Repo, rid: str) -> Path:
    return repo.requirements[rid][0].parent / "uat-reports"


def uat_reports(rid: str) -> list[dict[str, Any]] | None:
    """List ``uat-run`` report directories of a requirement, newest first."""
    repo = load()
    if rid not in repo.requirements:
        return None
    root = _uat_reports_dir(repo, rid)
    runs: list[dict[str, Any]] = []
    if not root.is_dir():
        return runs
    for run_dir in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
        if not UAT_REPORT_RUN_RE.match(run_dir.name):
            continue
        report = run_dir / "report.md"
        entry: dict[str, Any] = {
            "run": run_dir.name,
            "report_present": report.is_file(),
            "files": sorted(
                p.name for p in run_dir.iterdir() if p.is_file() and UAT_REPORT_FILE_RE.match(p.name)
            ),
            "actor": None,
            "at": None,
            "result": None,
        }
        if report.is_file():
            for line in report.read_text(encoding="utf-8", errors="replace").splitlines()[:8]:
                for key, label in (("actor", "执行人："), ("at", "执行时间："), ("result", "结果：")):
                    if line.startswith(f"- {label}"):
                        entry[key] = line[len(label) + 2 :].strip()
        runs.append(entry)
    return runs


def uat_report_file(rid: str, run: str, name: str) -> dict[str, Any] | None:
    """Read one report file. Callers must validate ``run`` / ``name`` first."""
    repo = load()
    if rid not in repo.requirements:
        return None
    path = _uat_reports_dir(repo, rid) / run / name
    if not path.is_file():
        return None
    raw = path.read_bytes()
    truncated = len(raw) > MAX_REPORT_FILE_BYTES
    return {
        "run": run,
        "name": name,
        "path": devopsctl.display_path(path),
        "content": raw[:MAX_REPORT_FILE_BYTES].decode("utf-8", errors="replace"),
        "truncated": truncated,
    }


def defects() -> list[dict[str, Any]]:
    repo = load()
    rows = [
        defect
        for _, (_, defect) in repo.defects.items()
        if not _is_deleted(defect)
    ]
    rows.sort(key=lambda item: str(item.get("id")))
    return rows


def defect_detail(did: str) -> dict[str, Any] | None:
    """One defect with its context: requirement, UAT case, events and what may happen next."""
    repo = load()
    if did not in repo.defects:
        return None
    defect = repo.defects[did][1]
    rid = str(defect.get("requirement_id") or "")
    req = repo.requirements.get(rid, (None, {}))[1]
    uat = repo.uats.get(rid, (None, {}))[1]
    case_id = defect.get("uat_case_id")
    case = next(
        (
            item
            for item in (uat.get("cases") or [])
            if isinstance(item, dict) and item.get("id") == case_id
        ),
        None,
    )
    events = [event for _, event in repo.events if event.get("entity") == did]
    events.sort(key=lambda item: str(item.get("at") or ""))
    status = str(defect.get("status") or "")
    deleted = _is_deleted(defect)
    return {
        "defect": defect,
        "requirement": (
            {"id": rid, "title": req.get("title"), "status": req.get("status")} if req else None
        ),
        "uat_case": (
            {
                "id": case.get("id"),
                "title": case.get("title"),
                "status": case.get("status"),
                "priority": case.get("priority"),
            }
            if case
            else None
        ),
        "events": events,
        "state": devopsctl.defect_state(status),
        # A soft-deleted defect is read-only: it stays visible for audit only.
        "actions": [] if deleted else devopsctl.defect_actions(status),
        "flow": devopsctl.defect_flow(),
    }


def validate() -> dict[str, Any]:
    repo = load()
    validator = devopsctl.Validator(repo)
    validator.run()
    return {
        "ok": not validator.errors,
        "errors": validator.errors,
        "warnings": validator.warnings + validator.legacy_warnings,
        "requirements": len(repo.requirements),
        "defects": len(repo.defects),
        "events": len(repo.events),
    }


def _git(cwd: Path, *args: str, timeout: float = 10.0) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"git 不可用: {exc}"
    text = (proc.stdout or "") + (proc.stderr or "")
    return text.strip()


def _repo_status(root: Path) -> dict[str, Any]:
    if not (root / ".git").exists():
        return {
            "root": str(root),
            "available": False,
            "branch": "-",
            "status": [],
            "dirty": False,
            "log": [],
        }
    status = _git(root, "status", "--short")
    return {
        "root": str(root),
        "available": True,
        "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD") or "-",
        "status": status.splitlines() if status else [],
        "dirty": bool(status),
        "log": _git(root, "log", "--oneline", "-5").splitlines(),
    }


def git_status() -> dict[str, Any]:
    """Code repository status (top level, what the console renders) plus the data root."""
    return {**_repo_status(code_root()), "data": _repo_status(data_root())}


def run_cli(*args: str) -> tuple[bool, str]:
    """Run devopsctl with a single writer lock, returning (ok, message).

    devopsctl takes the data root's cross-process lock itself, so an agent
    running the CLI at the same time is serialised with this call.
    """
    with _WRITE_LOCK:
        try:
            proc = subprocess.run(
                [sys.executable, str(CLI_PATH), *args],
                cwd=str(code_root()),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"devopsctl 执行失败: {exc}"
    message = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, message
