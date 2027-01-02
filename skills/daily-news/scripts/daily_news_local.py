#!/usr/bin/env python3
"""Create and check a private Daily News workspace.

Boundary: it never contacts a feed, database or model, and never overwrites a file.
Running the stages and publishing belong to the news-* commands.
"""

# ========================================================================
# IMPORTS & CONFIGURATION
# ========================================================================

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

IRELAND = Path(__file__).resolve().parent.parent / "assets" / "region-ireland"
REGION_FILES = ("collector.toml", "evidence.toml", "profile.json", "history.json", "region.json")
STAGES = ("collect", "retrieve", "analyse", "group", "write", "publish", "check")
REQUIRED_SETTINGS = ("NEWS_DATABASE_URL", "NEWS_LLM_BASE_URL", "NEWS_LLM_MODEL")
PLACEHOLDER = "REPLACE_ME"
ENV_TEMPLATE = f"""# Private settings. Never commit or share this file.
# The database must be named news.
NEWS_DATABASE_URL=postgresql://{PLACEHOLDER}@localhost:5432/news
# An OpenAI-compatible endpoint, such as http://localhost:8000/v1
NEWS_LLM_BASE_URL={PLACEHOLDER}
NEWS_LLM_MODEL={PLACEHOLDER}
NEWS_LLM_API_KEY=
NEWS_DEPLOY_PAGES=0
"""
COMMAND_TIMEOUT_SECONDS = 60


# ========================================================================
# SETUP
# ========================================================================


def setup(workspace: Path, region: Path) -> None:
    contents = {workspace / ".local" / name: (region / name).read_text(encoding="utf-8") for name in REGION_FILES}
    contents[workspace / ".env"] = ENV_TEMPLATE
    if (workspace / ".local").is_symlink():
        raise ValueError(f"{workspace / '.local'} is a symlink")
    for path in contents:
        if os.path.lexists(path):
            raise ValueError(f"{path} already exists; nothing was written")
        refuse_tracked_by_git(path)
    (workspace / ".local").mkdir(parents=True, exist_ok=True)
    for path, text in contents.items():
        # O_EXCL also refuses a file that appeared after the check above.
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
            file.write(text)
        print(f"created {path}")


def refuse_tracked_by_git(path: Path) -> None:
    folder = next(parent for parent in path.parents if parent.is_dir())
    if not any((parent / ".git").exists() for parent in (folder, *folder.parents)):
        return
    ignored = subprocess.run(["git", "-C", str(folder), "check-ignore", "-q", str(path)], capture_output=True)
    if ignored.returncode:
        raise ValueError(f"Git does not ignore {path}; nothing was written")


# ========================================================================
# VALIDATION
# ========================================================================


def validate(workspace: Path, bin_folder: Path | None) -> bool:
    local = workspace / ".local"
    search_path = str(bin_folder) if bin_folder else None
    commands = {stage: shutil.which(f"news-{stage}", path=search_path) for stage in STAGES}
    missing = [f"news-{stage}" for stage, command in commands.items() if not command]
    if missing:
        print(f"FAIL commands: missing {', '.join(missing)}")
        return False
    # Run away from the workspace so even an invalid region can be diagnosed.
    with tempfile.TemporaryDirectory() as folder:
        checked = subprocess.run(
            [os.path.abspath(commands["check"]), str(local)], cwd=folder,
            env={"PATH": os.environ.get("PATH", "")}, timeout=COMMAND_TIMEOUT_SECONDS,
        )
    problem = settings_problem(workspace / ".env")
    print(f"FAIL settings: {problem}" if problem else "ok   settings")
    return checked.returncode == 0 and not problem


def settings_problem(path: Path) -> str | None:
    """Name the settings that need attention, never their values."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return str(error)
    pairs = [line.removeprefix("export ").partition("=") for line in lines if not line.lstrip().startswith("#")]
    saved = {name.strip(): value.strip().strip("'\"") for name, _, value in pairs}
    # The news commands also let the shell's settings win over the file's.
    settings = {**saved, **os.environ}
    if settings.get("NEWS_DEPLOY_PAGES", "0") not in ("", "0"):
        return "NEWS_DEPLOY_PAGES must be 0 in a local workspace"
    unset = [name for name in REQUIRED_SETTINGS if not settings.get(name) or PLACEHOLDER in settings[name]]
    return f"fill in {', '.join(unset)}" if unset else None


# ========================================================================
# PRIMARY EXECUTION
# ========================================================================


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("setup", help="create a workspace from a region folder")
    create.add_argument("workspace", type=Path)
    create.add_argument("--region", type=Path, default=IRELAND, help="folder with the five region files")
    check = commands.add_parser("validate", help="check a workspace without any connection")
    check.add_argument("workspace", type=Path)
    check.add_argument("--bin", type=Path, help="folder with the news-* commands; PATH when left out")
    arguments = parser.parse_args()
    workspace = arguments.workspace.expanduser().resolve()
    if arguments.command == "validate":
        return 0 if validate(workspace, arguments.bin) else 1
    try:
        setup(workspace, arguments.region)
    except (OSError, ValueError) as error:
        print(f"Setup stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
