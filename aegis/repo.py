"""The Git repository that holds the live dbt project. Fixes are made on branches."""

import os
import shutil
import subprocess
from pathlib import Path

from aegis.config import PROJECT_ROOT

TEMPLATE = PROJECT_ROOT / "dbt_project"


class GitError(RuntimeError):
    pass


class MergeConflict(GitError):
    pass


class DbtRepo:
    def __init__(self, path: Path):
        self.path = path

    def _git(self, *arguments: str, cwd: Path | None = None) -> str:
        # Fixed identity and no personal Git settings, so every computer behaves the same.
        env = os.environ | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        command = ["git", "-c", "user.name=AegisDQ", "-c", "user.email=aegisdq@localhost", "-c", "core.autocrlf=false",
                   "-c", "core.longpaths=true", *arguments]
        done = subprocess.run(command, cwd=cwd or self.path, env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
        if done.returncode:
            raise GitError(f"git {arguments[0]} failed: {(done.stderr or done.stdout).strip()}")
        return done.stdout

    def _copy_template(self) -> None:
        shutil.copytree(TEMPLATE, self.path, dirs_exist_ok=True, ignore=shutil.ignore_patterns("target", "logs", ".user.yml"))

    def create(self) -> None:
        """Copy the starting dbt project into a new repository. Does nothing if it exists."""
        if (self.path / ".git").exists():
            return
        self._copy_template()
        self._git("init", "-q", "-b", "main")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "Starting dbt project")

    def head(self) -> str:
        return self._git("rev-parse", "main").strip()

    def read(self, file: str) -> str:
        return self._git("show", f"main:{file}")

    def open_worktree(self, folder: Path, branch: str) -> Path:
        """A second checkout on a new branch, so `main` and the live files stay untouched."""
        self._git("worktree", "prune")
        self._git("worktree", "add", "-q", "-B", branch, str(folder), "main")
        return folder

    def commit(self, worktree: Path, message: str) -> str:
        self._git("add", "-A", cwd=worktree)
        self._git("commit", "-q", "-m", message, cwd=worktree)
        return self._git("rev-parse", "HEAD", cwd=worktree).strip()

    def close_worktree(self, worktree: Path) -> None:
        self._git("worktree", "remove", "--force", str(worktree))

    def delete_branch(self, branch: str) -> None:
        self._git("branch", "-q", "-D", branch)

    def diff(self, base: str, commit: str) -> str:
        return self._git("diff", base, commit)

    def merge(self, branch: str, message: str) -> str:
        """Merge an approved fix into `main` and return the new commit. Safe to repeat."""
        try:
            self._git("merge", "-q", "--no-ff", "-m", message, branch)
        except GitError as error:
            try:
                self._git("merge", "--abort")
            except GitError:
                pass
            raise MergeConflict(str(error)) from error
        return self.head()

    def reset_to_template(self) -> None:
        """Put the starting models back as a new commit. History is kept."""
        self._copy_template()
        self._git("add", "-A")
        if self._git("status", "--porcelain").strip():
            self._git("commit", "-q", "-m", "Reset to the starting models")
