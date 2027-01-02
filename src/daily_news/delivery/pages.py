"""Deploy a validated edition through the existing site-only Pages workflow."""

import contextlib
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from daily_news.legacy.automation import changed_paths, git, publication_age, publication_checkout, scan_export
from daily_news.legacy.publication import verify_release_directory


def deploy_release(base: Path, source: Path, edition_id: str, diagnostics: Path, *,
                   refresh: bool = False) -> tuple[str, dict]:
    """Return the commit and actual site file hashes, including retained archives."""
    from daily_news.freshness import START_HOUR, latest

    candidate = verify_release_directory(source)
    if candidate.get("edition_id") != edition_id:
        raise ValueError("The release belongs to a different edition")
    now = datetime.now(timezone.utc)
    cutoff = datetime.fromisoformat(candidate["cutoff_at"])
    morning = latest(START_HOUR, now)
    if refresh:
        if not morning < cutoff <= now:
            raise ValueError("Refresh requires a later cutoff within the current morning cycle")
        candidate["manual_refresh"] = True
    elif cutoff != morning or "manual_refresh" in candidate:
        raise ValueError("Only the current morning's edition can be deployed")
    publication_age(candidate, now)

    try:
        checkout = publication_checkout(base, str(uuid4()))
        target = checkout / "site"
        previous = verify_release_directory(target) if target.exists() else None
        if refresh and (not previous or "cutoff_at" not in previous
                        or datetime.fromisoformat(previous["cutoff_at"]) < morning):
            raise ValueError("Refresh requires an existing edition for this morning")
        if previous and previous.get("edition_id") == edition_id:
            if previous.get("cutoff_at") != candidate["cutoff_at"]:
                raise ValueError("The deployed edition ID already belongs to a different cutoff")
            if any(previous["files"].get(path) != digest for path, digest in candidate["files"].items()):
                raise ValueError("The deployed edition ID already belongs to different files")
            commit = git(checkout, "log", "-1", "--format=%H", "--", "site/release.json")
            manifest = previous
        else:
            if previous and datetime.fromisoformat(previous.get("cutoff_at", previous["generated_at"])) >= cutoff:
                raise ValueError("Refusing to replace the current or a newer public edition")
            files = {**(previous["files"] if previous else {}), **candidate["files"]}
            for path in candidate["files"]:
                destination = target / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / path, destination)
            (target / "release.json").write_text(json.dumps({**candidate, "files": files}, indent=2) + "\n")
            manifest = verify_release_directory(target)
            paths = changed_paths(checkout)
            scan_export(checkout, diagnostics)
            git(checkout, "add", "--", *paths)
            git(checkout, "commit", "-m", f"Publish Daily News edition {edition_id}")
            scan_export(checkout, diagnostics, committed=True)
            commit = git(checkout, "rev-parse", "HEAD")
            git(checkout, "push", "origin", f"{commit}:refs/heads/main")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        # Raw Git errors can contain credential helpers or a private remote.
        raise ValueError("The Pages Git operation failed. Retry the same edition from the current main branch.") from None

    files = {**manifest["files"], "release.json": hashlib.sha256((target / "release.json").read_bytes()).hexdigest()}
    with contextlib.suppress(subprocess.CalledProcessError, subprocess.TimeoutExpired):
        git(base, "worktree", "remove", str(checkout))
    return commit, files
