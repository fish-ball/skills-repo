"""Smoke tests for the devops-flow console. pytest.

The console is imported once against a throwaway data root built here; nothing
touches a real project's data. Most write tests replace ``store.run_cli`` with
a recorder; one test exercises the real CLI subprocess.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

SKILL_DIR = Path(__file__).resolve().parents[2]
SERVICE_SRC = SKILL_DIR / "assets" / "service"
CLI = SKILL_DIR / "scripts" / "devopsctl.py"


def _cli(code: Path, data: Path, *args: str) -> None:
    env = dict(os.environ, DEVOPS_CODE_ROOT=str(code), DEVOPS_DATA_ROOT=str(data))
    subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(code),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def _write_yaml(path: Path, data: dict) -> None:
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def _fill_plan_and_uat(req_dir: Path) -> None:
    """Give a fresh requirement one task and one auto UAT case."""
    plan = yaml.safe_load((req_dir / "plan.yaml").read_text(encoding="utf-8"))
    plan["tasks"] = [
        {
            "id": "TASK-0001",
            "title": "实现",
            "status": "todo",
            "depends_on": [],
            "files": ["src/a.py"],
            "acceptance": ["行为符合 AC-1"],
            "ac_ids": ["AC-1"],
            "commit": None,
            "evidence": [],
        }
    ]
    _write_yaml(req_dir / "plan.yaml", plan)
    uat = yaml.safe_load((req_dir / "uat.yaml").read_text(encoding="utf-8"))
    uat["cases"] = [
        {
            "id": "UAT-0001",
            "priority": "must",
            "ac_ids": ["AC-1"],
            "title": "命令通过",
            "precondition": "无",
            "steps": ["执行检查命令"],
            "expected": "输出 ok",
            "mode": "auto",
            "checks": [{"run": "echo ok", "expect_stdout_contains": ["ok"]}],
            "actual": None,
            "status": "not_run",
            "defect_ids": [],
            "evidence": [],
            "report": None,
            "tested_by": None,
            "tested_at": None,
        }
    ]
    _write_yaml(req_dir / "uat.yaml", uat)


def _build_fixture() -> tuple[Path, Path]:
    """REQ-0001 (draft, with documents) and REQ-0002 (acceptance, with uat-run reports)."""
    tmp = Path(tempfile.mkdtemp(prefix="devops-flow-console-"))
    code = tmp / "code"
    code.mkdir()
    data = tmp / "data"
    subprocess.run(["git", "init", "-q"], cwd=code, check=True, capture_output=True)
    _cli(code, data, "init", "--project", "demo", "--data-root", str(data), "--no-hooks")
    _cli(code, data, "req-new", "--title", "示例需求", "--slug", "sample",
         "--goal", "验证读接口", "--ac", "文档可读")
    _cli(code, data, "req-new", "--title", "自动验收需求", "--slug", "auto-uat",
         "--goal", "验证报告接口", "--ac", "报告可读")

    # Walk REQ-0002 through the real gates so the fixture is valid data:
    # picked into review, plan approved (which starts execution), task done.
    _fill_plan_and_uat(data / "requirements" / "REQ-0002-auto-uat")
    rid = "REQ-0002"
    _cli(code, data, "transition", rid, "--to", "review", "--actor", "agent:test")
    _cli(code, data, "plan-submit", "--requirement", rid, "--actor", "agent:test")
    _cli(code, data, "plan-review", "--requirement", rid, "--decision", "approved",
         "--actor", "human:tester")
    _cli(code, data, "task-set", "--requirement", rid, "--task", "TASK-0001",
         "--status", "done", "--actor", "agent:test", "--evidence", "fixture")
    _cli(code, data, "transition", rid, "--to", "acceptance", "--actor", "agent:test")
    _cli(code, data, "uat-run", "--requirement", rid, "--actor", "agent:test")

    # BUG-0001 stays open for read tests; BUG-0002 is walked through the real CLI.
    for title, requirement in (("示例缺陷", "REQ-0001"), ("流转缺陷", "REQ-0002")):
        _cli(code, data, "defect-new", "--title", title, "--requirement", requirement,
             "--severity", "S3", "--step", "点击", "--expected", "可用", "--actual", "无响应")
    return code, data


CODE_ROOT, DATA_ROOT = _build_fixture()
os.environ["DEVOPSCTL"] = str(CLI)
os.environ["DEVOPS_CODE_ROOT"] = str(CODE_ROOT)
os.environ["DEVOPS_DATA_ROOT"] = str(DATA_ROOT)
os.environ["DEVOPS_SERVICE_NAME"] = "devops-flow-test"
sys.path.insert(0, str(SERVICE_SRC))

from fastapi.testclient import TestClient  # noqa: E402

from app import messages, store  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)


def test_health() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    data = payload["data"]
    assert data["status"] == "ok"
    assert data["service"] == "devops-flow-test"
    assert data["cli"] == str(CLI)
    assert data["data_root"] == str(DATA_ROOT)
    assert data["code_root"] == str(CODE_ROOT)
    # Running straight from the skill: nothing was deployed, so no stamp exists.
    assert data["stale"] is True


def test_health_is_fresh_when_stamp_matches_skill(monkeypatch, tmp_path) -> None:
    stamp = tmp_path / "skill-stamp"
    stamp.write_text(store.devopsctl.service_stamp(), encoding="utf-8")
    monkeypatch.setattr("app.store.STAMP_PATH", stamp)
    assert client.get("/api/health").json()["data"]["stale"] is False

    stamp.write_text("0" * 64, encoding="utf-8")
    assert client.get("/api/health").json()["data"]["stale"] is True


def test_board() -> None:
    response = client.get("/api/board")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    keys = [column["key"] for column in payload["data"]["columns"]]
    assert keys == ["draft", "review", "in_progress", "acceptance", "done", "abandoned"]


def test_requirement_docs_endpoints() -> None:
    detail = client.get("/api/requirements/REQ-0001")
    assert detail.status_code == 200
    data = detail.json()["data"]
    assert data["requirement"]["id"] == "REQ-0001"
    assert data["requirement"]["status"]
    assert "documents" in data

    for name in ("requirement", "plan"):
        response = client.get(f"/api/requirements/REQ-0001/docs/{name}")
        assert response.status_code == 200
        doc = response.json()["data"]
        assert doc["name"] == name
        assert "markdown" in doc
        assert "sha256" in doc

    bad = client.get("/api/requirements/REQ-0001/docs/nope")
    assert bad.status_code == 400


def test_requirement_doc_path_is_relative_to_data_root() -> None:
    doc = client.get("/api/requirements/REQ-0001/docs/requirement").json()["data"]
    assert doc["path"] == "requirements/REQ-0001-sample/requirement.md"
    assert doc["present"] is True
    assert doc["markdown"].startswith("# REQ-0001")


def test_git_status_reports_code_and_data_repositories() -> None:
    data = client.get("/api/git/status").json()["data"]
    assert data["root"] == str(CODE_ROOT)
    assert data["available"] is True
    assert data["data"]["root"] == str(DATA_ROOT)
    assert data["data"]["available"] is True
    assert data["data"]["log"], "数据仓库应有初始提交"


def test_create_requirement_runs_the_real_cli() -> None:
    response = client.post(
        "/api/requirements",
        headers=PLATFORM_HEADERS,
        json={
            "title": "从管理台创建",
            "slug": "from-console",
            "goal": "验证写操作委托 devopsctl",
            "acceptance_criteria": ["需求落盘"],
        },
    )
    assert response.status_code == 200, response.text
    detail = client.get("/api/requirements/REQ-0003").json()["data"]
    assert detail["requirement"]["title"] == "从管理台创建"
    events = sorted(detail["events"], key=lambda item: item["at"])
    assert events[0]["type"] == "created"
    assert events[0]["actor"] == {"type": "human", "name": "10000001"}
    assert client.get("/api/validate").json()["data"]["ok"] is True


def test_console_reads_see_cli_writes_through_index() -> None:
    _cli(
        CODE_ROOT,
        DATA_ROOT,
        "req-update",
        "--requirement",
        "REQ-0001",
        "--patch",
        '{"non_goals":["索引刷新验证"]}',
        "--actor",
        "agent:test",
    )
    detail = client.get("/api/requirements/REQ-0001")
    assert detail.status_code == 200
    assert detail.json()["data"]["requirement"]["non_goals"] == ["索引刷新验证"]
    assert (DATA_ROOT / "generated" / "index.sqlite").is_file()


def test_plan_review_requires_identity() -> None:
    response = client.post(
        "/api/requirements/REQ-0001/plan/review",
        json={"decision": "approved"},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


def test_requirements_list() -> None:
    response = client.get("/api/requirements")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert isinstance(payload["data"], list)


def test_missing_requirement_404() -> None:
    response = client.get("/api/requirements/REQ-9999")
    assert response.status_code == 404
    assert response.json()["ok"] is False


def test_validate() -> None:
    response = client.get("/api/validate")
    assert response.status_code == 200
    assert isinstance(response.json()["data"]["errors"], list)


def test_api_etag_revalidation() -> None:
    first = client.get("/api/board")
    assert first.status_code == 200
    etag = first.headers.get("etag")
    assert etag and etag.startswith('"')
    assert first.headers.get("cache-control") == "no-cache"

    cached = client.get("/api/board", headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""

    # The platform proxy breaks on upstream gzip responses; keep JSON plain.
    plain = client.get("/api/board", headers={"Accept-Encoding": "gzip"})
    assert plain.status_code == 200
    assert "content-encoding" not in plain.headers
    assert plain.json()["ok"] is True

    # The console entry page must also stay uncompressed for the proxy.
    index = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert index.status_code == 200
    assert "content-encoding" not in index.headers
    assert "content-length" in index.headers


def test_metrics_records_recent_requests() -> None:
    client.get("/api/health")
    response = client.get("/api/metrics")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] > 0
    board_stats = next(
        (item for item in data["paths"] if item["path"] == "/api/board"), None
    )
    assert board_stats is not None
    assert board_stats["count"] >= 1
    assert board_stats["p95_ms"] >= 0


def test_frontend_loads_docs_lazily_and_filters_lists() -> None:
    detail = client.get("/static/js/views/requirement-detail.js").text
    assert "ensureDoc" in detail
    assert "docsLoaded" in detail
    assert "加载需求文档" in detail
    board = client.get("/static/js/views/board.js").text
    assert "board-search" in board
    requirements = client.get("/static/js/views/requirements.js").text
    assert "req-search" in requirements
    defects = client.get("/static/js/views/defects.js").text
    assert "defect-search" in defects
    assert "defect-filter-status" in defects


def test_static_index_shows_brand() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "DevOps 项目管理" in response.text
    assert "需求 · 计划 · UAT · 缺陷" in response.text
    assert "scope-note" not in response.text


def test_brand_icons_are_linked_and_served() -> None:
    index = client.get("/").text
    for marker in (
        'rel="icon"',
        "static/icons/favicon.ico",
        "static/icons/favicon.svg",
        "static/icons/apple-touch-icon.png",
        "static/icons/safari-pinned-tab.svg",
        "static/icons/site.webmanifest",
        'content="#070B1A"',
        "static/icons/app-icon.svg",
        'class="brand-mark"',
        'class="mobile-mark"',
    ):
        assert marker in index, marker
    assert "brand-dot" not in index

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 200
    assert favicon.headers["content-type"] == "image/x-icon"
    assert favicon.headers["cache-control"] == "no-cache"
    assert favicon.content[:4] == b"\x00\x00\x01\x00"

    svg = client.get("/favicon.svg")
    assert svg.status_code == 200
    assert "image/svg+xml" in svg.headers["content-type"]
    assert b"<svg" in svg.content

    touch = client.get("/apple-touch-icon.png")
    assert touch.status_code == 200
    assert touch.headers["content-type"] == "image/png"
    assert touch.content[:8] == b"\x89PNG\r\n\x1a\n"

    manifest = client.get("/static/icons/site.webmanifest")
    assert manifest.status_code == 200
    data = json.loads(manifest.text)
    assert data["name"] == "DevOps Flow Skill"
    assert data["theme_color"] == "#070B1A"
    assert data["start_url"] == "../../"
    for icon in data["icons"]:
        assert client.get("/static/icons/" + icon["src"]).status_code == 200

    logo = client.get("/static/icons/app-icon.svg")
    assert logo.status_code == 200
    assert b"<svg" in logo.content

    brand_dir = SKILL_DIR / "assets" / "brand"
    for relative in (
        "README.md",
        "svg/devops-flow-app-icon.svg",
        "web/favicon.ico",
        "ico/devops-flow.ico",
        "icns/devops-flow.icns",
        "png/app/devops-flow-app-256.png",
        "png/tray/devops-flow-tray-template-32.png",
        "png/banner/devops-flow-social-og-1200x630.png",
    ):
        assert (brand_dir / relative).is_file(), relative


def test_static_index_uses_hash_routes() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert 'href="#/board"' in response.text
    assert 'href="#/requirements"' in response.text
    assert 'type="module"' in response.text
    assert "static/js/app.js" in response.text


def test_static_router_module_served() -> None:
    response = client.get("/static/js/router.js")
    assert response.status_code == 200
    assert "text/javascript" in response.headers["content-type"]
    assert "hashchange" in response.text
    assert "defineRoutes" in response.text


def test_requirement_detail_tabs_are_routed() -> None:
    app_js = client.get("/static/js/app.js").text
    assert '"/requirements/:id/:tab"' in app_js
    assert "detailKey" in app_js

    router = client.get("/static/js/router.js").text
    assert "sameView" in router
    assert ".update(" in router

    detail = client.get("/static/js/views/requirement-detail.js").text
    for tab in ("requirement", "plan", "tasks", "uat", "defects", "events"):
        assert f'"{tab}"' in detail, tab
    assert "tabHref" in detail
    assert "update(nextCtx)" in detail
    assert "restorePanelScroll" in detail
    assert "snapshotForm" in detail
    assert "ctx.reload()" not in detail


def test_static_view_modules_served() -> None:
    for path in (
        "/static/js/app.js",
        "/static/js/core/api.js",
        "/static/js/core/ui.js",
        "/static/js/core/actor.js",
        "/static/js/core/markdown.js",
        "/static/js/core/defect-flow.js",
        "/static/js/views/board.js",
        "/static/js/views/requirements.js",
        "/static/js/views/requirement-detail.js",
        "/static/js/views/defects.js",
        "/static/js/views/defect-detail.js",
        "/static/js/views/validate.js",
        "/static/js/views/git.js",
        "/static/js/views/not-found.js",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "text/javascript" in response.headers["content-type"], path


PLATFORM_HEADERS = {
    "X-Forwarded-Prefix": "/api/v1/runtime/example/apps/devops-flow",
    "X-Platform-User-Id": "10000001",
    "X-Platform-User-Username": "10000001",
    "X-Platform-User-Nickname": "utf8.b64.5ZGG5rue55qE5oWi5p2_",
}


def test_board_ended_lane_toggle_and_layout_assets() -> None:
    module = client.get("/static/js/views/board.js").text
    assert "abandoned" in module
    assert "board-show-ended" in module

    css = client.get("/static/style.css").text
    assert "grid-auto-flow: column" in css
    assert "grid-auto-columns: minmax(0, 1fr)" in css
    assert "overflow-y: overlay" in css
    assert "scrollbar-color: transparent transparent" in css


def test_defect_delete_requires_identity() -> None:
    response = client.post("/api/defects/BUG-0001/delete", json={})
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


def test_defect_delete_uses_authenticated_human(monkeypatch) -> None:
    captured: dict[str, tuple[str, ...]] = {}

    def fake_run(*args: str) -> tuple[bool, str]:
        captured["args"] = args
        return True, "ok"

    monkeypatch.setattr("app.main.store.run_cli", fake_run)
    response = client.post(
        "/api/defects/BUG-0001/delete",
        headers=PLATFORM_HEADERS,
        json={"reason": "误建"},
    )
    assert response.status_code == 200
    args = captured["args"]
    assert args[0] == "defect-delete"
    assert args[args.index("--actor") + 1] == "human:10000001"
    assert args[args.index("--reason") + 1] == "误建"


def test_actor_ui_is_readonly_and_server_bound() -> None:
    index = client.get("/").text
    assert 'id="actor"' in index
    assert "readonly" in index
    assert "当前用户" in index

    module = client.get("/static/js/core/actor.js").text
    assert "localStorage" not in module
    assert 'api("/me")' in module
    assert "readOnly = true" in module


def test_me_requires_platform_identity() -> None:
    response = client.get("/api/me")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["actor"] is None
    assert data["source"] == "unauthenticated"
    assert data["locked"] is False
    assert data["writable"] is False


def test_me_binds_platform_login_user() -> None:
    response = client.get("/api/me", headers=PLATFORM_HEADERS)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["actor"] == "human:10000001"
    assert data["source"] == "platform"
    assert data["nickname"] == "呆滞的慢板"
    assert data["locked"] is True
    assert data["writable"] is True


def test_platform_headers_without_proxy_prefix_are_ignored() -> None:
    response = client.get(
        "/api/me",
        headers={
            "X-Platform-User-Id": "mallory",
            "X-Platform-User-Username": "mallory",
        },
    )
    data = response.json()["data"]
    assert data["actor"] is None
    assert data["source"] == "unauthenticated"


def test_write_rejects_unauthenticated_request() -> None:
    response = client.post(
        "/api/requirements/REQ-0001/transition",
        json={"to": "review", "actor": "human:mallory"},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


def test_write_actor_comes_from_platform_identity(monkeypatch) -> None:
    captured: dict[str, tuple[str, ...]] = {}

    def fake_run(*args: str) -> tuple[bool, str]:
        captured["args"] = args
        return True, "ok"

    monkeypatch.setattr("app.main.store.run_cli", fake_run)
    response = client.post(
        "/api/requirements/REQ-0001/transition",
        headers=PLATFORM_HEADERS,
        json={"to": "review", "actor": "human:mallory"},
    )
    assert response.status_code == 200
    args = captured["args"]
    assert args[args.index("--actor") + 1] == "human:10000001"


def test_defect_close_uses_platform_identity(monkeypatch) -> None:
    captured: dict[str, tuple[str, ...]] = {}

    def fake_run(*args: str) -> tuple[bool, str]:
        captured["args"] = args
        return True, "ok"

    monkeypatch.setattr("app.main.store.run_cli", fake_run)
    response = client.post(
        "/api/defects/BUG-0001/status",
        headers=PLATFORM_HEADERS,
        json={
            "status": "closed",
            "retest_by": "human:mallory",
            "retest_status": "passed",
        },
    )
    assert response.status_code == 200
    args = captured["args"]
    assert args[args.index("--retest-by") + 1] == "human:10000001"


def test_defect_detail_includes_context_and_next_actions() -> None:
    response = client.get("/api/defects/BUG-0001")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["defect"]["id"] == "BUG-0001"
    assert data["state"]["status"] == "open"
    assert data["state"]["label"] and data["state"]["next"]
    assert [item["to"] for item in data["actions"]] == ["triaged", "in_progress", "wontfix"]
    assert data["requirement"]["id"] == "REQ-0001"
    assert data["uat_case"] is None
    assert [event["type"] for event in data["events"]] == ["created"]
    assert data["flow"]["main_path"] == ["open", "triaged", "in_progress", "fixed", "closed"]


def test_defect_detail_rejects_bad_id_and_unknown_id() -> None:
    assert client.get("/api/defects/nope").status_code == 400
    assert client.get("/api/defects/BUG-9999").status_code == 404


def test_config_exposes_defect_flow() -> None:
    flow = client.get("/api/config").json()["data"]["defect_flow"]
    statuses = {item["status"] for item in flow["states"]}
    assert statuses == {"open", "triaged", "in_progress", "fixed", "closed", "reopened", "wontfix"}
    assert "retesting" not in statuses


def test_defect_status_rejects_deprecated_retesting() -> None:
    response = client.post(
        "/api/defects/BUG-0001/status",
        headers=PLATFORM_HEADERS,
        json={"status": "retesting"},
    )
    assert response.status_code == 422


def test_defect_walks_the_state_machine_through_the_real_cli() -> None:
    def post(**body: str) -> None:
        response = client.post("/api/defects/BUG-0002/status", headers=PLATFORM_HEADERS, json=body)
        assert response.status_code == 200, response.text

    post(status="in_progress")
    post(status="fixed", fix_commit="abc1234", root_cause="基址解析")
    # 关闭必须带验证结论：缺少时 CLI 拒绝，状态不变。
    blocked = client.post(
        "/api/defects/BUG-0002/status",
        headers=PLATFORM_HEADERS,
        json={"status": "closed", "retest_status": "passed"},
    )
    assert blocked.status_code == 400
    assert "验证结论" in blocked.json()["message"]
    assert client.get("/api/defects/BUG-0002").json()["data"]["defect"]["status"] == "fixed"

    post(status="closed", retest_status="passed", retest_comment="按步骤重测通过")
    data = client.get("/api/defects/BUG-0002").json()["data"]
    assert data["defect"]["status"] == "closed"
    assert data["defect"]["retest"]["by"] == "human:10000001"
    assert data["defect"]["retest"]["comment"] == "按步骤重测通过"
    assert data["actions"] == [
        {"from": "closed", "to": "reopened", "label": "重新打开", "role": "any", "requires": ["reason"]}
    ]


EXECUTE_NOT_REVIEWED = (
    "错误: EXECUTE 门禁未通过: 计划尚未评审通过（plan.status='review'）; "
    "REQ-0020: 缺少 human 计划评审（plan.review.status=approved）; "
    "缺少 human 需求批准（requirement.approval.decision=approved）; "
    "requirement.approval.requirement_sha256 与当前文档不一致; "
    "requirement.approval.plan_sha256 与当前文档不一致; "
    "requirement.approval.uat_plan_sha256 与当前文档不一致; "
    "plan.review.by 必须是 human:<name>"
)


def test_execute_gate_not_reviewed_is_explained() -> None:
    assert messages.friendly_gate_message(EXECUTE_NOT_REVIEWED) == (
        "还不能进入执行中：计划还没有通过评审。"
        "请先在「实施计划」页签点击「通过计划评审」，需求会自动进入执行。"
    )


def test_execute_gate_not_submitted_is_explained() -> None:
    raw = "错误: EXECUTE 门禁未通过: 计划尚未评审通过（plan.status='draft'）"
    assert messages.friendly_gate_message(raw) == (
        "还不能进入执行中：计划还没有提交评审。"
        "请先在「实施计划」页签点击「提交计划评审」，评审通过后需求会自动进入执行。"
    )


def test_execute_gate_docs_changed_after_submit() -> None:
    raw = (
        "错误: EXECUTE 门禁未通过: 计划尚未评审通过（plan.status='review'）; "
        "REQ-0020: plan.document.sha256 与当前 plan.md 不一致; "
        "缺少 human 计划评审（plan.review.status=approved）"
    )
    assert messages.friendly_gate_message(raw) == (
        "还不能进入执行中：文档在提交评审后被改动过。"
        "需要重新提交计划评审，之后才能进入执行。"
    )


def test_execute_gate_docs_changed_after_approval() -> None:
    raw = (
        "错误: EXECUTE 门禁未通过: REQ-0020: "
        "requirement.approval.requirement_sha256 与当前文档不一致; "
        "requirement.approval.plan_sha256 与当前文档不一致; "
        "requirement.approval.uat_plan_sha256 与当前文档不一致"
    )
    assert messages.friendly_gate_message(raw) == (
        "还不能进入执行中：文档在评审通过后被改动过。"
        "需要重新提交计划评审并再次评审，之后才能进入执行。"
    )


def test_execute_gate_incomplete_plan_and_uat() -> None:
    raw = (
        "错误: EXECUTE 门禁未通过: 任务 TASK-0042 缺少 files; 任务 TASK-0043 缺少 ac_ids; "
        "任务未覆盖 AC: AC-3, AC-4; 至少需要一个 must UAT 用例; UAT 未覆盖 AC: AC-3"
    )
    assert messages.friendly_gate_message(raw) == (
        "还不能进入执行中：实施计划还不完整。请补齐计划任务后重新提交计划评审。"
        "任务 TASK-0042 缺少文件清单。任务 TASK-0043 缺少关联的验收标准。"
        "任务没有覆盖验收标准 AC-3、AC-4。"
        "至少需要一条 must 用例。UAT 用例没有覆盖验收标准 AC-3。"
    )


def test_done_gate_failed_must_and_missing_signoff() -> None:
    raw = (
        "错误: DONE 门禁未通过: must UAT 未通过: UAT-0042, UAT-0043; "
        "缺少 human 验收签收; 未关闭 S1/S2 缺陷: BUG-0001"
    )
    assert messages.friendly_gate_message(raw) == (
        "还不能进入 DONE：还有 must 用例没有通过。"
        "请在「UAT / 验收」页签逐条记录结果，全部通过后再签收。"
        "未通过：UAT-0042、UAT-0043。未关闭：BUG-0001。"
    )


def test_done_gate_unfinished_tasks() -> None:
    raw = "错误: DONE 门禁未通过: 未完成任务: TASK-0042, TASK-0043; 缺少 human 验收签收"
    assert messages.friendly_gate_message(raw) == (
        "还不能进入 DONE：计划任务还没有全部完成。请先完成所有任务，再提交验收。"
        "未完成：TASK-0042、TASK-0043。"
    )


def test_non_gate_failure_is_left_alone() -> None:
    assert messages.friendly_gate_message("错误: 非法状态转换: draft -> in_progress") is None
    assert messages.friendly_gate_message("") is None


def test_transition_gate_failure_is_friendly(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.store.run_cli", lambda *args: (False, EXECUTE_NOT_REVIEWED)
    )
    response = client.post(
        "/api/requirements/REQ-0002/transition",
        headers=PLATFORM_HEADERS,
        json={"to": "in_progress"},
    )
    assert response.status_code == 400
    payload = response.json()
    assert payload["code"] == "devopsctl_error"
    assert payload["message"] == (
        "还不能进入执行中：计划还没有通过评审。"
        "请先在「实施计划」页签点击「通过计划评审」，需求会自动进入执行。"
    )
    assert payload["data"]["detail"] == EXECUTE_NOT_REVIEWED


def test_requirement_goes_from_review_to_execution_through_the_api() -> None:
    _cli(CODE_ROOT, DATA_ROOT, "req-new", "--title", "接口流转需求", "--slug", "api-flow",
         "--goal", "验证评审通过即进入执行", "--ac", "状态自动流转")
    _fill_plan_and_uat(next((DATA_ROOT / "requirements").glob("REQ-0003-*")))

    def post(path: str, **body: str) -> None:
        response = client.post(path, headers=PLATFORM_HEADERS, json=body)
        assert response.status_code == 200, response.text

    # 需求池里的需求不能直接提交计划。
    early = client.post("/api/requirements/REQ-0003/plan/submit", headers=PLATFORM_HEADERS, json={})
    assert early.status_code == 400
    assert "评审中" in early.json()["message"]

    post("/api/requirements/REQ-0003/transition", to="review")
    post("/api/requirements/REQ-0003/plan/submit")
    post("/api/requirements/REQ-0003/plan/review", decision="approved", comment="可以")

    data = client.get("/api/requirements/REQ-0003").json()["data"]
    assert data["requirement"]["status"] == "in_progress"
    assert data["plan"]["status"] == "active"
    assert data["requirement"]["approval"]["by"] == "human:10000001"


def test_transition_other_failure_keeps_raw_message(monkeypatch) -> None:
    raw = "错误: 非法状态转换: draft -> in_progress"
    monkeypatch.setattr("app.main.store.run_cli", lambda *args: (False, raw))
    response = client.post(
        "/api/requirements/REQ-0002/transition",
        headers=PLATFORM_HEADERS,
        json={"to": "in_progress"},
    )
    assert response.status_code == 400
    payload = response.json()
    assert payload["message"] == raw
    assert payload["data"] is None


def test_uat_reports_listing_and_reading() -> None:
    listing = client.get("/api/requirements/REQ-0002/uat-reports")
    assert listing.status_code == 200
    runs = listing.json()["data"]
    assert runs, "REQ-0002 应至少有一次 uat-run 报告"
    names = [item["run"] for item in runs]
    assert names == sorted(names, reverse=True)

    newest = runs[0]
    assert newest["report_present"] is True
    assert "report.md" in newest["files"]
    assert newest["actor"] and newest["at"] and newest["result"]

    report = client.get(f"/api/requirements/REQ-0002/uat-reports/{newest['run']}/report.md")
    assert report.status_code == 200
    data = report.json()["data"]
    assert data["name"] == "report.md"
    assert data["content"].startswith("# UAT 自动执行报告")
    assert data["truncated"] is False

    logs = [name for name in newest["files"] if name.endswith(".log")]
    assert logs
    log = client.get(f"/api/requirements/REQ-0002/uat-reports/{newest['run']}/{logs[0]}")
    assert log.status_code == 200
    assert log.json()["data"]["content"].startswith("$ ")

    # 每次运行除索引外，还为每条用例生成一份报告。
    case_files = [
        name for name in newest["files"] if name.startswith("UAT-") and name.endswith(".md")
    ]
    assert case_files, "最新一次运行应包含逐条报告"
    case_report = client.get(
        f"/api/requirements/REQ-0002/uat-reports/{newest['run']}/{case_files[0]}"
    )
    assert case_report.status_code == 200
    assert case_report.json()["data"]["content"].startswith(f"# {case_files[0][:-3]} ")


def test_uat_report_file_rejects_bad_names() -> None:
    for run, name in (
        ("20260101T000000+0800", "report.mdx"),
        ("20260101T000000+0800", "secret.txt"),
        ("20260101T000000+0800", "UAT-12-1.log"),
        ("not-a-run", "report.md"),
    ):
        response = client.get(f"/api/requirements/REQ-0001/uat-reports/{run}/{name}")
        assert response.status_code == 400, (run, name)
        assert response.json()["code"] == "bad_id"

    # 路径穿越：要么在到达路由前被规范化掉（404），要么被路由参数校验拒绝（400）。
    for path in (
        "/api/requirements/REQ-0001/uat-reports/../report.md",
        "/api/requirements/REQ-0001/uat-reports/20260101T000000+0800/%2E%2E%2Frequirement.yaml",
    ):
        assert client.get(path).status_code in (400, 404), path

    missing = client.get(
        "/api/requirements/REQ-0001/uat-reports/20260101T000000+0800/report.md"
    )
    assert missing.status_code == 404
    assert client.get("/api/requirements/REQ-9999/uat-reports").status_code == 404


def test_uat_result_endpoint_cannot_record_executed() -> None:
    response = client.post(
        "/api/requirements/REQ-0002/uat/UAT-0042/result",
        headers=PLATFORM_HEADERS,
        json={"status": "executed"},
    )
    assert response.status_code == 422


def test_console_fixed_columns_and_uat_report_viewer_assets() -> None:
    css = client.get("/static/style.css").text
    assert "table-layout: fixed" in css
    for selector in (
        ".col-id",
        ".col-status",
        ".col-ac",
        ".col-time",
        ".col-act-wide",
        ".log-view",
        ".chip-stack",
        ".modal-card",
    ):
        assert selector in css, selector

    detail = client.get("/static/js/views/requirement-detail.js").text
    for marker in (
        'class="fixed mobile-cards"',
        "col-id",
        "uat-confirm",
        "open-report",
        "open-log",
        "uat-report-modal",
        "chip-stack",
        "uat-reports",
    ):
        assert marker in detail, marker
    # 报告在弹窗里查看：不再平铺在面板底部。
    assert "uat-report-viewer" not in detail
    assert "modal-backdrop" in detail
    assert "Escape" in detail
    # executed 只能由 uat-run 写入，不出现在手工下拉里。
    assert '["not_run", "passed", "failed", "blocked"]' in detail

    for path in ("/static/js/views/requirements.js", "/static/js/views/defects.js"):
        page = client.get(path).text
        assert 'class="fixed mobile-cards"' in page
        assert "data-label=" in page
    assert '"executed"' in client.get("/static/js/core/ui.js").text


def test_console_has_mobile_layout() -> None:
    css = client.get("/static/style.css").text
    for marker in (
        "@media (max-width: 760px)",
        "@media (pointer: coarse)",
        "table.mobile-cards",
        "data-label",
        "env(safe-area-inset-bottom)",
        "scroll-snap-type: x proximity",
        "board-hint",
        "body.drawer-open .drawer",
        ".column:not(.mobile-open) > .cards",
        "column.mobile-open > header",
    ):
        assert marker in css, marker

    index = client.get("/").text
    for marker in ("viewport-fit=cover", "theme-color", "mobile-bar", "menu-toggle", "drawer", "data-health"):
        assert marker in index, marker
    assert client.get("/").headers["cache-control"] == "no-cache"
    assert client.get("/static/style.css").headers["cache-control"] == "no-cache"

    board = client.get("/static/js/views/board.js").text
    for marker in ("board-hint", "mobile-open", "aria-expanded", "scrollIntoView"):
        assert marker in board, marker


def test_defect_pages_use_the_modal_and_the_detail_route() -> None:
    app_js = client.get("/static/js/app.js").text
    assert '"/defects/:id"' in app_js

    defects = client.get("/static/js/views/defects.js").text
    # 新建收进弹窗；列表不再有「全部状态」下拉，流转只在详情页做。
    assert "defect-create-modal" in defects
    assert "defect-status-" not in defects

    detail = client.get("/static/js/views/defect-detail.js").text
    assert "下一步" in detail
    assert "defect-action-modal" in detail

    css = client.get("/static/style.css").text
    # 没有 type 的 input 也是深色底；原生控件跟随暗色主题。
    assert 'input:where(:not([type="checkbox"]):not([type="radio"]))' in css
    assert "color-scheme: dark" in css
