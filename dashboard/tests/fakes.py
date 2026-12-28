"""Stand-ins: a network that answers from a table, and a small clone."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from project_dashboard.collect.http import RawReply
from project_dashboard.settings import Project, load_project

REPO = Path(__file__).resolve().parents[2]
NOW = "2026-12-28T00:30:00Z"


class Network:
    """Answers by host and path. What is not in the table is a 404, or ``otherwise``."""

    def __init__(self, table: dict[str, Any] | None = None, otherwise: Any = None) -> None:
        self.table = table or {}
        self.otherwise = otherwise or RawReply(404, {}, b"{}")
        self.asked: list[tuple[str, str, dict[str, str], bytes | None]] = []

    async def send(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> RawReply:
        self.asked.append((method, url, headers, body))
        parts = urlsplit(url)
        answer = self.table.get(f"{parts.hostname}{parts.path}", self.otherwise)
        if isinstance(answer, list) and answer and isinstance(answer[0], RawReply | Exception):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(url, body)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, RawReply):
            return answer
        return ok(answer)


def ok(data: Any, **headers: str) -> RawReply:
    named = {k.replace("_", "-"): v for k, v in headers.items()}
    return RawReply(200, named, json.dumps(data).encode())


def clone(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for arguments in (
        ["init", "-q", "-b", "dev"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
         "commit", "-q", "-m", "start"],
    ):  # fmt: skip
        subprocess.run(["git", "-C", str(folder), *arguments], check=True)
    return folder


def project() -> Project:
    return load_project()


def pull(number: int, **changes: Any) -> dict[str, Any]:
    """A pull request as GitHub's API gives it."""
    row = {
        "number": number,
        "title": f"feat: number {number}",
        "state": "open",
        "draft": False,
        "merged_at": None,
        "closed_at": None,
        "created_at": "2026-12-27T10:00:00Z",
        "updated_at": "2026-12-27T12:00:00Z",
        "html_url": f"https://github.com/infamousrusty/the-cookie-jar/pull/{number}",
        "user": {"login": "infamousrusty"},
        "head": {"ref": f"claude/topic-{number}", "sha": f"{number:040d}"},
        "base": {"ref": "dev"},
        "labels": [],
        "body": "",
    }
    return {**row, **changes}


def issue(number: int, **changes: Any) -> dict[str, Any]:
    row = {
        "number": number,
        "title": f"Something about {number}",
        "state": "open",
        "created_at": "2026-12-27T10:00:00Z",
        "updated_at": "2026-12-27T12:00:00Z",
        "html_url": f"https://github.com/infamousrusty/the-cookie-jar/issues/{number}",
        "user": {"login": "infamousrusty"},
        "author_association": "OWNER",
        "labels": [],
        "assignees": [],
        "body": "",
    }
    return {**row, **changes}


def check(name: str, conclusion: str | None = "success", **changes: Any) -> dict[str, Any]:
    return {
        "name": name,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "started_at": "2026-12-27T12:00:00Z",
        "html_url": "https://github.com/x",
        **changes,
    }
