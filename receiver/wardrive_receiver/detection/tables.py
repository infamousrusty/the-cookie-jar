"""The tables of the findings in the index (:mod:`store`)."""

from __future__ import annotations

TABLES = {
    "findings": """(
        id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, rule TEXT NOT NULL,
        module TEXT NOT NULL, technology TEXT NOT NULL, subject TEXT NOT NULL,
        verdict TEXT NOT NULL, severity INTEGER NOT NULL, impact INTEGER NOT NULL,
        quality TEXT NOT NULL, confidence REAL NOT NULL, first_at TEXT NOT NULL,
        last_at TEXT NOT NULL, received_at TEXT NOT NULL, times INTEGER NOT NULL,
        uploads INTEGER NOT NULL, senders INTEGER NOT NULL, said TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'new'
    )""",
    "finding_said": """(
        finding_id INTEGER NOT NULL, upload_id TEXT NOT NULL, source_id TEXT NOT NULL,
        source_name TEXT NOT NULL, received_at TEXT NOT NULL, first_at TEXT NOT NULL,
        last_at TEXT NOT NULL, times INTEGER NOT NULL, begins REAL NOT NULL,
        confidence REAL NOT NULL, said TEXT NOT NULL, reasons TEXT NOT NULL, facts TEXT NOT NULL,
        observations TEXT NOT NULL,
        PRIMARY KEY(finding_id, upload_id)
    ) WITHOUT ROWID""",
    "examined": "(upload_id TEXT PRIMARY KEY, release INTEGER NOT NULL) WITHOUT ROWID",
}
INDEXES = {
    # A page of the findings, the latest first, and those that nobody has looked at.
    "idx_finding_last": "findings(last_at)",
    "idx_finding_status_last": "findings(status,last_at)",
    # What an upload said, to take it out again.
    "idx_finding_said_upload": "finding_said(upload_id)",
}
