#!/usr/bin/env python3
"""One-time migration from the legacy layout to a devops-flow data root.

Legacy layout: a ``devops/`` directory inside the code repository, holding both
the method (scripts, schemas, templates, service) and the data (requirements,
defects, events). The method now lives in the skill; this script moves the data
out of the code repository into a data root of its own::

    python3 scripts/migrate_data.py --source /path/to/repo/devops \
        --data-root /data/app/devops --project my-project

What it does:

1. copies requirements, defects, adr, releases, risks and meta/archive;
2. writes a project config for the data root (only project-specific keys);
3. initialises the data root's Git repository and commits the import;
4. points the code repository at the data root (``git config devops.dataRoot``);
5. validates the migrated data with devopsctl.

It does not delete the source; remove it from the code repository yourself
after the validation passes. Nothing here is needed after the migration.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

CLI = Path(__file__).resolve().parent / "devopsctl.py"
TEMPLATES = CLI.parent.parent / "assets" / "templates"

DATA_DIRS = ("requirements", "defects", "adr", "releases", "risks", "meta/archive")

# Path classes the pre-skill CLI shipped with. Entries that pointed into
# ``devops/`` (data and tooling) or ``.githooks/`` are dropped: they are no
# longer part of the code repository.
LEGACY_META = (
    ".claude/",
    ".githooks/",
    "devops/meta/",
    "devops/service/",
    "devops/scripts/",
    "devops/schemas/",
    "devops/templates/",
    "devops/tests/",
    "devops/config.yaml",
    "devops/README.md",
    "README.md",
    "CLAUDE.md",
    ".editorconfig",
    ".gitignore",
    ".env.example",
)
LEGACY_BUSINESS = (
    "backend/",
    "frontend/",
    "devops/requirements/",
    "devops/defects/",
    "devops/releases/",
    "devops/risks/",
    "devops/adr/",
    "docs/",
    "scripts/",
)

# Paths that moved with the method; rewritten in copied README files.
README_REPLACEMENTS = (
    ("devops/scripts/devopsctl.py", ".claude/skills/devops-flow/scripts/devopsctl.py"),
    ("devops/meta/CHANGELOG.md", ".claude/skills/devops-flow/CHANGELOG.md"),
)

DATA_GITIGNORE = "generated/\n__pycache__/\n.lock\n"


def run(args: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    done = subprocess.run(args, cwd=str(cwd), env=env, text=True, capture_output=True)
    if done.returncode != 0:
        sys.stderr.write(done.stdout + done.stderr)
        raise SystemExit(f"命令失败（退出码 {done.returncode}）: {' '.join(args)}")


def carry(prefixes: tuple[str, ...]) -> list[str]:
    return [
        item
        for item in prefixes
        if not item.startswith("devops/") and item != ".githooks/"
    ]


def project_config(source_config: dict, project: str) -> dict:
    """Project-only keys for the data root; method defaults stay in the skill."""
    commit = source_config.get("commit") or {}
    meta = source_config.get("meta") or {}
    config: dict = {"schema_version": 1, "project": project}
    if commit.get("scopes"):
        config["commit"] = {"scopes": list(commit["scopes"])}
    config["commit"] = {**config.get("commit", {}), "meta_ref": meta.get("ref") or "META"}
    config["paths"] = {"business": carry(LEGACY_BUSINESS), "meta": carry(LEGACY_META)}
    config["meta"] = {
        "description": meta.get("description") or "流程自身的迭代不进入需求管理。",
        "changelog": ".claude/skills/devops-flow/CHANGELOG.md",
        "forbidden_requirement_modules": list(
            meta.get("forbidden_requirement_modules") or []
        ),
        "forbidden_slug_prefixes": list(meta.get("forbidden_slug_prefixes") or []),
        "forbidden_epic_prefixes": list(meta.get("forbidden_epic_prefixes") or []),
    }
    config["verification"] = {"commands": []}
    config["data_repo"] = {"auto_commit": True}
    return config


def copy_data(source: Path, data: Path) -> int:
    copied = 0
    for name in DATA_DIRS:
        src = source / name
        if not src.is_dir():
            continue
        shutil.copytree(
            src,
            data / name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        copied += sum(1 for path in (data / name).rglob("*") if path.is_file())
    for readme in sorted(source.glob("*/README.md")):
        if readme.parent.name in {"scripts", "service", "tests", "generated"}:
            continue
        text = readme.read_text(encoding="utf-8")
        for old, new in README_REPLACEMENTS:
            text = text.replace(old, new)
        target = data / readme.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        copied += 1
    return copied


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", required=True, help="legacy devops/ directory")
    parser.add_argument("--data-root", required=True, help="new data root (outside the repo)")
    parser.add_argument("--project", required=True, help="project key")
    parser.add_argument("--code-root", default=None, help="code repository (default: cwd)")
    args = parser.parse_args()

    source = Path(args.source).expanduser().resolve()
    data = Path(args.data_root).expanduser().resolve()
    code = Path(args.code_root).expanduser().resolve() if args.code_root else Path.cwd()

    if not (source / "requirements").is_dir() or not (source / "defects").is_dir():
        raise SystemExit(f"源目录不像旧的 devops 数据目录: {source}")
    if code in data.parents or data == code:
        raise SystemExit("数据根不能放在代码仓库内")
    if data.exists() and any(data.iterdir()):
        raise SystemExit(f"数据根已存在且非空: {data}")
    if not (code / ".git").exists():
        raise SystemExit(f"代码根不是 Git 仓库: {code}")

    data.mkdir(parents=True, exist_ok=True)
    copied = copy_data(source, data)
    (data / "generated").mkdir(exist_ok=True)
    (data / ".gitignore").write_text(DATA_GITIGNORE, encoding="utf-8")

    source_config = yaml.safe_load((source / "config.yaml").read_text(encoding="utf-8")) or {}
    config = project_config(source_config, args.project)
    (data / "config.yaml").write_text(
        "# 项目配置：只放与本项目有关的内容；方法默认值在 skill 的 assets/defaults/config.yaml。\n"
        + yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    readme = (TEMPLATES / "data-readme.md").read_text(encoding="utf-8")
    (data / "README.md").write_text(
        readme.replace("{{PROJECT}}", args.project)
        .replace("{{DATA_ROOT}}", str(data))
        .replace("{{CODE_ROOT}}", str(code)),
        encoding="utf-8",
    )
    print(f"已复制 {copied} 个文件到 {data}")

    if not (data / ".git").exists():
        try:
            run(["git", "init", "-q", "-b", "main"], data)
        except SystemExit:
            run(["git", "init", "-q"], data)
    identity = {
        "GIT_AUTHOR_NAME": "devopsctl",
        "GIT_AUTHOR_EMAIL": "devopsctl@devops-flow.local",
        "GIT_COMMITTER_NAME": "devopsctl",
        "GIT_COMMITTER_EMAIL": "devopsctl@devops-flow.local",
    }
    env = {**os.environ, **identity}
    run(["git", "add", "-A"], data, env)
    run(["git", "commit", "--no-verify", "-q", "-m", f"devopsctl migrate {args.project}"], data, env)
    run(["git", "config", "devops.dataRoot", str(data)], code)
    print(f"数据仓库已初始化；git config devops.dataRoot = {data}")

    env = {**os.environ, "DEVOPS_CODE_ROOT": str(code), "DEVOPS_DATA_ROOT": str(data)}
    done = subprocess.run(
        [sys.executable, str(CLI), "check", "--strict"],
        cwd=str(code),
        env=env,
        text=True,
        capture_output=True,
    )
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    if done.returncode != 0:
        raise SystemExit("迁移后的数据未通过校验；源目录保持不动。")
    print("迁移完成，校验通过。源目录尚未删除：确认后从代码仓库移除。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
