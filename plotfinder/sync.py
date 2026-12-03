"""Git helpers for the local web UI: pull the DB from the `data` branch, push settings to main."""

from __future__ import annotations

import subprocess
from pathlib import Path


class SyncError(RuntimeError):
    pass


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True)
    if proc.returncode != 0:
        raise SyncError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}")
    return proc


def pull_db(db_path: Path, repo: Path = Path(".")) -> str:
    """Replace the local DB with the one the daily workflow stored on the `data` branch."""
    _git(repo, "fetch", "--depth=1", "origin", "data")
    content = _git(repo, "show", "FETCH_HEAD:plots.sqlite").stdout
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".download")
    tmp.write_bytes(content)
    tmp.replace(db_path)
    return f"Downloaded the latest database ({len(content) / 1e6:.1f} MB) from the data branch."


def push_settings(paths: list[Path], message: str, repo: Path = Path(".")) -> str:
    """Commit the given files (if changed) and push the current branch."""
    existing = [str(p) for p in paths if p.exists()]
    _git(repo, "add", "--", *existing)
    staged = subprocess.run(["git", "diff", "--cached", "--quiet", "--", *existing], cwd=repo)
    if staged.returncode == 0:
        return "Nothing changed, nothing to push."
    _git(repo, "commit", "-m", message, "--", *existing)
    _git(repo, "pull", "--rebase", "--autostash")
    _git(repo, "push")
    return "Committed and pushed; the next daily run uses these settings."
