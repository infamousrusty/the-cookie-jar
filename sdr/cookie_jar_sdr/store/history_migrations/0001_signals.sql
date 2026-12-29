-- What was heard. This is a file of its own, which is not in a backup.

-- The id sorts by time. The record is the whole signal as JSON. Radios and scans are
-- known by name in the other file only.
CREATE TABLE signals (
    event_id TEXT NOT NULL PRIMARY KEY,
    device_id TEXT NOT NULL,
    job_id TEXT,
    frequency_hz INTEGER NOT NULL,
    started_us INTEGER NOT NULL,
    heard_us INTEGER NOT NULL,
    ended_us INTEGER,
    record TEXT NOT NULL CHECK (json_valid(record))
) STRICT;

CREATE INDEX signals_by_device ON signals (device_id, event_id);
CREATE INDEX signals_by_scan ON signals (job_id, event_id);
CREATE INDEX signals_open ON signals (event_id) WHERE ended_us IS NULL;
