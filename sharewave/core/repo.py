"""Git isolation.  The harness works in its own clone and never touches the source repository.

Each task gets a worktree.  Verified work lands on a local integration branch inside the
clone.  Nothing is pushed, and nothing leaves the clone unless a human approves `promote`.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .store import StoreError

INTEGRATION = "sharewave/integration"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "sharewave", "GIT_AUTHOR_EMAIL": "sharewave@localhost",
       "GIT_COMMITTER_NAME": "sharewave", "GIT_COMMITTER_EMAIL": "sharewave@localhost"}


class Repo:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.clone, self.trees = self.home / "repo", self.home / "worktrees"

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
        p = subprocess.run(["git", "-C", str(cwd or self.clone), *args], capture_output=True, text=True,
                           errors="replace", env=ENV)
        if check and p.returncode:
            raise StoreError("git", f"git {args[0]} failed: {p.stderr.strip()[-400:]}")
        return p

    def init(self, source: str | Path) -> None:
        if (self.clone / ".git").exists():
            return
        self.trees.mkdir(parents=True, exist_ok=True)
        p = subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(source), str(self.clone)],
                           capture_output=True, text=True)
        if p.returncode:
            raise StoreError("git", p.stderr.strip()[-400:])
        self.git("remote", "remove", "origin", check=False)  # there is nowhere to push to
        self.git("checkout", "-q", "-B", INTEGRATION)

    def head(self) -> str:
        return self.git("rev-parse", INTEGRATION).stdout.strip()

    def worktree(self, task: str, attempt: int) -> Path:
        path = self.trees / f"{task}-{attempt}"
        if not path.exists():
            self.git("worktree", "add", "-q", "-B", f"task/{task}-{attempt}", str(path), INTEGRATION)
        return path

    def snapshot(self, tree: Path, message: str) -> str:
        """Commit everything in a worktree to its private task branch."""
        self.git("add", "-A", cwd=tree)
        if self.git("diff", "--cached", "--quiet", cwd=tree, check=False).returncode:
            self.git("commit", "-q", "--no-verify", "-m", message, cwd=tree)
        return self.git("rev-parse", "HEAD", cwd=tree).stdout.strip()

    def merge_into(self, tree: Path, rev: str) -> list[str]:
        """Merge `rev` into a worktree; returns conflicting paths, leaving markers for the agent to fix."""
        if self.git("merge", "-q", "--no-edit", rev, cwd=tree, check=False).returncode == 0:
            return []
        return self.git("diff", "--name-only", "--diff-filter=U", cwd=tree).stdout.split()

    def scratch(self, name: str, rev: str) -> Path:
        path = self.home / "scratch" / name
        path.parent.mkdir(exist_ok=True)
        self.drop(path)
        self.git("worktree", "add", "-q", "--detach", str(path), rev)
        return path

    def drop(self, path: Path) -> None:
        if path.exists():
            self.git("worktree", "remove", "--force", str(path), check=False)

    def show(self, rev: str, path: str) -> str | None:
        p = self.git("show", f"{rev}:{path}", check=False)
        return p.stdout if p.returncode == 0 else None

    def changed(self, a: str, b: str) -> list[str]:
        return self.git("diff", "--name-only", "--no-renames", a, b).stdout.splitlines()

    def diff(self, a: str, b: str, *paths: str) -> str:
        return self.git("diff", a, b, "--", *paths).stdout

    def merge_base(self, a: str, b: str) -> str:
        return self.git("merge-base", a, b).stdout.strip()

    def advance(self, old: str, new: str) -> None:
        """Compare-and-swap the integration branch, so two gates cannot both win."""
        self.git("update-ref", f"refs/heads/{INTEGRATION}", new, old)
        self.git("reset", "-q", "--hard", INTEGRATION)
