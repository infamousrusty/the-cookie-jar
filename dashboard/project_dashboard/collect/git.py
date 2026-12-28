"""The local clone: its files, its working tree and which commit was read."""

from __future__ import annotations

import subprocess  # nosec B404 - git only, fixed arguments, no shell
from pathlib import Path

from .. import clock
from ..model import Source
from .journal import Journal

MAX_FILE = 5 * 1024 * 1024


class Checkout:
    """Reads the files that git tracks, and nothing else in the folder."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._files: list[str] | None = None

    def git(self, *arguments: str) -> str:
        done = subprocess.run(  # nosec B603 B607 - fixed program, no shell
            ["git", "-C", str(self.root), "--no-optional-locks", *arguments],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )
        return done.stdout.rstrip("\n") if done.returncode == 0 else ""

    @property
    def files(self) -> list[str]:
        if self._files is None:
            self._files = [f for f in self.git("ls-files", "-z").split("\0") if f]
        return self._files

    def text(self, path: str) -> str | None:
        """A tracked file's text. Links are not followed: they may lead out of the clone."""
        if path not in self.files:
            return None
        full = self.root / path
        try:
            if full.is_symlink() or full.stat().st_size > MAX_FILE:
                return None
            return full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def describe(self, journal: Journal) -> dict[str, object]:
        commit = self.git("rev-parse", "HEAD")
        changed = self.git("status", "--porcelain=v1").splitlines()
        at = clock.stamp(clock.now())
        journal.add(
            Source(
                "git.files",
                "Files of the local clone",
                "git, local",
                "ok" if commit else "unavailable",
                "" if commit else "This folder is not a git clone.",
                retrieved_at=at,
                freshness="local",
            )
        )
        return {
            "commit": commit,
            "branch": self.git("rev-parse", "--abbrev-ref", "HEAD"),
            "changed": [{"state": row[:2].strip(), "path": row[3:]} for row in changed[:200]],
            "changed_count": len(changed),
            "read_at": at,
        }
