"""Self-tests for the devops-flow CLI. Stdlib unittest only.

Every test runs against a throwaway code repository and data root in a temp
directory; nothing here reads or writes a real project's data.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
CLI = SKILL_DIR / "scripts" / "devopsctl.py"
SPEC = importlib.util.spec_from_file_location("devopsctl", CLI)
assert SPEC and SPEC.loader
devopsctl = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = devopsctl
SPEC.loader.exec_module(devopsctl)

ROOT_ENV = ("DEVOPS_CODE_ROOT", "DEVOPS_DATA_ROOT")


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="test",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="test",
        GIT_COMMITTER_EMAIL="test@example.invalid",
    )
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env=env, text=True, capture_output=True, check=check
    )


class SandboxCase(unittest.TestCase):
    """A temp code repository wired to a temp data root through the environment."""

    project = "demo"
    data_git = True

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.code = self.root / "code"
        self.code.mkdir()
        self.data = self.root / "data"
        git(self.code, "init", "-q")
        self._saved = {key: os.environ.get(key) for key in ROOT_ENV}
        self.addCleanup(self._restore_env)
        os.environ["DEVOPS_CODE_ROOT"] = str(self.code)
        os.environ["DEVOPS_DATA_ROOT"] = str(self.data)
        devopsctl.reset_roots()
        args = ["init", "--project", self.project, "--data-root", str(self.data), "--no-hooks"]
        if not self.data_git:
            args.append("--no-git")
        code, _out, err = self.cli(*args)
        self.assertEqual(0, code, err)

    def _restore_env(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        devopsctl.reset_roots()

    def cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = devopsctl.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str) -> str:
        code, out, err = self.cli(*args)
        self.assertEqual(0, code, f"{args}: {err or out}")
        return out

    def set_config(self, **sections: object) -> None:
        """Merge top-level sections into the project config in the data root."""
        path = self.data / "config.yaml"
        config = devopsctl.load_yaml(path)
        for key, value in sections.items():
            current = config.get(key)
            if isinstance(value, dict) and isinstance(current, dict):
                config[key] = {**current, **value}
            else:
                config[key] = value
        devopsctl.write_yaml(path, config)

    def new_requirement(self, slug: str = "first", title: str = "第一个需求") -> str:
        out = self.ok(
            "req-new",
            "--title",
            title,
            "--slug",
            slug,
            "--goal",
            "验证流程",
            "--ac",
            "流程可以走通",
        )
        return out.split()[1].rstrip(":")

    def req_dir(self, rid: str = "REQ-0001") -> Path:
        matches = sorted((self.data / "requirements").glob(f"{rid}-*"))
        self.assertEqual(1, len(matches), matches)
        return matches[0]

    def data_log(self) -> list[str]:
        done = git(self.data, "log", "--format=%s")
        return done.stdout.splitlines()


# ------------------------------------------------------------------- bootstrap
class InitAndRootsTests(SandboxCase):
    def test_init_creates_data_root_repo_and_pointer(self) -> None:
        for name in ("requirements", "defects", "adr", "releases", "risks", "meta/archive"):
            self.assertTrue((self.data / name).is_dir(), name)
        self.assertTrue((self.data / ".git").exists())
        self.assertTrue((self.data / "README.md").is_file())
        self.assertEqual("demo", devopsctl.load_yaml(self.data / "config.yaml")["project"])
        pointer = git(self.code, "config", "--get", "devops.dataRoot").stdout.strip()
        self.assertEqual(str(self.data), pointer)
        self.assertEqual(["devopsctl init demo"], self.data_log())

    def test_where_reports_roots(self) -> None:
        info = json.loads(self.ok("where", "--json"))
        self.assertEqual(str(self.code), info["code_root"])
        self.assertEqual(str(self.data), info["data_root"])
        self.assertEqual("demo", info["project"])
        self.assertTrue(info["data_repo"])
        self.assertFalse(info["data_repo_dirty"])
        self.assertEqual("missing", info["hooks"]["commit-msg"])

    def test_data_root_falls_back_to_git_config(self) -> None:
        os.environ.pop("DEVOPS_DATA_ROOT")
        devopsctl.reset_roots()
        roots = devopsctl.resolve_roots()
        self.assertEqual(self.data, roots.data)
        self.assertEqual("git-config", roots.data_source)

    def test_unconfigured_data_root_is_actionable(self) -> None:
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q")
        os.environ["DEVOPS_CODE_ROOT"] = str(other)
        os.environ.pop("DEVOPS_DATA_ROOT")
        devopsctl.reset_roots()
        with self.assertRaises(devopsctl.DevopsError) as caught:
            devopsctl.resolve_roots()
        self.assertIn("devopsctl init", str(caught.exception))

    def test_init_refuses_data_root_inside_code_repo(self) -> None:
        code, _out, err = self.cli(
            "init", "--project", "x", "--data-root", str(self.code / "sub"), "--no-hooks"
        )
        self.assertEqual(1, code)
        self.assertIn("代码仓库内", err)

    def test_init_refuses_non_empty_data_root(self) -> None:
        code, _out, err = self.cli(
            "init", "--project", "other", "--data-root", str(self.data), "--no-hooks"
        )
        self.assertEqual(1, code)
        self.assertIn("非空", err)

    def test_init_with_force_keeps_existing_config(self) -> None:
        self.set_config(project="kept")
        code, _out, err = self.cli(
            "init", "--project", "other", "--data-root", str(self.data),
            "--no-hooks", "--force",
        )
        self.assertEqual(0, code, err)
        self.assertEqual("kept", devopsctl.load_yaml(self.data / "config.yaml")["project"])

    def test_writes_are_committed_to_the_data_repo(self) -> None:
        self.new_requirement()
        self.assertEqual("devopsctl req-new REQ-0001", self.data_log()[0])
        self.ok(
            "defect-new", "--title", "缺陷", "--requirement", "REQ-0001",
            "--severity", "S3", "--step", "点击", "--expected", "可用", "--actual", "无响应",
        )
        self.assertEqual("devopsctl defect-new BUG-0001", self.data_log()[0])
        self.assertFalse(git(self.data, "status", "--porcelain").stdout.strip())

    def test_auto_commit_can_be_turned_off(self) -> None:
        self.set_config(data_repo={"auto_commit": False})
        before = len(self.data_log())
        self.new_requirement()
        self.assertEqual(before, len(self.data_log()))
        self.assertTrue(git(self.data, "status", "--porcelain").stdout.strip())

    def test_lock_run_holds_the_data_lock(self) -> None:
        self.assertEqual(0, self.cli("lock-run", "--", "true")[0])
        code, _out, err = self.cli("lock-run")
        self.assertEqual(1, code)
        self.assertIn("lock-run", err)

    def test_stamp_is_stable(self) -> None:
        stamp = devopsctl.service_stamp()
        self.assertRegex(stamp, r"^[0-9a-f]{64}$")
        self.assertEqual(stamp, devopsctl.service_stamp())
        self.assertEqual(stamp, self.ok("stamp").strip())


# -------------------------------------------------------------- commit message
class CommitMessageTests(SandboxCase):
    def setUp(self) -> None:
        super().setUp()
        self.set_config(
            paths={"meta": [".claude/", "README.md"], "business": ["src/", "docs/"]},
            commit={"scopes": ["api", "web", "docs"]},
        )
        self.new_requirement()
        self.repo = devopsctl.load_repo()

    def errors(self, text: str, staged: list[str] | None = None) -> list[str]:
        errors, _warnings = devopsctl.validate_commit_message(
            text, self.repo, staged_paths=staged
        )
        return errors

    def test_meta_ref_allowed_for_meta_paths(self) -> None:
        text = "feat(api): update console\n\nRefs: META\n"
        self.assertEqual([], self.errors(text, [".claude/skills/x/SKILL.md"]))

    def test_meta_ref_rejected_for_business_paths(self) -> None:
        text = "feat(api): update console\n\nRefs: META\n"
        errors = self.errors(text, ["src/app/service.py"])
        self.assertTrue(any("META" in error for error in errors))
        self.assertTrue(any("REQ-xxxx" in error for error in errors))

    def test_meta_ref_rejected_when_mixed_with_business_paths(self) -> None:
        text = "feat(api): update console\n\nRefs: META, REQ-0001\n"
        errors = self.errors(text, [".claude/skills/x/SKILL.md", "src/app.py"])
        self.assertTrue(any("分开提交" in error for error in errors))

    def test_business_paths_accept_req_ref(self) -> None:
        text = "chore(api): migrate status\n\nRefs: REQ-0001\n"
        self.assertEqual([], self.errors(text, ["src/app.py"]))

    def test_meta_paths_require_meta_ref(self) -> None:
        text = "feat(api): update console\n\nRefs: REQ-0001\n"
        errors = self.errors(text, ["README.md"])
        self.assertTrue(any("Refs: META" in error for error in errors))

    def test_meta_paths_reject_business_ref(self) -> None:
        text = "feat(api): update console\n\nRefs: META, REQ-0001\n"
        errors = self.errors(text, ["README.md"])
        self.assertTrue(any("不要引用业务" in error for error in errors))

    def test_commit_message_requires_refs(self) -> None:
        errors = self.errors("feat(api): add validation cli\n\nWhy: meta engineering.\n")
        self.assertTrue(any("Refs" in error for error in errors))

    def test_commit_message_rejects_unknown_type(self) -> None:
        errors = self.errors("nope(api): add validation cli\n\nRefs: META\n")
        self.assertTrue(any("提交类型" in error for error in errors))

    def test_commit_message_rejects_unknown_scope(self) -> None:
        errors = self.errors("feat(billing): add validation cli\n\nRefs: META\n")
        self.assertTrue(any("scope" in error for error in errors))

    def test_commit_message_rejects_unknown_ref(self) -> None:
        errors = self.errors("feat(api): add validation cli\n\nRefs: REQ-9999\n")
        self.assertTrue(any("REQ-9999" in error for error in errors))

    def test_unclassified_paths_warn(self) -> None:
        _errors, warnings = devopsctl.validate_commit_message(
            "feat(api): x\n\nRefs: REQ-0001\n", self.repo, staged_paths=["ops/deploy.yaml"]
        )
        self.assertTrue(any("ops/deploy.yaml" in warning for warning in warnings))

    def test_meta_ref_is_configurable(self) -> None:
        self.set_config(commit={"meta_ref": "TOOLING"})
        self.assertEqual([], self.errors("feat(api): x\n\nRefs: TOOLING\n", ["README.md"]))
        self.assertTrue(self.errors("feat(api): x\n\nRefs: META\n", ["README.md"]))

    def test_scopes_are_unrestricted_when_not_configured(self) -> None:
        self.set_config(commit={"scopes": []})
        self.assertEqual([], self.errors("feat(billing): x\n\nRefs: META\n", ["README.md"]))


# -------------------------------------------------------------------- validator
def _requirement(**overrides: object) -> dict[str, object]:
    req: dict[str, object] = {
        "schema_version": 1,
        "id": "REQ-9000",
        "title": "工具迭代",
        "slug": "tooling-console",
        "type": "feature",
        "status": "draft",
        "priority": "P1",
        "owner": "user",
        "created_at": "2026-12-12T00:00:00+08:00",
        "updated_at": "2026-12-12T00:00:00+08:00",
        "revision": 1,
        "goal": "不应进入需求管理",
        "acceptance_criteria": [{"id": "AC-1", "given": "g", "when": "w", "then": "t"}],
        "scope": {"modules": []},
    }
    req.update(overrides)
    return req


class ValidatorTests(SandboxCase):
    def _validate_requirement(self, req: dict[str, object]) -> devopsctl.Validator:
        repo = devopsctl.Repo()
        repo.requirements[str(req["id"])] = (
            self.data / "requirements" / str(req["id"]) / "requirement.yaml",
            req,
        )
        validator = devopsctl.Validator(repo)
        validator.run()
        return validator

    def test_new_requirement_validates(self) -> None:
        self.new_requirement()
        self.ok("check", "--strict")

    def test_meta_boundary_rejects_forbidden_module(self) -> None:
        self.set_config(meta={"forbidden_requirement_modules": ["tooling"]})
        validator = self._validate_requirement(_requirement(scope={"modules": ["tooling"]}))
        self.assertTrue(any("元工程" in error for error in validator.errors))

    def test_meta_boundary_rejects_forbidden_slug_and_epic(self) -> None:
        self.set_config(
            meta={
                "forbidden_slug_prefixes": ["tooling-"],
                "forbidden_epic_prefixes": ["EPIC-9-tooling"],
            }
        )
        self.assertTrue(self._validate_requirement(_requirement(slug="tooling-x")).errors)
        self.assertTrue(
            self._validate_requirement(_requirement(epic="EPIC-9-tooling-a")).errors
        )
        self.assertEqual(
            [], self._validate_requirement(_requirement(slug="billing-export")).errors
        )

    def test_meta_boundary_is_open_by_default(self) -> None:
        validator = self._validate_requirement(
            _requirement(slug="tooling-x", scope={"modules": ["tooling"]})
        )
        self.assertEqual([], validator.errors)

    def test_secret_scan_flags_plaintext_and_allows_placeholders(self) -> None:
        target = self.data / "requirements" / "REQ-9000-x"
        target.mkdir(parents=True)
        (target / "notes.yaml").write_text("password: hunter2\n", encoding="utf-8")
        repo = devopsctl.load_repo()
        validator = devopsctl.Validator(repo)
        validator.run()
        self.assertTrue(any("疑似明文密钥" in error for error in validator.errors))

        (target / "notes.yaml").write_text("password: ${DB_PASSWORD}\n", encoding="utf-8")
        validator = devopsctl.Validator(devopsctl.load_repo())
        validator.run()
        self.assertEqual([], validator.errors)

    def test_archived_ids_remain_reserved(self) -> None:
        archive = self.data / "meta" / "archive" / "REQ-0001-old"
        (archive / "events").mkdir(parents=True)
        devopsctl.write_yaml(
            archive / "events" / "20261212T100000+0800-EVT-000001.yaml",
            {"schema_version": 1, "id": "EVT-000001", "entity": "REQ-0001"},
        )
        self.assertEqual({"REQ-0001"}, devopsctl.archived_requirement_ids())
        self.assertEqual({"EVT-000001"}, devopsctl.archived_event_ids())
        self.assertEqual("REQ-0002", self.new_requirement())

    def test_next_id(self) -> None:
        self.assertEqual("REQ-0002", devopsctl.next_id({"REQ-0001"}, "REQ", 4))
        self.assertEqual("EVT-000001", devopsctl.next_id(set(), "EVT", 6))

    def test_is_iso(self) -> None:
        self.assertTrue(devopsctl.is_iso("2026-12-12T10:00:00+08:00"))
        self.assertFalse(devopsctl.is_iso("2026-12-12"))

    def test_state_machine(self) -> None:
        self.assertEqual({"review", "abandoned"}, devopsctl.REQ_TRANSITIONS["draft"])
        self.assertIn("acceptance", devopsctl.REQ_TRANSITIONS["in_progress"])
        self.assertEqual({"in_progress"}, devopsctl.REQ_TRANSITIONS["done"])
        for retired in ("ready", "blocked", "cancelled", "accepted", "released"):
            self.assertNotIn(retired, devopsctl.REQ_STATUSES)
        self.assertEqual(set(devopsctl.REQ_STATUSES), set(devopsctl.REQ_TRANSITIONS))
        self.assertIn("review", devopsctl.PLAN_STATUSES)

    def test_document_hash_normalizes_line_endings(self) -> None:
        self.assertEqual(
            devopsctl.text_sha256("a\r\nb  \r\n"),
            devopsctl.text_sha256("a\nb\n"),
        )

    def test_plan_submit_gate_requires_docs_tasks_uat(self) -> None:
        req = {"acceptance_criteria": [{"id": "AC-1", "given": "g", "when": "w", "then": "t"}]}
        errors, _doc_state = devopsctl._plan_submit_errors(
            self.data, req, {"tasks": []}, {"cases": []}
        )
        joined = "; ".join(errors)
        self.assertIn("requirement.md", joined)
        self.assertIn("plan.md", joined)
        self.assertIn("计划没有任务", joined)
        self.assertIn("UAT", joined)

    def test_plan_submit_gate_accepts_complete_documents(self) -> None:
        req_dir = self.data / "requirements" / "REQ-9000-doc"
        req_dir.mkdir(parents=True)
        (req_dir / "requirement.md").write_text(
            "# R\n\n## 背景\nx\n\n## 目标\ny\n\n## 范围\nz\n", encoding="utf-8"
        )
        (req_dir / "plan.md").write_text(
            "# P\n\n## 方案\nx\n\n## 任务\ny\n\n## 测试\nz\n\n## 风险\nw\n", encoding="utf-8"
        )
        req = {"acceptance_criteria": [{"id": "AC-1", "given": "g", "when": "w", "then": "t"}]}
        plan = {
            "tasks": [
                {
                    "id": "TASK-9001",
                    "title": "t",
                    "status": "todo",
                    "files": ["f"],
                    "acceptance": ["a"],
                    "ac_ids": ["AC-1"],
                }
            ]
        }
        uat = {
            "cases": [
                {
                    "id": "UAT-9001",
                    "priority": "must",
                    "ac_ids": ["AC-1"],
                    "title": "t",
                    "precondition": "p",
                    "steps": ["s"],
                    "expected": "e",
                }
            ]
        }
        errors, doc_state = devopsctl._plan_submit_errors(req_dir, req, plan, uat)
        self.assertEqual([], errors)
        self.assertTrue(doc_state["plan_sha256"])


# ------------------------------------------------------------------- auto UAT
def _uat_case(case_id: str, **overrides: object) -> dict[str, object]:
    case: dict[str, object] = {
        "id": case_id,
        "priority": "must",
        "ac_ids": ["AC-1"],
        "title": f"case {case_id}",
        "precondition": "p",
        "steps": ["s"],
        "expected": "e",
        "actual": None,
        "status": "not_run",
        "defect_ids": [],
        "evidence": [],
        "tested_by": None,
        "tested_at": None,
    }
    case.update(overrides)
    return case


class UatAutoRunTests(SandboxCase):
    """auto UAT：机械执行、报告与证据，以及 human 用例不受影响。"""

    def setUp(self) -> None:
        super().setUp()
        self.req_dir = self.data / "requirements" / "REQ-9001-auto-uat"
        self.req_dir.mkdir(parents=True)
        devopsctl.write_yaml(
            self.req_dir / "requirement.yaml",
            {
                "schema_version": 1,
                "id": "REQ-9001",
                "title": "t",
                "slug": "auto-uat",
                "type": "chore",
                "status": "acceptance",
                "priority": "P1",
                "owner": "user",
                "created_at": "2026-12-15T00:00:00+08:00",
                "updated_at": "2026-12-15T00:00:00+08:00",
                "revision": 1,
                "goal": "g",
                "acceptance_criteria": [
                    {"id": "AC-1", "given": "g", "when": "w", "then": "t"}
                ],
                "scope": {"modules": []},
            },
        )
        devopsctl.write_yaml(
            self.req_dir / "plan.yaml",
            {"schema_version": 1, "requirement_id": "REQ-9001", "status": "completed", "tasks": []},
        )
        devopsctl.write_yaml(
            self.req_dir / "uat.yaml",
            {
                "schema_version": 1,
                "requirement_id": "REQ-9001",
                "status": "not_started",
                "cases": [
                    _uat_case(
                        "UAT-9001",
                        mode="auto",
                        checks=[
                            {"run": "echo hello", "expect_stdout_contains": ["hello"]},
                            {"run": "exit 0"},
                        ],
                    ),
                    _uat_case("UAT-9002", mode="auto", checks=[{"run": "echo bad; exit 3"}]),
                    _uat_case("UAT-9003"),
                ],
                "signoff": {
                    "required": True,
                    "by": None,
                    "at": None,
                    "decision": None,
                    "comment": None,
                },
            },
        )

    def _run(self, *extra: str) -> tuple[int, str]:
        code, out, _err = self.cli(
            "uat-run", "--requirement", "REQ-9001", "--actor", "agent:claude", *extra
        )
        return code, out

    def _case(self, case_id: str) -> dict[str, object]:
        uat = devopsctl.load_yaml(self.req_dir / "uat.yaml")
        return next(c for c in uat["cases"] if c["id"] == case_id)

    def test_passing_auto_case_is_executed_and_awaits_confirmation(self) -> None:
        code, _out = self._run("--case", "UAT-9001")

        self.assertEqual(0, code)
        case = self._case("UAT-9001")
        self.assertEqual("executed", case["status"])
        self.assertEqual("agent:claude", case["tested_by"])
        self.assertEqual("in_progress", devopsctl.load_yaml(self.req_dir / "uat.yaml")["status"])
        self.assertIn("2/2", str(case["actual"]))
        report = self.req_dir / str(case["report"])
        self.assertTrue(report.is_file())
        self.assertIn("UAT-9001", report.read_text(encoding="utf-8"))
        self.assertIn("hello", report.read_text(encoding="utf-8"))
        self.assertTrue((report.parent / "UAT-9001-01.log").is_file())
        # 每条用例有自己的报告；report.md 只是本次运行的索引。
        self.assertEqual(f"uat-reports/{report.parent.name}/UAT-9001.md", case["report"])
        self.assertTrue(any("UAT-9001.md" in item for item in case["evidence"]))
        self.assertTrue(any("check 01 exit=0" in item for item in case["evidence"]))
        summary = (report.parent / "report.md").read_text(encoding="utf-8")
        self.assertIn("[UAT-9001.md](UAT-9001.md)", summary)
        events = list((self.req_dir / "events").glob("*.yaml"))
        self.assertEqual(1, len(events))
        self.assertEqual("uat_result", devopsctl.load_yaml(events[0])["type"])

    def test_checks_see_both_roots(self) -> None:
        self.cli(
            "uat-result", "--requirement", "REQ-9001", "--case", "UAT-9002",
            "--status", "not_run", "--actor", "agent:claude",
        )
        uat = devopsctl.load_yaml(self.req_dir / "uat.yaml")
        case = next(c for c in uat["cases"] if c["id"] == "UAT-9001")
        case["checks"] = [{"run": 'echo "$DEVOPS_DATA_ROOT|$DEVOPS_CODE_ROOT"'}]
        devopsctl.write_yaml(self.req_dir / "uat.yaml", uat)

        code, _out = self._run("--case", "UAT-9001", "--force")

        self.assertEqual(0, code)
        log = next((self.req_dir / "uat-reports").rglob("UAT-9001-01.log")).read_text(
            encoding="utf-8"
        )
        self.assertIn(f"{self.data}|{self.code}", log)

    def test_failing_auto_case_is_recorded_as_failed(self) -> None:
        code, _out = self._run("--case", "UAT-9002")

        self.assertEqual(1, code)
        case = self._case("UAT-9002")
        self.assertEqual("failed", case["status"])
        self.assertIn("退出码 3", str(case["actual"]))
        self.assertEqual("failed", devopsctl.load_yaml(self.req_dir / "uat.yaml")["status"])

    def test_human_case_is_never_executed(self) -> None:
        code, out = self._run()

        self.assertEqual(1, code)  # UAT-9002 失败
        self.assertIn("UAT-9003", out)
        human = self._case("UAT-9003")
        self.assertEqual("not_run", human["status"])
        self.assertIsNone(human["tested_by"])
        self.assertNotIn("report", human)

    def test_executed_auto_case_is_skipped_unless_forced(self) -> None:
        self._run("--case", "UAT-9001")
        reports = list((self.req_dir / "uat-reports").iterdir())

        code, out = self._run("--case", "UAT-9001")

        self.assertEqual(0, code)
        self.assertIn("没有可执行的 auto 用例", out)
        self.assertEqual(reports, list((self.req_dir / "uat-reports").iterdir()))

        code, _out = self._run("--case", "UAT-9001", "--force")
        self.assertEqual(0, code)
        self.assertEqual(2, len(list((self.req_dir / "uat-reports").iterdir())))

    def test_human_passed_case_is_never_overwritten(self) -> None:
        uat = devopsctl.load_yaml(self.req_dir / "uat.yaml")
        case = next(c for c in uat["cases"] if c["id"] == "UAT-9001")
        case["status"] = "passed"
        case["tested_by"] = "human:tester"
        devopsctl.write_yaml(self.req_dir / "uat.yaml", uat)

        code, out = self._run("--case", "UAT-9001", "--force")

        self.assertEqual(0, code)
        self.assertIn("已由 human 标记 passed", out)
        self.assertEqual("passed", self._case("UAT-9001")["status"])
        self.assertEqual("human:tester", self._case("UAT-9001")["tested_by"])

    def test_run_requires_acceptance_status(self) -> None:
        requirement = devopsctl.load_yaml(self.req_dir / "requirement.yaml")
        requirement["status"] = "review"
        devopsctl.write_yaml(self.req_dir / "requirement.yaml", requirement)

        code, _out, err = self.cli("uat-run", "--requirement", "REQ-9001")

        self.assertEqual(1, code)
        self.assertIn("acceptance", err)
        self.assertEqual("not_run", self._case("UAT-9001")["status"])

    def _validate(self, case: dict[str, object]) -> devopsctl.Validator:
        repo = devopsctl.Repo()
        req_path = self.req_dir / "requirement.yaml"
        requirement = devopsctl.load_yaml(req_path)
        requirement["status"] = "draft"
        repo.requirements["REQ-9001"] = (req_path, requirement)
        uat = {
            "schema_version": 1,
            "requirement_id": "REQ-9001",
            "status": "not_started",
            "cases": [case],
            "signoff": {
                "required": True,
                "by": None,
                "at": None,
                "decision": None,
                "comment": None,
            },
        }
        repo.uats["REQ-9001"] = (self.req_dir / "uat.yaml", uat)
        validator = devopsctl.Validator(repo, strict=True)
        validator.run()
        return validator

    def test_validator_requires_checks_for_auto_cases(self) -> None:
        validator = self._validate(_uat_case("UAT-9001", mode="auto"))
        self.assertTrue(any("必须声明 checks" in error for error in validator.errors))

    def test_validator_rejects_checks_on_human_cases(self) -> None:
        validator = self._validate(_uat_case("UAT-9001", checks=[{"run": "true"}]))
        self.assertTrue(any("只有 auto 用例" in error for error in validator.errors))

    def test_validator_rejects_cwd_outside_repo(self) -> None:
        validator = self._validate(
            _uat_case("UAT-9001", mode="auto", checks=[{"run": "true", "cwd": "../.."}])
        )
        self.assertTrue(any("cwd" in error for error in validator.errors))

    def test_validator_requires_report_for_machine_recorded_auto_result(self) -> None:
        for status in ("executed", "failed"):
            rel = f"uat-reports/run-{status}/report.md"
            case = _uat_case(
                "UAT-9001",
                mode="auto",
                checks=[{"run": "true"}],
                status=status,
                tested_by="agent:claude",
                evidence=[rel],
                report=rel,
            )
            validator = self._validate(case)
            self.assertTrue(any("报告不存在" in error for error in validator.errors), status)

            report = self.req_dir / rel
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text("# report\n", encoding="utf-8")
            validator = self._validate(case)
            self.assertEqual([], validator.errors)
            self.assertEqual([], validator.warnings)

    def test_validator_rejects_executed_on_human_case(self) -> None:
        validator = self._validate(
            _uat_case("UAT-9001", status="executed", tested_by="agent:claude")
        )
        self.assertTrue(any("只适用于 auto 用例" in error for error in validator.errors))

    def test_validator_warns_when_auto_case_passed_by_agent(self) -> None:
        report = self.req_dir / "uat-reports" / "run" / "report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("# report\n", encoding="utf-8")
        validator = self._validate(
            _uat_case(
                "UAT-9001",
                mode="auto",
                checks=[{"run": "true"}],
                status="passed",
                tested_by="agent:claude",
                evidence=["uat-reports/run/report.md"],
                report="uat-reports/run/report.md",
            )
        )
        self.assertEqual([], validator.errors)
        self.assertTrue(any("tested_by" in warning for warning in validator.warnings))

    def test_manual_result_cannot_record_executed(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            devopsctl.main(
                [
                    "uat-result",
                    "--requirement",
                    "REQ-9001",
                    "--case",
                    "UAT-9001",
                    "--status",
                    "executed",
                ]
            )

    def test_validator_warns_when_human_case_passed_by_agent(self) -> None:
        validator = self._validate(
            _uat_case("UAT-9001", status="passed", tested_by="agent:claude")
        )
        self.assertTrue(any("tested_by" in warning for warning in validator.warnings))

    def test_legacy_case_hash_is_unchanged(self) -> None:
        legacy = _uat_case("UAT-9001")
        payload = devopsctl.uat_plan_payload({"cases": [legacy]})

        self.assertNotIn("mode", payload[0])
        self.assertNotIn("checks", payload[0])
        self.assertEqual(
            devopsctl.uat_plan_sha256({"cases": [legacy]}),
            devopsctl.uat_plan_sha256({"cases": [{**legacy, "status": "passed"}]}),
        )

    def test_auto_case_hash_freezes_checks(self) -> None:
        base = _uat_case("UAT-9001", mode="auto", checks=[{"run": "true"}])
        changed = _uat_case("UAT-9001", mode="auto", checks=[{"run": "false"}])
        executed = {**base, "status": "passed", "actual": "ok", "tested_by": "agent:claude"}

        self.assertNotEqual(
            devopsctl.uat_plan_sha256({"cases": [base]}),
            devopsctl.uat_plan_sha256({"cases": [changed]}),
        )
        self.assertEqual(
            devopsctl.uat_plan_sha256({"cases": [base]}),
            devopsctl.uat_plan_sha256({"cases": [executed]}),
        )


# -------------------------------------------------------------------- full flow
class FlowTests(SandboxCase):
    def _fill_plan(self) -> None:
        req_dir = self.req_dir()
        plan = devopsctl.load_yaml(req_dir / "plan.yaml")
        plan["approach"] = "按模板实现"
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
        devopsctl.write_yaml(req_dir / "plan.yaml", plan)
        uat = devopsctl.load_yaml(req_dir / "uat.yaml")
        uat["cases"] = [
            _uat_case(
                "UAT-0001",
                mode="auto",
                checks=[{"run": "echo ok", "expect_stdout_contains": ["ok"]}],
            )
        ]
        devopsctl.write_yaml(req_dir / "uat.yaml", uat)

    def _status(self, rid: str = "REQ-0001") -> str:
        return str(devopsctl.load_yaml(self.req_dir(rid) / "requirement.yaml")["status"])

    def _plan(self, rid: str = "REQ-0001") -> dict:
        return devopsctl.load_yaml(self.req_dir(rid) / "plan.yaml")

    def _approve(self, rid: str = "REQ-0001") -> None:
        self.ok("plan-submit", "--requirement", rid, "--actor", "agent:claude")
        self.ok(
            "plan-review", "--requirement", rid, "--decision", "approved",
            "--actor", "human:tester", "--comment", "可以",
        )

    def test_requirement_goes_from_draft_to_done(self) -> None:
        rid = self.new_requirement()
        self._fill_plan()

        # 需求池里的需求要先被挑选进评审中，才能提交计划。
        code, _out, err = self.cli("plan-submit", "--requirement", rid, "--actor", "agent:claude")
        self.assertEqual(1, code)
        self.assertIn("评审中", err)
        self.ok("transition", rid, "--to", "review", "--actor", "agent:claude")

        # Agent 不能自评计划、自签 UAT。
        self.ok("plan-submit", "--requirement", rid, "--actor", "agent:claude")
        code, _out, err = self.cli(
            "plan-review", "--requirement", rid, "--decision", "approved",
            "--actor", "agent:claude",
        )
        self.assertEqual(1, code)
        self.assertIn("human", err)

        # 评审通过即进入执行，不需要再点一次。
        self.ok(
            "plan-review", "--requirement", rid, "--decision", "approved",
            "--actor", "human:tester", "--comment", "可以",
        )
        self.assertEqual("in_progress", self._status(rid))
        self.assertEqual("active", self._plan(rid)["status"])
        self.ok(
            "task-set", "--requirement", rid, "--task", "TASK-0001",
            "--status", "done", "--actor", "agent:claude", "--evidence", "自测通过",
        )
        self.ok("transition", rid, "--to", "acceptance", "--actor", "agent:claude")
        self.ok("uat-run", "--requirement", rid, "--actor", "agent:claude")

        uat = devopsctl.load_yaml(self.req_dir() / "uat.yaml")
        self.assertEqual("executed", uat["cases"][0]["status"])
        code, _out, err = self.cli(
            "uat-result", "--requirement", rid, "--case", "UAT-0001",
            "--status", "passed", "--actor", "agent:claude",
        )
        self.assertEqual(1, code)
        self.assertIn("human", err)

        self.ok(
            "uat-result", "--requirement", rid, "--case", "UAT-0001",
            "--status", "passed", "--actor", "human:tester", "--actual", "通过",
        )
        self.ok("signoff", "--requirement", rid, "--decision", "accepted", "--actor", "human:tester")
        self.ok("transition", rid, "--to", "done", "--actor", "human:tester")
        self.ok("land", "--requirement", rid, "--commit", "abc1234", "--tag", "v0.1.0",
                "--actor", "human:tester")

        req = devopsctl.load_yaml(self.req_dir() / "requirement.yaml")
        self.assertEqual("done", req["status"])
        self.assertEqual("v0.1.0", req["landed"]["tag"])
        self.ok("check", "--strict")
        self.assertIn(f"devopsctl transition {rid}", self.data_log())
        events = [devopsctl.load_yaml(p) for p in sorted(self.req_dir().glob("events/*.yaml"))]
        self.assertEqual(
            {"created", "plan_submitted", "plan_reviewed", "status_changed",
             "task_status_changed", "uat_result", "signoff", "landed"},
            {str(event["type"]) for event in events},
        )

    def test_picking_a_requirement_needs_no_gate_and_no_human(self) -> None:
        rid = self.new_requirement()
        # 还没有计划、文档也不全：挑选进评审中不受门禁限制。
        self.ok("transition", rid, "--to", "review", "--actor", "agent:claude")
        self.assertEqual("review", self._status(rid))
        code, _out, err = self.cli("plan-submit", "--requirement", rid, "--actor", "agent:claude")
        self.assertEqual(1, code)
        self.assertIn("计划提交门禁未通过", err)
        self.ok("check")

    def test_start_needs_an_approved_plan(self) -> None:
        rid = self.new_requirement()
        self._fill_plan()
        self.ok("transition", rid, "--to", "review")

        code, _out, err = self.cli("transition", rid, "--to", "in_progress")
        self.assertEqual(1, code)
        self.assertIn("EXECUTE 门禁未通过", err)
        self.ok("plan-submit", "--requirement", rid)
        code, _out, err = self.cli("transition", rid, "--to", "in_progress")
        self.assertEqual(1, code)
        self.assertIn("EXECUTE 门禁未通过", err)
        self.assertEqual("review", self._status(rid))

        self.ok(
            "plan-review", "--requirement", rid, "--decision", "approved",
            "--actor", "human:tester",
        )
        self.assertEqual("in_progress", self._status(rid))
        self.ok("check")

    def test_agent_transitions_on_human_instruction(self) -> None:
        rid = self.new_requirement()
        self._fill_plan()
        self.ok("transition", rid, "--to", "review")
        self._approve(rid)
        self.ok(
            "task-set", "--requirement", rid, "--task", "TASK-0001",
            "--status", "done", "--evidence", "自测通过",
        )
        self.ok("transition", rid, "--to", "acceptance")
        self.ok(
            "uat-result", "--requirement", rid, "--case", "UAT-0001",
            "--status", "passed", "--actor", "human:tester", "--actual", "通过",
        )
        self.ok("signoff", "--requirement", rid, "--decision", "accepted", "--actor", "human:tester")

        # 签收之后，Agent 不带指示人不能进入 done；指示人必须是 human。
        code, _out, err = self.cli("transition", rid, "--to", "done", "--actor", "agent:claude")
        self.assertEqual(1, code)
        self.assertIn("--instructed-by", err)
        code, _out, err = self.cli(
            "transition", rid, "--to", "done", "--actor", "agent:claude",
            "--instructed-by", "agent:claude",
        )
        self.assertEqual(1, code)
        self.assertIn("human:<name>", err)
        self.ok(
            "transition", rid, "--to", "done", "--actor", "agent:claude",
            "--instructed-by", "human:tester",
        )
        self.assertEqual("done", self._status(rid))
        events = [devopsctl.load_yaml(p) for p in sorted(self.req_dir().glob("events/*.yaml"))]
        finished = [
            e for e in events if e["type"] == "status_changed" and e.get("to") == "done"
        ][-1]
        self.assertEqual("human:tester", finished["refs"]["instructed_by"])
        self.ok("check", "--strict")

    def test_send_back_to_review_clears_the_approval(self) -> None:
        rid = self.new_requirement()
        self._fill_plan()
        self.ok("transition", rid, "--to", "review")
        self._approve(rid)
        self.assertEqual("in_progress", self._status(rid))

        # 打回要有人工指示：Agent 不带 --instructed-by 被拒，带上即可。
        code, _out, err = self.cli("transition", rid, "--to", "review", "--actor", "agent:claude")
        self.assertEqual(1, code)
        self.assertIn("--instructed-by", err)

        self.ok(
            "transition", rid, "--to", "review", "--actor", "agent:claude",
            "--instructed-by", "human:tester",
        )
        self.assertEqual("review", self._status(rid))
        events = [devopsctl.load_yaml(p) for p in sorted(self.req_dir().glob("events/*.yaml"))]
        sent_back = [
            e for e in events if e["type"] == "status_changed" and e.get("to") == "review"
        ][-1]
        self.assertEqual("agent", sent_back["actor"]["type"])
        self.assertEqual("human:tester", sent_back["refs"]["instructed_by"])
        self.assertEqual("draft", self._plan(rid)["status"])
        self.assertIsNone(self._plan(rid)["review"])
        self.assertIsNone(
            devopsctl.load_yaml(self.req_dir() / "requirement.yaml")["approval"]
        )

        # 重新批准之前不能开始执行。
        code, _out, err = self.cli("transition", rid, "--to", "in_progress")
        self.assertEqual(1, code)
        self.assertIn("EXECUTE 门禁未通过", err)
        self._approve(rid)
        self.assertEqual("in_progress", self._status(rid))

    def test_plan_amendment_does_not_move_the_requirement(self) -> None:
        rid = self.new_requirement()
        self._fill_plan()
        self.ok("transition", rid, "--to", "review")
        self._approve(rid)
        # 执行期间修订计划：重新提交并批准，需求状态不变。
        self._approve(rid)
        self.assertEqual("in_progress", self._status(rid))
        self.assertEqual("approved", self._plan(rid)["status"])

    def test_abandoned_replaces_blocked_and_cancelled(self) -> None:
        rid = self.new_requirement()
        code, _out, err = self.cli("transition", rid, "--to", "abandoned", "--actor", "human:tester")
        self.assertEqual(1, code)
        self.assertIn("reason", err)
        self.ok("transition", rid, "--to", "abandoned", "--actor", "agent:claude", "--reason", "暂不做")
        req = devopsctl.load_yaml(self.req_dir() / "requirement.yaml")
        self.assertEqual("abandoned", req["status"])
        self.assertEqual("暂不做", req["abandoned_reason"])
        self.assertNotIn("blocked_reason", req)
        self.assertNotIn("cancelled_reason", req)
        self.ok("check")

        # 恢复要有人工指示：Agent 不带 --instructed-by 被拒，带上即可。
        for target in ("draft", "review", "in_progress"):
            code, _out, err = self.cli("transition", rid, "--to", target, "--actor", "agent:claude")
            self.assertEqual(1, code, target)
            self.assertIn("--instructed-by", err)
        self.ok(
            "transition", rid, "--to", "draft", "--actor", "agent:claude",
            "--instructed-by", "human:tester",
        )
        self.assertEqual("draft", self._status(rid))

    def test_migrate_status_maps_retired_statuses(self) -> None:
        first = self.new_requirement(slug="first", title="第一个需求")
        second = self.new_requirement(slug="second", title="第二个需求")
        third = self.new_requirement(slug="third", title="第三个需求")
        self._fill_plan()

        def rewrite(rid: str, **fields: object) -> None:
            path = self.req_dir(rid) / "requirement.yaml"
            req = devopsctl.load_yaml(path)
            req.update(fields)
            devopsctl.write_yaml(path, req)

        rewrite(first, status="ready", blocked_reason="等外部账号")
        plan_path = self.req_dir(first) / "plan.yaml"
        plan = devopsctl.load_yaml(plan_path)
        plan["status"] = "active"
        devopsctl.write_yaml(plan_path, plan)
        rewrite(second, status="cancelled", cancelled_reason="并入其他需求")
        rewrite(third, status="draft", blocked_reason="过期的阻塞说明")

        out = self.ok("migrate-status")
        self.assertIn("dry-run", out)
        self.assertEqual("ready", self._status(first))
        self.assertEqual("cancelled", self._status(second))

        self.ok("migrate-status", "--apply")
        self.assertEqual("in_progress", self._status(first))
        self.assertEqual("abandoned", self._status(second))
        self.assertEqual("draft", self._status(third))
        for rid in (first, second, third):
            req = devopsctl.load_yaml(self.req_dir(rid) / "requirement.yaml")
            self.assertNotIn("blocked_reason", req)
            self.assertNotIn("cancelled_reason", req)
        self.assertEqual(
            "并入其他需求",
            devopsctl.load_yaml(self.req_dir(second) / "requirement.yaml")["abandoned_reason"],
        )
        migrated = {
            event["entity"]: (event["from"], event["to"])
            for path in self.data.glob("requirements/*/events/*.yaml")
            for event in [devopsctl.load_yaml(path)]
            if event["type"] == "status_migrated"
        }
        self.assertEqual(
            {"REQ-0001": ("ready", "in_progress"), "REQ-0002": ("cancelled", "abandoned")},
            migrated,
        )

    # ------------------------------------------------------------------ defects
    def new_defect(self, rid: str = "REQ-0001") -> str:
        self.ok(
            "defect-new", "--title", "按钮失效", "--requirement", rid,
            "--severity", "S2", "--step", "点击", "--expected", "可用", "--actual", "无响应",
        )
        return "BUG-0001"

    def defect(self, did: str = "BUG-0001") -> dict:
        return devopsctl.load_yaml(self.data / "defects" / f"{did}.yaml")

    def fix_defect(self, did: str = "BUG-0001") -> None:
        self.ok("defect-set", "--id", did, "--status", "in_progress")
        self.ok("defect-set", "--id", did, "--status", "fixed", "--fix-commit", "abc1234")

    def test_defect_blocks_acceptance_until_closed(self) -> None:
        rid = self.new_requirement()
        self.new_defect(rid)
        code, _out, err = self.cli("signoff", "--requirement", rid, "--decision", "accepted",
                                   "--actor", "human:tester")
        self.assertEqual(1, code)
        self.assertIn("BUG-0001", err)

        self.fix_defect()
        # An agent cannot close a defect, not even by naming a human as the tester.
        code, _out, err = self.cli(
            "defect-set", "--id", "BUG-0001", "--status", "closed",
            "--retest-status", "passed", "--retest-comment", "重测通过",
            "--retest-by", "human:tester",
        )
        self.assertEqual(1, code)
        self.assertIn("human", err)
        self.assertEqual("fixed", self.defect()["status"])

        self.ok(
            "defect-set", "--id", "BUG-0001", "--status", "closed",
            "--retest-status", "passed", "--retest-comment", "重测通过",
            "--actor", "human:tester",
        )
        defect = self.defect()
        self.assertEqual("closed", defect["status"])
        self.assertEqual("passed", defect["retest"]["status"])
        self.assertEqual("human:tester", defect["retest"]["by"])
        self.assertEqual("重测通过", defect["retest"]["comment"])
        self.ok("check", "--strict")

    def test_defect_fixed_requires_fix_commit(self) -> None:
        self.new_requirement()
        self.new_defect()
        self.ok("defect-set", "--id", "BUG-0001", "--status", "in_progress")
        code, _out, err = self.cli("defect-set", "--id", "BUG-0001", "--status", "fixed")
        self.assertEqual(1, code)
        self.assertIn("fix-commit", err)
        self.assertEqual("in_progress", self.defect()["status"])
        self.ok("defect-set", "--id", "BUG-0001", "--status", "fixed", "--fix-commit", "abc1234")

    def test_defect_close_requires_verification(self) -> None:
        self.new_requirement()
        self.new_defect()
        self.fix_defect()
        code, _out, err = self.cli(
            "defect-set", "--id", "BUG-0001", "--status", "closed", "--actor", "human:tester",
        )
        self.assertEqual(1, code)
        self.assertIn("retest", err)
        code, _out, err = self.cli(
            "defect-set", "--id", "BUG-0001", "--status", "closed", "--actor", "human:tester",
            "--retest-status", "passed",
        )
        self.assertEqual(1, code)
        self.assertIn("验证结论", err)
        self.assertEqual("fixed", self.defect()["status"])

    def test_defect_wontfix_requires_human_and_reason(self) -> None:
        self.new_requirement()
        self.new_defect()
        code, _out, err = self.cli(
            "defect-set", "--id", "BUG-0001", "--status", "wontfix", "--note", "设计如此",
        )
        self.assertEqual(1, code)
        self.assertIn("human", err)
        code, _out, err = self.cli(
            "defect-set", "--id", "BUG-0001", "--status", "wontfix", "--actor", "human:tester",
        )
        self.assertEqual(1, code)
        self.assertIn("原因", err)
        self.assertEqual("open", self.defect()["status"])
        self.ok(
            "defect-set", "--id", "BUG-0001", "--status", "wontfix", "--actor", "human:tester",
            "--note", "设计如此",
        )
        self.assertEqual("wontfix", self.defect()["status"])
        self.ok("check", "--strict")

    def test_defect_reopen_requires_reason_and_records_failed_retest(self) -> None:
        self.new_requirement()
        self.new_defect()
        self.fix_defect()
        code, _out, err = self.cli("defect-set", "--id", "BUG-0001", "--status", "reopened")
        self.assertEqual(1, code)
        self.assertIn("原因", err)
        self.ok(
            "defect-set", "--id", "BUG-0001", "--status", "reopened",
            "--retest-status", "failed", "--retest-comment", "仍然复现",
        )
        defect = self.defect()
        self.assertEqual("reopened", defect["status"])
        self.assertEqual("failed", defect["retest"]["status"])
        self.assertEqual("仍然复现", defect["retest"]["comment"])
        # 修复后再次验证通过，历史失败记录被新的结论覆盖。
        self.ok("defect-set", "--id", "BUG-0001", "--status", "in_progress")
        self.ok("defect-set", "--id", "BUG-0001", "--status", "fixed", "--fix-commit", "def5678")
        self.ok(
            "defect-set", "--id", "BUG-0001", "--status", "closed", "--actor", "human:tester",
            "--retest-status", "passed", "--retest-comment", "重测通过",
        )
        self.assertEqual("passed", self.defect()["retest"]["status"])

    def test_defect_rejects_illegal_transitions(self) -> None:
        self.new_requirement()
        self.new_defect()
        for target in ("closed", "fixed", "reopened", "open"):
            code, _out, err = self.cli("defect-set", "--id", "BUG-0001", "--status", target)
            self.assertEqual(1, code, target)
            self.assertIn("非法缺陷状态转换", err)
        self.assertEqual("open", self.defect()["status"])
        self.ok("defect-set", "--id", "BUG-0001", "--status", "triaged")

    def test_defect_migrates_deprecated_retesting_status(self) -> None:
        self.new_requirement()
        self.new_defect()
        self.fix_defect()
        # Legacy data written before `retesting` was dropped.
        path = self.data / "defects" / "BUG-0001.yaml"
        legacy = devopsctl.load_yaml(path)
        legacy["status"] = "retesting"
        devopsctl.write_yaml(path, legacy)

        code, out, err = self.cli("validate")
        self.assertEqual(1, code)
        self.assertIn("defect-migrate", out + err)
        code, _out, err = self.cli("defect-set", "--id", "BUG-0001", "--status", "closed")
        self.assertEqual(1, code)
        self.assertIn("已废弃", err)

        out = self.ok("defect-migrate")
        self.assertIn("dry-run", out)
        self.assertEqual("retesting", self.defect()["status"])

        self.ok("defect-migrate", "--apply")
        self.assertEqual("fixed", self.defect()["status"])
        self.ok("check", "--strict")
        events = [
            devopsctl.load_yaml(item)
            for item in sorted((self.data / "defects" / "events").glob("*.yaml"))
        ]
        migrated = [event for event in events if event["type"] == "status_migrated"]
        self.assertEqual(1, len(migrated))
        self.assertEqual(("retesting", "fixed"), (migrated[0]["from"], migrated[0]["to"]))
        self.assertEqual("无需迁移。", self.ok("defect-migrate").strip())

    def test_defect_flow_metadata_matches_the_state_machine(self) -> None:
        self.assertNotIn("retesting", devopsctl.DEFECT_STATUSES)
        self.assertEqual(set(devopsctl.DEFECT_STATUSES), set(devopsctl.DEFECT_TRANSITIONS))
        for status, targets in devopsctl.DEFECT_TRANSITIONS.items():
            self.assertIn(status, devopsctl.DEFECT_STATES)
            self.assertEqual(targets, {item["to"] for item in devopsctl.defect_actions(status)})
        for (source, target), meta in devopsctl.DEFECT_ACTIONS.items():
            self.assertIn(target, devopsctl.DEFECT_TRANSITIONS[source])
            self.assertIn(meta["role"], {"any", "human"})
        # 收紧方向只能由 human 执行。
        self.assertEqual("human", devopsctl.DEFECT_ACTIONS[("fixed", "closed")]["role"])
        self.assertEqual("human", devopsctl.DEFECT_ACTIONS[("open", "wontfix")]["role"])

        flow = devopsctl.defect_flow()
        self.assertEqual(list(devopsctl.DEFECT_MAIN_PATH), flow["main_path"])
        self.assertEqual(set(devopsctl.DEFECT_STATUSES), {item["status"] for item in flow["states"]})
        self.assertEqual(len(devopsctl.DEFECT_ACTIONS), len(flow["actions"]))

        config = devopsctl.load_config()
        self.assertEqual(sorted(devopsctl.DEFECT_STATUSES), sorted(config["statuses"]["defect"]))
        self.assertEqual(
            {key: sorted(value) for key, value in devopsctl.DEFECT_TRANSITIONS.items()},
            {key: sorted(value) for key, value in config["transitions"]["defect"].items()},
        )

    def test_defect_trace_shows_next_step(self) -> None:
        self.new_requirement()
        self.new_defect()
        self.fix_defect()
        out = self.ok("trace", "BUG-0001")
        self.assertIn("已修复", out)
        self.assertIn("下一步", out)
        self.assertIn("验证通过并关闭", out)


# ----------------------------------------------------------------------- hooks
class HookTests(SandboxCase):
    def setUp(self) -> None:
        super().setUp()
        self.set_config(
            paths={"meta": [".claude/", "README.md"], "business": ["src/", "docs/"]},
            commit={"scopes": ["api", "web", "docs"]},
        )
        self.new_requirement()
        self.hook = self.code / ".git" / "hooks" / "commit-msg"

    def test_install_hooks_writes_managed_commit_msg(self) -> None:
        self.ok("install-hooks")
        self.assertTrue(self.hook.is_file())
        self.assertTrue(os.access(self.hook, os.X_OK))
        self.assertIn(devopsctl.HOOK_MARKER, self.hook.read_text(encoding="utf-8"))
        info = json.loads(self.ok("where", "--json"))
        self.assertEqual("managed", info["hooks"]["commit-msg"])
        self.assertEqual("missing", info["hooks"]["pre-push"])

    def test_pre_push_is_opt_in(self) -> None:
        self.ok("install-hooks", "--with-pre-push")
        self.assertTrue((self.code / ".git" / "hooks" / "pre-push").is_file())

    def test_install_hooks_refuses_foreign_hook(self) -> None:
        self.hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        code, _out, err = self.cli("install-hooks")
        self.assertEqual(1, code)
        self.assertIn("--force", err)
        self.assertEqual("#!/bin/sh\nexit 0\n", self.hook.read_text(encoding="utf-8"))
        self.ok("install-hooks", "--force")
        self.assertIn(devopsctl.HOOK_MARKER, self.hook.read_text(encoding="utf-8"))

    def test_uninstall_removes_only_managed_hooks(self) -> None:
        self.ok("install-hooks")
        self.hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.ok("install-hooks", "--uninstall")
        self.assertTrue(self.hook.is_file())

        self.ok("install-hooks", "--force")
        self.ok("install-hooks", "--uninstall")
        self.assertFalse(self.hook.exists())

    def test_hook_rejects_commit_without_refs_and_accepts_valid(self) -> None:
        self.ok("install-hooks")
        (self.code / "src").mkdir()
        (self.code / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        git(self.code, "add", "src/a.py")

        rejected = git(self.code, "commit", "-m", "feat(api): add a", check=False)
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("Refs", rejected.stderr + rejected.stdout)

        accepted = git(
            self.code, "commit", "-m", "feat(api): add a\n\nRefs: REQ-0001", check=False
        )
        self.assertEqual(0, accepted.returncode, accepted.stderr + accepted.stdout)


# ------------------------------------------------------------------------ lock
class LockTests(SandboxCase):
    def test_parallel_writers_are_serialised(self) -> None:
        env = dict(os.environ, DEVOPS_CODE_ROOT=str(self.code), DEVOPS_DATA_ROOT=str(self.data))
        procs = [
            subprocess.Popen(
                [
                    sys.executable,
                    str(CLI),
                    "req-new",
                    "--title",
                    f"并发需求 {index}",
                    "--slug",
                    f"parallel-{index}",
                    "--goal",
                    "验证写锁",
                    "--ac",
                    "不丢更新",
                ],
                cwd=str(self.code),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for index in range(4)
        ]
        results = [(proc.communicate(timeout=60), proc.returncode) for proc in procs]

        for (_out, err), code in results:
            self.assertEqual(0, code, err)
        names = sorted(p.name for p in (self.data / "requirements").iterdir())
        self.assertEqual(
            {"REQ-0001", "REQ-0002", "REQ-0003", "REQ-0004"},
            {"-".join(name.split("-")[:2]) for name in names},
        )
        self.assertEqual(
            {"parallel-0", "parallel-1", "parallel-2", "parallel-3"},
            {name.split("-", 2)[2] for name in names},
        )
        self.ok("check", "--strict")


# ---------------------------------------------------------------------- verify
class VerifyTests(SandboxCase):
    def test_verify_runs_project_commands(self) -> None:
        self.set_config(
            verification={
                "commands": [
                    {"run": "echo ok > marker.txt", "cwd": "."},
                    {"run": "exit 3"},
                ]
            }
        )
        code, out, _err = self.cli("verify")
        self.assertEqual(1, code)
        self.assertIn("验证失败", out)
        self.assertTrue((self.code / "marker.txt").is_file())

    def test_verify_skips_commands_whose_dependency_is_missing(self) -> None:
        self.set_config(
            verification={
                "commands": [{"run": "exit 3", "when_exists": "tools/missing"}]
            }
        )
        code, out, _err = self.cli("verify")
        self.assertEqual(0, code)
        self.assertIn("跳过", out)

    def test_verify_data_only(self) -> None:
        self.set_config(verification={"commands": [{"run": "exit 3"}]})
        self.assertEqual(0, self.cli("verify", "--data-only")[0])


class IndexAndCompactTests(SandboxCase):
    def test_index_matches_files_and_refreshes_after_writes(self) -> None:
        rid = self.new_requirement()
        first = devopsctl.load_repo()
        self.assertIn(rid, first.requirements)
        self.assertTrue((self.data / "generated" / "index.sqlite").is_file())

        self.ok(
            "plan-update", "--requirement", rid,
            "--patch", json.dumps({"approach": "增量索引"}), "--actor", "agent:tester",
        )
        second = devopsctl.load_repo()
        self.assertEqual("增量索引", second.plans[rid][1]["approach"])
        # A manual file edit (e.g. another tool) is picked up via file stats too.
        req_path = self.req_dir(rid) / "requirement.yaml"
        req = devopsctl.load_yaml(req_path)
        req["non_goals"] = ["手工写入"]
        devopsctl.write_yaml(req_path, req)
        third = devopsctl.load_repo()
        self.assertEqual(["手工写入"], third.requirements[rid][1]["non_goals"])

        # The index is disposable: delete it and reads still rebuild from files.
        for suffix in ("", "-wal", "-shm"):
            path = self.data / "generated" / f"index.sqlite{suffix}"
            if path.exists():
                path.unlink()
        rebuilt = devopsctl.load_repo()
        self.assertEqual(third.requirements[rid][1], rebuilt.requirements[rid][1])
        self.assertEqual(
            {k: v[1] for k, v in third.defects.items()},
            {k: v[1] for k, v in rebuilt.defects.items()},
        )
        self.ok("index-rebuild")

    def test_index_falls_back_when_disabled(self) -> None:
        rid = self.new_requirement()
        old = os.environ.get("DEVOPS_INDEX")
        self.addCleanup(lambda: os.environ.pop("DEVOPS_INDEX", None) if old is None else os.environ.__setitem__("DEVOPS_INDEX", old))
        os.environ["DEVOPS_INDEX"] = "0"
        for suffix in ("", "-wal", "-shm"):
            path = self.data / "generated" / f"index.sqlite{suffix}"
            if path.exists():
                path.unlink()
        repo = devopsctl.load_repo()
        self.assertIn(rid, repo.requirements)
        self.assertFalse((self.data / "generated" / "index.sqlite").exists())

    def test_brief_is_compact_and_suggests_next_command(self) -> None:
        rid = self.new_requirement()
        out = self.ok("brief", rid)
        self.assertIn(f"{rid} [draft]", out)
        self.assertIn(f"transition {rid} --to review", out)
        self.ok("transition", rid, "--to", "review", "--actor", "agent:claude")
        out = self.ok("brief", rid)
        self.assertIn(f"plan-submit --requirement {rid}", out)
        self.assertIn("plan_gate:", out)
        payload = json.loads(self.ok("brief", rid, "--json"))
        self.assertEqual(rid, payload["id"])
        self.assertEqual("review", payload["status"])
        self.assertTrue(payload["next"])

    def test_trace_events_limit(self) -> None:
        rid = self.new_requirement()
        self.ok("transition", rid, "--to", "review", "--actor", "agent:claude")
        out = self.ok("trace", rid, "--events", "1")
        event_lines = [line for line in out.splitlines() if line.strip().startswith("2026-")]
        self.assertEqual(1, len(event_lines))

    def test_patch_commands_update_selected_fields_only(self) -> None:
        rid = self.new_requirement()
        before = devopsctl.load_yaml(self.req_dir(rid) / "requirement.yaml")
        out = self.ok(
            "req-update", "--requirement", rid,
            "--patch", json.dumps({"non_goals": ["不做前端"], "priority": "P0"}),
            "--actor", "agent:tester",
        )
        self.assertIn("non_goals", out)
        after = devopsctl.load_yaml(self.req_dir(rid) / "requirement.yaml")
        self.assertEqual(["不做前端"], after["non_goals"])
        self.assertEqual("P0", after["priority"])
        self.assertEqual(before["revision"] + 1, after["revision"])
        self.assertEqual("draft", after["status"])

        code, _out, err = self.cli(
            "req-update", "--requirement", rid, "--patch", json.dumps({"status": "done"})
        )
        self.assertEqual(1, code)
        self.assertIn("不允许直接修改字段", err)

        tasks = [
            {
                "id": "TASK-0001",
                "title": "实现",
                "status": "todo",
                "depends_on": [],
                "files": ["src/a.py"],
                "acceptance": ["可用"],
                "ac_ids": ["AC-1"],
                "commit": None,
                "evidence": [],
            }
        ]
        old_stdin = sys.stdin
        try:
            sys.stdin = io.StringIO(json.dumps({"approach": "小步实现", "tasks": tasks}))
            self.ok("plan-update", "--requirement", rid, "--patch-file", "-")
        finally:
            sys.stdin = old_stdin
        plan = devopsctl.load_yaml(self.req_dir(rid) / "plan.yaml")
        self.assertEqual("小步实现", plan["approach"])
        self.assertEqual("TASK-0001", plan["tasks"][0]["id"])

        self.ok(
            "uat-update", "--requirement", rid,
            "--patch", json.dumps({"cases": [_uat_case("UAT-0001")]}),
        )
        uat = devopsctl.load_yaml(self.req_dir(rid) / "uat.yaml")
        self.assertEqual("UAT-0001", uat["cases"][0]["id"])
        event_types = {
            devopsctl.load_yaml(path)["type"]
            for path in sorted(self.req_dir(rid).glob("events/*.yaml"))
        }
        self.assertTrue({"requirement_updated", "plan_updated", "uat_updated"} <= event_types)
        self.ok("check", "--strict")

    def test_quiet_check_is_one_line_when_clean(self) -> None:
        self.new_requirement()
        out = self.ok("check", "--strict", "--quiet")
        self.assertEqual("OK", out.strip())


if __name__ == "__main__":
    unittest.main()
