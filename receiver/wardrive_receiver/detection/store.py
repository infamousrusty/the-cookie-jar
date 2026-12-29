"""Findings in the index: one for each thing, made of what each upload says of it.

``finding_said`` (:mod:`tables`) has what a rule found in one upload. A finding is all of
those of the same rule and subject put together, so an upload can be taken out again, and a
finding that nothing speaks for any more is gone. ``examined`` has which
uploads were looked at, and with which release of the rules: with another one they are
looked at again.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from .bluetooth import Bluetooth
from .model import GRADES, Found, Module, Rule, Upload
from .reports import Reports
from .wifi import Wifi

MODULES: tuple[Module, ...] = (Wifi(), Bluetooth(), Reports())
RULES: Mapping[str, Rule] = {rule.id: rule for module in MODULES for rule in module.rules}
MODULE_OF: Mapping[str, str] = {rule.id: module.name for module in MODULES for rule in module.rules}
#: To be raised when a rule finds other things than before. Then every upload is looked at again.
RELEASE = 1


def key_of(rule: str, subject: str) -> str:
    """The name of a finding, the same in every index that is made of the same uploads."""
    return hashlib.sha256(f"{rule}\n{subject}".encode()).hexdigest()[:32]


def next_upload(db: sqlite3.Connection) -> Upload | None:
    """The upload that came first of those that were not looked at with these rules."""
    row = db.execute(
        """SELECT upload_id,source_id,source_name,received_at FROM uploads
           WHERE record_count>0 AND NOT EXISTS (SELECT 1 FROM examined
               WHERE examined.upload_id=uploads.upload_id AND release=?)
           ORDER BY received_at LIMIT 1""",
        (RELEASE,),
    ).fetchone()
    if row is None:
        return None
    source = str(row["source_id"] or "")
    return Upload(row["upload_id"], source, str(row["source_name"] or source), row["received_at"])


def new_ones(db: sqlite3.Connection, keys: Iterable[str]) -> list[dict[str, Any]]:
    """Those that rest on one upload and that nobody has said anything about.

    How they are rated, and nothing that was heard (``service/home.py``).
    """
    rows = db.execute(
        """SELECT rule,verdict,severity,impact,quality,confidence,received_at,
           (SELECT source_name FROM finding_said WHERE finding_id=findings.id) AS sender
           FROM findings WHERE key IN (SELECT value FROM json_each(?))
           AND uploads=1 AND status='new' ORDER BY severity DESC,confidence DESC""",
        (json.dumps(sorted(keys)),),
    )
    return [
        {
            **dict(row),
            "title": RULES[row["rule"]].title,
            "severity": GRADES[row["severity"]].value,
            "impact": GRADES[row["impact"]].value,
        }
        for row in rows
        if row["rule"] in RULES
    ]


def count_by_sender(db: sqlite3.Connection) -> dict[str, int]:
    """How many open findings each sender has a part in."""
    rows = db.execute(  # nosemgrep
        "SELECT source_id,count(DISTINCT finding_id) FROM finding_said JOIN findings "
        f"ON findings.id=finding_id WHERE status IN ({_MARKS}) GROUP BY source_id",  # nosec B608
        OPEN,
    )
    return {str(source_id): count for source_id, count in rows}


def count_waiting(db: sqlite3.Connection) -> int:
    row = db.execute(
        """SELECT count(*) FROM uploads WHERE record_count>0 AND NOT EXISTS (SELECT 1
           FROM examined WHERE examined.upload_id=uploads.upload_id AND release=?)""",
        (RELEASE,),
    ).fetchone()
    return int(row[0])


def put(db: sqlite3.Connection, upload: Upload, found: Iterable[Found]) -> set[str]:
    """Store what was found in an upload, instead of what was found in it before.

    Return the keys of the findings that say more now. Nothing is stored of an upload that
    was deleted in the meantime.
    """
    if not db.execute("SELECT 1 FROM uploads WHERE upload_id=?", (upload.id,)).fetchone():
        return set()
    forget_upload(db, upload.id)
    touched: dict[int, str] = {}
    for one in found:
        rule = one.rule
        key = key_of(rule.id, one.subject)
        db.execute(
            """INSERT INTO findings(key,rule,module,technology,subject,verdict,severity,
               impact,quality,confidence,first_at,last_at,received_at,times,uploads,senders,said)
               VALUES(?,?,?,?,?,?,?,?,?,0,'','','',0,0,0,'')
               ON CONFLICT(key) DO UPDATE SET verdict=excluded.verdict,
               severity=excluded.severity,impact=excluded.impact,quality=excluded.quality""",
            (
                *(key, rule.id, MODULE_OF[rule.id], one.technology, one.subject, rule.verdict),
                *(GRADES.index(rule.severity), GRADES.index(rule.impact), rule.quality),
            ),
        )
        number = int(db.execute("SELECT id FROM findings WHERE key=?", (key,)).fetchone()[0])
        db.execute(
            "INSERT OR REPLACE INTO finding_said VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                *(number, upload.id, upload.source_id, upload.source_name, upload.received_at),
                *(one.first, one.last, one.times, rule.sure, one.sure, one.said),
                json.dumps([[reason.text, reason.effect] for reason in one.reasons]),
                json.dumps(dict(one.facts), ensure_ascii=True),
                json.dumps(list(one.observations)),
            ),
        )
        touched[number] = key
    for number in touched:
        _sum_up(db, number)
    db.execute("INSERT OR REPLACE INTO examined VALUES(?,?)", (upload.id, RELEASE))
    return set(touched.values())


def _sum_up(db: sqlite3.Connection, number: int) -> None:
    """Make a finding of what is left of it, or delete it."""
    about = db.execute(
        """SELECT min(first_at),max(last_at),max(received_at),sum(times),count(*),
           count(DISTINCT source_id),max(confidence) FROM finding_said WHERE finding_id=?""",
        (number,),
    ).fetchone()
    if not about[4]:
        db.execute("DELETE FROM findings WHERE id=?", (number,))
        return
    said = db.execute(
        "SELECT said FROM finding_said WHERE finding_id=? ORDER BY last_at DESC LIMIT 1", (number,)
    ).fetchone()[0]
    db.execute(
        """UPDATE findings SET first_at=?,last_at=?,received_at=?,times=?,uploads=?,senders=?,
           confidence=?,said=? WHERE id=?""",
        (*about, said, number),
    )


def said_by(db: sqlite3.Connection, upload_id: str) -> list[int]:
    """The findings that an upload speaks for."""
    rows = db.execute("SELECT finding_id FROM finding_said WHERE upload_id=?", (upload_id,))
    return [int(row[0]) for row in rows]


def forget_upload(db: sqlite3.Connection, upload_id: str) -> None:
    """Take out what an upload said. Findings that rest on nothing else go."""
    those = said_by(db, upload_id)
    db.execute("DELETE FROM finding_said WHERE upload_id=?", (upload_id,))
    for number in those:
        _sum_up(db, number)
    db.execute("DELETE FROM examined WHERE upload_id=?", (upload_id,))


# -- to be read ------------------------------------------------------------------------------

STATUSES = ("new", "acknowledged", "escalated", "dismissed", "false_positive", "trusted")
#: Those that somebody still has to look at or is working on.
OPEN = ("new", "acknowledged", "escalated")
MAX_PAGE_SIZE = 100
MAX_SAID = 200


def _shown(row: sqlite3.Row) -> dict[str, Any]:
    return {
        **{name: row[name] for name in row.keys() if name != "id"},  # noqa: SIM118 - a row
        "title": RULES[row["rule"]].title if row["rule"] in RULES else row["rule"],
        "severity": GRADES[row["severity"]],
        "impact": GRADES[row["impact"]],
    }


def page(
    db: sqlite3.Connection,
    *,
    page: int = 1,
    page_size: int = 50,
    status: str = "open",
    module: str = "",
    severity: str = "",
) -> dict[str, Any]:
    """Findings, the latest first. ``status`` is one of them, ``open`` or ``all``."""
    clauses: list[str] = []
    args: list[str | int] = []
    if status != "all":
        those = OPEN if status == "open" else (status,)
        clauses.append(f"status IN ({','.join('?' * len(those))})")
        args.extend(those)
    if module:
        clauses.append("module=?")
        args.append(module)
    if severity:
        clauses.append("severity=?")
        args.append(GRADES.index(severity))
    where = " AND ".join(clauses) or "1"
    size = max(1, min(MAX_PAGE_SIZE, page_size))
    total = int(
        db.execute(f"SELECT count(*) FROM findings WHERE {where}", args).fetchone()[0]  # nosec B608 nosemgrep
    )
    rows = db.execute(  # nosemgrep
        f"SELECT * FROM findings WHERE {where} ORDER BY last_at DESC,id DESC LIMIT ? OFFSET ?",  # nosec B608
        (*args, size, (max(1, page) - 1) * size),
    ).fetchall()
    return {
        "items": [_shown(row) for row in rows],
        "page": page,
        "page_size": size,
        "total": total,
        "pages": (total + size - 1) // size,
    }


def one(db: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    """A finding with all that explains it."""
    row = db.execute("SELECT * FROM findings WHERE key=?", (key,)).fetchone()
    if row is None:
        return None
    said = db.execute(
        "SELECT * FROM finding_said WHERE finding_id=? ORDER BY last_at DESC LIMIT ?",
        (row["id"], MAX_SAID),
    ).fetchall()
    rule = RULES.get(row["rule"])
    return {
        **_shown(row),
        "could_be": list(rule.could_be) if rule else [],
        "missing": list(rule.missing) if rule else [],
        "said_by": [
            {
                **{
                    name: item[name]
                    for name in (
                        *("upload_id", "source_id", "source_name", "received_at", "first_at"),
                        *("last_at", "times", "begins", "confidence", "said"),
                    )
                },
                "reasons": [
                    {"text": text, "effect": effect} for text, effect in json.loads(item["reasons"])
                ],
                "facts": json.loads(item["facts"]),
                "observations": json.loads(item["observations"]),
            }
            for item in said
        ],
    }


_MARKS = ",".join("?" * len(OPEN))


def count_open(db: sqlite3.Connection) -> dict[str, int]:
    """How many are open, by severity."""
    rows = db.execute(  # nosemgrep
        f"SELECT severity,count(*) FROM findings WHERE status IN ({_MARKS}) GROUP BY severity",  # nosec B608
        OPEN,
    )
    return {str(GRADES[grade]): count for grade, count in rows}


def counts(db: sqlite3.Connection) -> dict[str, Any]:
    """How many there are, by status, and of the open ones by severity and module."""
    modules = db.execute(  # nosemgrep
        f"SELECT module,count(*) FROM findings WHERE status IN ({_MARKS}) GROUP BY module",  # nosec B608
        OPEN,
    )
    return {
        "statuses": dict(
            db.execute("SELECT status,count(*) FROM findings GROUP BY status").fetchall()
        ),
        "severities": count_open(db),
        "modules": dict(modules.fetchall()),
        "waiting": count_waiting(db),
    }


def catalogue() -> list[dict[str, Any]]:
    """Every module with what it needs and what its rules look for."""
    return [
        {
            "name": module.name,
            "title": module.title,
            "radios": list(module.radios),
            "needs": module.needs,
            "rules": [
                {
                    "id": rule.id,
                    "title": rule.title,
                    "verdict": rule.verdict,
                    "severity": rule.severity,
                    "impact": rule.impact,
                    "quality": rule.quality,
                    "sure": rule.sure,
                    "could_be": list(rule.could_be),
                    "missing": list(rule.missing),
                }
                for rule in module.rules
            ],
        }
        for module in MODULES
    ]
