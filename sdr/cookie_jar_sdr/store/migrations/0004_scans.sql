-- Scans. The id sorts by time. The record is the whole job as JSON, and the work is what
-- it consists of, as it was when it began: with that it goes on after a restart.
CREATE TABLE scans (
    job_id TEXT NOT NULL PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices (device_id) ON DELETE CASCADE,
    ended_us INTEGER,
    record TEXT NOT NULL CHECK (json_valid(record)),
    -- Not needed any more once the scan has ended.
    work TEXT CHECK (work IS NULL OR json_valid(work)),
    CHECK ((ended_us IS NULL) = (work IS NOT NULL))
) STRICT;

CREATE INDEX scans_by_device ON scans (device_id, job_id);
CREATE INDEX scans_open ON scans (job_id) WHERE ended_us IS NULL;
