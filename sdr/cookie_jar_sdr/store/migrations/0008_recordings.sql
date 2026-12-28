-- Recordings. The files lie beside the database, each with the id of its row as its name. The
-- row stays for as long as the audit log does, and says until then that there was one.
CREATE TABLE recordings (
    recording_id TEXT NOT NULL PRIMARY KEY,
    device_id TEXT NOT NULL,
    -- Who has started it. Nobody, if it was a scan.
    user_id TEXT,
    started_us INTEGER NOT NULL,
    -- When the file is deleted at the latest. Nothing, once it is.
    delete_us INTEGER,
    record TEXT NOT NULL CHECK (json_valid(record))
) STRICT, WITHOUT ROWID;

CREATE INDEX recordings_to_delete ON recordings (delete_us) WHERE delete_us IS NOT NULL;

-- Who has started it: nobody records by way of a scan who may not record.
ALTER TABLE scans ADD COLUMN user_id TEXT;
