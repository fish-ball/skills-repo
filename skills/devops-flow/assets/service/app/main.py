"""devops-flow console: an optional HTTP front end over the data root.

Reads the files under the data root and exposes a small HTTP API plus a static
management console. All writes are delegated to ``devopsctl`` so the same
validation, state machine, gates, and immutable event log apply as for the CLI.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import statistics
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import messages, store

ACTOR_PATTERN = r"^(human|agent|ci):[A-Za-z0-9_.-]{1,64}$"

REQ_ID_RE = re.compile(r"^REQ-\d{4}$")
BUG_ID_RE = re.compile(r"^BUG-\d{4}$")
TASK_ID_RE = re.compile(r"^TASK-\d{4}$")
UAT_ID_RE = re.compile(r"^UAT-\d{4}$")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ICON_DIR = STATIC_DIR / "icons"

LOCAL_ACTOR = (os.environ.get("DEVOPS_LOCAL_ACTOR") or "human:local").strip() or "human:local"
SERVICE_NAME = (os.environ.get("DEVOPS_SERVICE_NAME") or "devops-flow").strip() or "devops-flow"

# The sandbox proxy only forwards X-Platform-* headers when the platform marked
# the request as authenticated (X-Platform-Injected: 1) and strips the marker
# itself. Headers arriving here therefore carry the platform login identity.


def _clean_actor_name(raw: str) -> str:
    value = raw.strip()
    if value.lower().startswith("human:"):
        value = value[6:]
    value = re.sub(r"[^A-Za-z0-9_.-]", "-", value).strip(".-_")
    return value[:64]


def _decode_nickname(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if value.startswith("utf8.b64."):
        value = value[len("utf8.b64.") :]
        try:
            padded = value.replace("-", "+").replace("_", "/")
            padded += "=" * (-len(padded) % 4)
            return base64.b64decode(padded).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return ""
    return value


def resolve_identity(request: Request) -> dict[str, str | None]:
    """Resolve the logged-in user from platform-injected headers.

    Never trust a client-supplied actor string: writes always use this value.
    Direct localhost access (no platform proxy prefix) keeps a local fallback.
    """
    headers = request.headers
    user_id = (headers.get("x-platform-user-id") or "").strip()
    username = (headers.get("x-platform-user-username") or "").strip()
    nickname = (headers.get("x-platform-user-nickname") or "").strip()
    proxied = bool((headers.get("x-forwarded-prefix") or "").strip())

    if proxied:
        for raw in (username, user_id):
            name = _clean_actor_name(raw)
            if name:
                return {
                    "actor": f"human:{name}",
                    "source": "platform",
                    "user_id": user_id or None,
                    "username": username or None,
                    "nickname": _decode_nickname(nickname) or None,
                }

    client_host = request.client.host if request.client else ""
    if not proxied and client_host in {"127.0.0.1", "::1"}:
        return {
            "actor": LOCAL_ACTOR,
            "source": "local",
            "user_id": None,
            "username": None,
            "nickname": "本地直连",
        }

    return {
        "actor": None,
        "source": "unauthenticated",
        "user_id": None,
        "username": None,
        "nickname": None,
    }


def require_actor(request: Request) -> tuple[str | None, JSONResponse | None]:
    identity = resolve_identity(request)
    actor = identity["actor"]
    if actor:
        return str(actor), None
    return None, failure(
        "无法确认当前登录用户，请通过平台管理台访问",
        "unauthenticated",
        401,
    )

app = FastAPI(
    title="devops-flow",
    version="0.1.0",
    description="需求、计划、UAT、缺陷与追溯的文件化管理台。",
)

_METRIC_LOCK = threading.Lock()
_METRICS: deque[dict[str, object]] = deque(maxlen=1000)
_METRICS_STARTED = time.time()


def _record_metric(method: str, path: str, status: int, duration_ms: float) -> None:
    with _METRIC_LOCK:
        _METRICS.append(
            {
                "method": method,
                "path": path,
                "status": status,
                "duration_ms": round(duration_ms, 2),
                "at": round(time.time(), 3),
            }
        )


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * fraction))))
    return round(ordered[index], 2)


def _metrics_snapshot() -> dict:
    with _METRIC_LOCK:
        records = list(_METRICS)
    groups: dict[str, dict[str, object]] = {}
    for item in records:
        key = f"{item['method']} {item['path']}"
        bucket = groups.setdefault(
            key, {"method": item["method"], "path": item["path"], "durations": [], "statuses": {}}
        )
        durations = bucket["durations"]
        assert isinstance(durations, list)
        durations.append(float(item["duration_ms"]))
        statuses = bucket["statuses"]
        assert isinstance(statuses, dict)
        status_key = str(item["status"])
        statuses[status_key] = int(statuses.get(status_key, 0)) + 1
    paths = []
    for bucket in groups.values():
        durations = bucket["durations"]
        assert isinstance(durations, list)
        paths.append(
            {
                "method": bucket["method"],
                "path": bucket["path"],
                "count": len(durations),
                "avg_ms": round(statistics.fmean(durations), 2) if durations else 0.0,
                "p50_ms": _percentile(durations, 0.5),
                "p95_ms": _percentile(durations, 0.95),
                "max_ms": round(max(durations), 2) if durations else 0.0,
                "statuses": bucket["statuses"],
            }
        )
    paths.sort(key=lambda item: (-int(item["count"]), str(item["path"])))
    return {
        "started_at": _METRICS_STARTED,
        "total": len(records),
        "paths": paths,
        "recent": records[-20:],
    }


@app.middleware("http")
async def api_cache_and_metrics(request: Request, call_next):
    started = time.perf_counter()
    path = request.url.path
    response = await call_next(request)
    if (
        request.method == "GET"
        and path.startswith("/api/")
        and path != "/api/metrics"
        and response.status_code == 200
    ):
        if hasattr(response, "body_iterator"):
            body = b"".join([chunk async for chunk in response.body_iterator])
        else:
            body = getattr(response, "body", None)
        if body is not None:
            etag = '"' + hashlib.sha256(body).hexdigest()[:24] + '"'
            cache_headers = {"ETag": etag, "Cache-Control": "no-cache"}
            if request.headers.get("if-none-match") in {etag, "*"}:
                response = Response(status_code=304, headers=cache_headers)
            else:
                headers = {**dict(response.headers), **cache_headers}
                response = Response(
                    content=body,
                    status_code=response.status_code,
                    headers=headers,
                    media_type=response.media_type,
                )
    route = request.scope.get("route")
    # The console is updated in place; never let browsers serve stale HTML/CSS/JS
    # after a deploy. Revalidation via ETag/Last-Modified still returns 304.
    if (
        request.method == "GET"
        and (
            path == "/"
            or path.startswith("/static/")
            or path in {"/favicon.ico", "/favicon.svg", "/apple-touch-icon.png"}
        )
        and response.status_code in {200, 304}
    ):
        response.headers["Cache-Control"] = "no-cache"
    metric_path = str(getattr(route, "path", path))
    duration_ms = (time.perf_counter() - started) * 1000.0
    if path != "/api/metrics":
        _record_metric(request.method, metric_path, response.status_code, duration_ms)
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def success(data=None, message: str = "ok") -> dict:
    return {"ok": True, "message": message, "data": data, "code": None}


def failure(
    message: str, code: str = "error", status_code: int = 400, data=None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "message": message, "data": data, "code": code},
    )


def _cli_failure(message: str) -> JSONResponse:
    """Gate failures are reworded for humans; the raw text stays in ``data.detail``."""
    raw = message or "devopsctl 执行失败"
    friendly = messages.friendly_gate_message(raw)
    if friendly is None:
        return failure(raw, "devopsctl_error", 400)
    return failure(friendly, "devopsctl_error", 400, {"detail": raw})


def _bad_id(value: str, pattern: re.Pattern[str], label: str) -> JSONResponse | None:
    if pattern.match(value):
        return None
    return failure(f"{label} 格式非法: {value!r}", "bad_id", 400)


def _run(args: list[str], ok_message: str) -> JSONResponse | dict:
    ok, message = store.run_cli(*args)
    if not ok:
        return failure(message or "devopsctl 执行失败", "devopsctl_error", 400)
    return success(None, message or ok_message)


# --------------------------------------------------------------------- models
class TransitionBody(BaseModel):
    to: str = Field(..., min_length=1)
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    note: str = ""
    reason: str = ""


class TaskStatusBody(BaseModel):
    status: Literal["todo", "in_progress", "blocked", "done"]
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    commit: str | None = None
    evidence: list[str] = Field(default_factory=list)
    note: str = ""


class UatResultBody(BaseModel):
    status: Literal["not_run", "passed", "failed", "blocked"]
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    actual: str | None = None
    evidence: list[str] = Field(default_factory=list)
    defect_ids: list[str] = Field(default_factory=list)
    note: str = ""


class SignoffBody(BaseModel):
    decision: Literal["accepted", "rejected"]
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    comment: str = ""


class PlanSubmitBody(BaseModel):
    actor: str = Field("agent:claude", pattern=ACTOR_PATTERN)
    note: str = ""


class PlanReviewBody(BaseModel):
    decision: Literal["approved", "changes_requested"]
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    comment: str = ""


class RequirementCreateBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    slug: str = Field(..., pattern=r"^[a-z0-9][a-z0-9-]*$")
    goal: str = Field(..., min_length=1)
    acceptance_criteria: list[str] = Field(..., min_length=1)
    priority: Literal["P0", "P1", "P2", "P3"] = "P1"
    epic: str | None = None
    owner: str = "user"
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)


class DefectCreateBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    requirement_id: str
    severity: Literal["S1", "S2", "S3", "S4"] = "S2"
    priority: Literal["P0", "P1", "P2", "P3"] = "P1"
    uat_case_id: str | None = None
    environment: str = "dev"
    steps: list[str] = Field(..., min_length=1)
    expected: str = Field(..., min_length=1)
    actual: str = Field(..., min_length=1)
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)


class DefectStatusBody(BaseModel):
    status: Literal[
        "open",
        "triaged",
        "in_progress",
        "fixed",
        "closed",
        "reopened",
        "wontfix",
    ]
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    note: str = ""
    fix_commit: str | None = None
    root_cause: str | None = None
    retest_status: Literal["passed", "failed"] | None = None
    retest_by: str | None = None
    retest_comment: str | None = None


class DefectDeleteBody(BaseModel):
    actor: str = Field("human:user", pattern=ACTOR_PATTERN)
    reason: str = ""


# ---------------------------------------------------------------------- reads
@app.get("/api/health", response_model=None)
def health() -> dict | JSONResponse:
    try:
        repo = store.load()
        data_root = str(store.data_root())
        code_root = str(store.code_root())
    except Exception as exc:  # pragma: no cover - defensive
        return failure(f"读取 devops 数据失败: {exc}", "data_unavailable", 500)
    return success(
        {
            "status": "ok",
            "service": SERVICE_NAME,
            "cli": str(store.CLI_PATH),
            "data_root": data_root,
            "code_root": code_root,
            # True when the skill changed since this copy was deployed:
            # re-run scripts/deploy_service.sh.
            "stale": store.stale(),
            "requirements": len(repo.requirements),
            "defects": len(repo.defects),
            "events": len(repo.events),
        }
    )


@app.get("/api/config", response_model=None)
def config() -> dict:
    cfg = store.devopsctl.load_config()
    return success(
        {
            "statuses": cfg.get("statuses") or {},
            "transitions": cfg.get("transitions") or {},
            "commit": cfg.get("commit") or {},
            "roles": cfg.get("roles") or {},
            # 缺陷状态机口径（状态含义、下一步、负责人、可执行动作）来自 devopsctl。
            "defect_flow": store.devopsctl.defect_flow(),
        }
    )


@app.get("/api/me", response_model=None)
def me(request: Request) -> dict:
    identity = resolve_identity(request)
    return success(
        {
            **identity,
            "locked": bool(identity["actor"]),
            "writable": bool(identity["actor"]),
        }
    )


@app.get("/api/board", response_model=None)
def get_board() -> dict:
    return success(store.board())


@app.get("/api/requirements", response_model=None)
def get_requirements() -> dict:
    return success(store.requirements())


@app.post("/api/requirements", response_model=None)
def create_requirement(
    request: Request, body: RequirementCreateBody
) -> dict | JSONResponse:
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "req-new",
        "--title",
        body.title,
        "--slug",
        body.slug,
        "--goal",
        body.goal,
        "--priority",
        body.priority,
        "--owner",
        body.owner,
        "--actor",
        actor,
    ]
    if body.epic:
        args += ["--epic", body.epic]
    for criterion in body.acceptance_criteria:
        args += ["--ac", criterion]
    return _run(args, "需求已创建")


@app.get("/api/requirements/{req_id}", response_model=None)
def get_requirement(req_id: str) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    detail = store.requirement_detail(req_id)
    if detail is None:
        return failure(f"需求不存在: {req_id}", "not_found", 404)
    return success(detail)


@app.get("/api/requirements/{req_id}/docs/{doc_name}", response_model=None)
def get_requirement_doc(req_id: str, doc_name: str) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    if doc_name not in {"requirement", "plan"}:
        return failure(f"文档名非法: {doc_name!r}", "bad_doc", 400)
    doc = store.requirement_doc(req_id, doc_name)
    if doc is None:
        return failure(f"需求不存在: {req_id}", "not_found", 404)
    return success(doc)


@app.get("/api/requirements/{req_id}/uat-reports", response_model=None)
def list_uat_reports(req_id: str) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    runs = store.uat_reports(req_id)
    if runs is None:
        return failure(f"需求不存在: {req_id}", "not_found", 404)
    return success(runs)


@app.get("/api/requirements/{req_id}/uat-reports/{run}/{name}", response_model=None)
def get_uat_report_file(req_id: str, run: str, name: str) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    if not store.UAT_REPORT_RUN_RE.match(run):
        return failure(f"报告目录名非法: {run!r}", "bad_id", 400)
    if not store.UAT_REPORT_FILE_RE.match(name):
        return failure(f"报告文件名非法: {name!r}", "bad_id", 400)
    data = store.uat_report_file(req_id, run, name)
    if data is None:
        return failure(f"报告文件不存在: {run}/{name}", "not_found", 404)
    return success(data)


@app.post("/api/requirements/{req_id}/transition", response_model=None)
def transition(
    req_id: str, request: Request, body: TransitionBody
) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "transition",
        req_id,
        "--to",
        body.to,
        "--actor",
        actor,
        "--note",
        body.note,
        "--reason",
        body.reason,
    ]
    ok, message = store.run_cli(*args)
    if not ok:
        return _cli_failure(message)
    return success(None, message or "状态已更新")


@app.post("/api/requirements/{req_id}/plan/submit", response_model=None)
def submit_plan(
    req_id: str, request: Request, body: PlanSubmitBody
) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "plan-submit",
        "--requirement",
        req_id,
        "--actor",
        actor,
        "--note",
        body.note,
    ]
    return _run(args, "计划已提交评审")


@app.post("/api/requirements/{req_id}/plan/review", response_model=None)
def review_plan(
    req_id: str, request: Request, body: PlanReviewBody
) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    if not str(actor).startswith("human:"):
        return failure("计划评审只能由 human 执行", "human_only", 403)
    args = [
        "plan-review",
        "--requirement",
        req_id,
        "--decision",
        body.decision,
        "--actor",
        actor,
        "--comment",
        body.comment,
    ]
    return _run(args, "计划评审已记录")


@app.post("/api/requirements/{req_id}/tasks/{task_id}/status", response_model=None)
def set_task(
    req_id: str, task_id: str, request: Request, body: TaskStatusBody
) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    if (bad := _bad_id(task_id, TASK_ID_RE, "任务 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "task-set",
        "--requirement",
        req_id,
        "--task",
        task_id,
        "--status",
        body.status,
        "--actor",
        actor,
        "--note",
        body.note,
    ]
    if body.commit:
        args += ["--commit", body.commit]
    for evidence in body.evidence:
        args += ["--evidence", evidence]
    return _run(args, "任务状态已更新")


@app.post("/api/requirements/{req_id}/uat/{case_id}/result", response_model=None)
def set_uat(
    req_id: str, case_id: str, request: Request, body: UatResultBody
) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    if (bad := _bad_id(case_id, UAT_ID_RE, "UAT 用例 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "uat-result",
        "--requirement",
        req_id,
        "--case",
        case_id,
        "--status",
        body.status,
        "--actor",
        actor,
        "--note",
        body.note,
    ]
    if body.actual is not None:
        args += ["--actual", body.actual]
    for evidence in body.evidence:
        args += ["--evidence", evidence]
    for defect_id in body.defect_ids:
        if not BUG_ID_RE.match(defect_id):
            return failure(f"缺陷 ID 格式非法: {defect_id!r}", "bad_id", 400)
        args += ["--defect", defect_id]
    return _run(args, "UAT 结果已记录")


@app.post("/api/requirements/{req_id}/signoff", response_model=None)
def signoff(
    req_id: str, request: Request, body: SignoffBody
) -> dict | JSONResponse:
    if (bad := _bad_id(req_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "signoff",
        "--requirement",
        req_id,
        "--decision",
        body.decision,
        "--actor",
        actor,
        "--comment",
        body.comment,
    ]
    return _run(args, "签收已记录")


@app.get("/api/defects", response_model=None)
def get_defects() -> dict:
    return success(store.defects())


@app.post("/api/defects", response_model=None)
def create_defect(request: Request, body: DefectCreateBody) -> dict | JSONResponse:
    if (bad := _bad_id(body.requirement_id, REQ_ID_RE, "需求 ID")) is not None:
        return bad
    if body.uat_case_id and not UAT_ID_RE.match(body.uat_case_id):
        return failure(f"UAT 用例 ID 格式非法: {body.uat_case_id!r}", "bad_id", 400)
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "defect-new",
        "--title",
        body.title,
        "--requirement",
        body.requirement_id,
        "--severity",
        body.severity,
        "--priority",
        body.priority,
        "--environment",
        body.environment,
        "--expected",
        body.expected,
        "--actual",
        body.actual,
        "--actor",
        actor,
    ]
    if body.uat_case_id:
        args += ["--uat-case", body.uat_case_id]
    for step in body.steps:
        args += ["--step", step]
    return _run(args, "缺陷已创建")


@app.get("/api/defects/{defect_id}", response_model=None)
def get_defect(defect_id: str) -> dict | JSONResponse:
    if (bad := _bad_id(defect_id, BUG_ID_RE, "缺陷 ID")) is not None:
        return bad
    detail = store.defect_detail(defect_id)
    if detail is None:
        return failure(f"缺陷不存在: {defect_id}", "not_found", 404)
    return success(detail)


@app.post("/api/defects/{defect_id}/status", response_model=None)
def set_defect(
    defect_id: str, request: Request, body: DefectStatusBody
) -> dict | JSONResponse:
    if (bad := _bad_id(defect_id, BUG_ID_RE, "缺陷 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    args = [
        "defect-set",
        "--id",
        defect_id,
        "--status",
        body.status,
        "--actor",
        actor,
        "--note",
        body.note,
    ]
    if body.fix_commit:
        args += ["--fix-commit", body.fix_commit]
    if body.root_cause:
        args += ["--root-cause", body.root_cause]
    if body.retest_status:
        args += ["--retest-status", body.retest_status]
    retest_by = actor if body.status == "closed" else body.retest_by
    if retest_by:
        args += ["--retest-by", retest_by]
    if body.retest_comment:
        args += ["--retest-comment", body.retest_comment]
    return _run(args, "缺陷状态已更新")


@app.post("/api/defects/{defect_id}/delete", response_model=None)
def delete_defect(
    defect_id: str, request: Request, body: DefectDeleteBody
) -> dict | JSONResponse:
    if (bad := _bad_id(defect_id, BUG_ID_RE, "缺陷 ID")) is not None:
        return bad
    actor, auth_error = require_actor(request)
    if auth_error is not None:
        return auth_error
    if not str(actor).startswith("human:"):
        return failure("删除缺陷只能由 human 执行", "human_only", 403)
    args = [
        "defect-delete",
        "--id",
        defect_id,
        "--actor",
        actor,
        "--reason",
        body.reason,
    ]
    return _run(args, "缺陷已删除")


@app.get("/api/validate", response_model=None)
def validate() -> dict:
    return success(store.validate())


@app.get("/api/metrics", response_model=None)
def metrics() -> dict:
    return success(_metrics_snapshot())


@app.get("/api/git/status", response_model=None)
def git_status() -> dict:
    return success(store.git_status())


# --------------------------------------------------------------------- static
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    return FileResponse(ICON_DIR / "favicon.ico", media_type="image/x-icon")


@app.get("/favicon.svg", include_in_schema=False)
def favicon_svg() -> FileResponse:
    return FileResponse(ICON_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/apple-touch-icon.png", include_in_schema=False)
def apple_touch_icon() -> FileResponse:
    return FileResponse(ICON_DIR / "apple-touch-icon.png", media_type="image/png")
