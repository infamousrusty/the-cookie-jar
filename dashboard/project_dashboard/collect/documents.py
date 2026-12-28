"""What the project's own documents plan, record and order.

The order of work and the answers to it live in an issue of a public repository,
where anybody can write. Only what the owner's side wrote is read (``TRUSTED``).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from typing import Any

from .. import clock
from ..model import Origin, Owner, RoadmapItem, Source, Step
from ..settings import Project
from .git import Checkout
from .journal import Journal

TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
STATUSES = ("in progress", "next", "done", "deferred", "speculative")


def plain(text: str) -> str:
    """Markdown as the words a reader sees."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__|`)", "", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*]+)\*(?!\w)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def short(text: str, limit: int = 110) -> str:
    """The first statement of a long cell, for a title. A single name is no statement."""
    head = text
    for stop in re.finditer(r"(?<=[a-z0-9)])[:.](?=\s)", text):
        if " " in text[: stop.start()].strip():
            head = text[: stop.start()]
            break
    if len(head) <= limit:
        return head
    return head[:limit].rsplit(" ", 1)[0].rstrip(",;(") + "…"


def tables(text: str) -> list[tuple[str, int, dict[str, str]]]:
    """Every row of every Markdown table: heading above it, line number, cells by column."""
    rows: list[tuple[str, int, dict[str, str]]] = []
    heading = ""
    header: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("#"):
            heading, header = line.lstrip("# ").strip(), []
        elif line.startswith("|"):
            cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)[1:-1]]
            if not header:
                header = cells
            elif not all(re.fullmatch(r":?-+:?", c) for c in cells) and len(cells) == len(header):
                rows.append((heading, number, dict(zip(header, cells, strict=True))))
        else:
            header = []
    return rows


def _note(journal: Journal, name: str, title: str, path: str, count: int, project: Project) -> None:
    journal.add(
        Source(
            name,
            title,
            "file of the local clone",
            "ok" if count else "unavailable",
            f"{count} entries" if count else f"{path or 'No file'}: nothing could be read.",
            project.file_url(path) if path else "",
            clock.stamp(clock.now()),
            "local",
        )
    )


def roadmap(checkout: Checkout, project: Project, journal: Journal) -> list[RoadmapItem]:
    items: list[RoadmapItem] = []
    for section, number, row in tables(checkout.text(project.roadmap) or ""):
        origin = Origin("docs.roadmap", project.file_url(project.roadmap, number))
        title = plain(row.get("Item") or row.get("Decision") or "")
        if not title:
            continue
        owner: Owner
        if "Decision" in row:
            status, owner, trigger = (
                "open decision",
                "me",
                "Blocks: " + plain(row.get("Blocks", "")),
            )
            detail = title
            commitment: Any = "committed"
        else:
            cell = row.get("Status", "")
            marked = re.search(r"\*+(" + "|".join(STATUSES) + r")\*+", cell)
            status = marked.group(1) if marked else "not stated"
            owner = "me" if re.search(r"\(owner\b", cell) else "claude"
            trigger = plain(row.get("Trigger") or "")
            detail = title + (f" Status: {plain(cell)}" if len(plain(cell)) > len(status) else "")
            commitment = {
                "in progress": "committed",
                "next": "committed",
                "done": "done",
                "speculative": "proposed",
            }.get(status, "deferred")
        digest = hashlib.sha256(f"{section}|{title}".encode()).hexdigest()[:6]
        items.append(
            RoadmapItem(
                f"ROAD-{digest}",
                short(title),
                detail,
                section,
                status,
                commitment,
                owner,
                trigger,
                origin,
            )
        )
    _note(journal, "docs.roadmap", "Roadmap", project.roadmap, len(items), project)
    return items


def programme(checkout: Checkout, project: Project, journal: Journal) -> list[dict[str, Any]]:
    """The planning backlog. It has no status column, so none is shown for its rows;
    whether the files a row names exist is a hint and is labelled as one."""
    rows = list(csv.DictReader(io.StringIO(checkout.text(project.backlog) or "")))
    known = set(checkout.files)
    folders = {f.rsplit("/", 1)[0] for f in known if "/" in f}
    result = []
    for number, row in enumerate(rows, 2):
        paths = re.findall(
            r"[\w./-]+/[\w.-]+\.\w+|[\w./-]+/", row.get("Relevant repository paths") or ""
        )
        there = [p for p in paths if p in known or p.rstrip("/") in folders]
        result.append(
            {
                "id": row.get("Task ID", ""),
                "parent": row.get("Parent PR", ""),
                "title": row.get("Task title", ""),
                "description": row.get("Description", ""),
                "priority": row.get("Priority", ""),
                "dependencies": row.get("Dependencies", ""),
                "acceptance": row.get("Acceptance criteria", ""),
                "paths_named": len(paths),
                "paths_present": len(there),
                "url": project.file_url(project.backlog, number),
            }
        )
    _note(journal, "docs.backlog", "Planning backlog", project.backlog, len(result), project)
    return result


