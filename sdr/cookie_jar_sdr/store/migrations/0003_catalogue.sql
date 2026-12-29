-- Bookmarks, band plans and scan profiles.

CREATE TABLE catalogue (
    record_id TEXT NOT NULL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('bookmark', 'band_plan', 'scan_profile')),
    record TEXT NOT NULL CHECK (json_valid(record))
) STRICT;

CREATE INDEX catalogue_by_kind ON catalogue (kind);

-- What needs what: a scan profile its bookmarks.
CREATE TABLE catalogue_uses (
    record_id TEXT NOT NULL REFERENCES catalogue (record_id) ON DELETE CASCADE,
    uses_id TEXT NOT NULL REFERENCES catalogue (record_id) ON DELETE RESTRICT,
    PRIMARY KEY (record_id, uses_id)
) STRICT, WITHOUT ROWID;

CREATE INDEX catalogue_used ON catalogue_uses (uses_id);