def risks(checkout: Checkout, project: Project, journal: Journal) -> list[dict[str, str]]:
    result = [
        {
            "id": plain(row["ID"]).replace("★", "").strip(),
            "retire_first": "yes" if "★" in row["ID"] else "",
            "risk": plain(row.get("Risk", "")),
            "probability": row.get("P", ""),
            "impact": row.get("I", ""),
            "mitigation": plain(row.get("Mitigation", "")),
            "url": project.file_url(project.risks, number),
        }
        for _, number, row in tables(checkout.text(project.risks) or "")
        if "ID" in row
    ]
    _note(journal, "docs.risks", "Risk register", project.risks, len(result), project)
    return result


def hardware_record(checkout: Checkout, project: Project) -> list[dict[str, str]]:
    return [
        {k: plain(v) for k, v in row.items()}
        for heading, _, row in tables(checkout.text(project.hardware) or "")
        if heading == "Record" and "Release" in row
    ]


# --- The order of work --------------------------------------------------------------


def order(issues: list[dict[str, Any]], number: int) -> tuple[list[dict[str, Any]], str]:
    """The steps in the order issue, or the reason why there are none."""
    issue = next((i for i in issues if i.get("number") == number), None)
    if issue is None:
        return [], f"Issue #{number} was not found."
    if issue.get("author_association") not in TRUSTED:
        return [], f"Issue #{number} was not written by the owner's side, so it is not read."
    body = str(issue.get("body") or "")
    block = re.search(r"<!-- cookiejar-order:v1 -->\s*```json\s*(.*?)```", body, re.S)
    if not block:
        return [], f"Issue #{number} holds no order in the known format (cookiejar-order:v1)."
    try:
        steps = json.loads(block.group(1))["steps"]
    except (ValueError, KeyError, TypeError):
        return [], f"The order in issue #{number} is not valid JSON."
    good = [s for s in steps if isinstance(s, dict) and s.get("id") and s.get("title")]
    return good, ""


def replies(comments: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """The last answer to each step: its signal, who gave it and when."""
    last: dict[str, dict[str, str]] = {}
    for comment in comments:
        if comment.get("author_association") not in TRUSTED:
            continue
        body = str(comment.get("body") or "")
        for raw in re.findall(r"<!-- cookiejar-reply:v1 (\{.*?\}) -->", body):
            try:
                reply = json.loads(raw)
            except ValueError:
                continue
            step = str(reply.get("step") or "")
            if step:
                last[step] = {
                    "from": str(reply.get("from") or ""),
                    "signal": str(reply.get("signal") or ""),
                    "at": str(comment.get("created_at") or ""),
                    "url": str(comment.get("html_url") or ""),
                }
    return last


NOT_BEFORE = re.compile(r"Not before (\d{1,2}) ([A-Z][a-z]+)(?:, (\d{1,2}):(\d{2}) UTC)?")
MONTHS = [datetime(2000, month, 1).strftime("%B") for month in range(1, 13)]


def not_before(todo: str, written: str) -> str:
    """The earliest time a step names, in the year in which it was written or the next."""
    found, at = NOT_BEFORE.search(todo), clock.parse(written)
    if not found or at is None or found.group(2) not in MONTHS:
        return ""
    month = MONTHS.index(found.group(2)) + 1
    try:
        moment = datetime(
            at.year + (month < at.month - 6),
            month,
            int(found.group(1)),
            int(found.group(3) or 0),
            int(found.group(4) or 0),
            tzinfo=UTC,
        )
    except ValueError:
        return ""
    return clock.stamp(moment)


def steps(
    raw: list[dict[str, Any]],
    answers: dict[str, dict[str, str]],
    merged: set[int],
    url: str,
    updated: str,
) -> list[Step]:
    def is_done(step: dict[str, Any]) -> bool:
        return step.get("pr") in merged or answers.get(step["id"], {}).get("signal") == "done"

    finished = {s["id"] for s in raw if is_done(s)}
    present = {s["id"] for s in raw}
    result = []
    for step in raw:
        after = [str(a) for a in step.get("after") or []]
        result.append(
            Step(
                id=str(step["id"]),
                title=str(step["title"]),
                kind=str(step.get("kind") or "task"),
                pull=int(step["pr"]) if step.get("pr") else None,
                release=str(step.get("release") or ""),
                after=after,
                todo=str(step.get("todo") or ""),
                done=step["id"] in finished,
                # A step that is no longer listed was finished and taken off.
                waiting_for=[a for a in after if a in present and a not in finished],
                not_before=not_before(str(step.get("todo") or ""), updated),
                origin=Origin("github.issues", url, updated),
            )
        )
    return result
