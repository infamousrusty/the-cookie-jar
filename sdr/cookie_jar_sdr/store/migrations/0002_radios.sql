-- Nodes, enrolments, radios and sessions.

-- Numbers that only rise. ``term`` counts the starts of the controller.
CREATE TABLE counters (
    name TEXT NOT NULL PRIMARY KEY,
    value INTEGER NOT NULL
) STRICT;

CREATE TABLE nodes (
    node_id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('local', 'remote')),
    admission TEXT NOT NULL CHECK (admission IN ('pending', 'admitted', 'revoked')),
    secret BLOB UNIQUE CHECK (secret IS NULL OR length(secret) = 32),
    software TEXT NOT NULL DEFAULT '',
    machine TEXT NOT NULL DEFAULT '',
    created_us INTEGER NOT NULL,
    seen_us INTEGER
) STRICT;

CREATE TABLE enrolments (
    secret BLOB NOT NULL PRIMARY KEY CHECK (length(secret) = 32),
    name TEXT NOT NULL,
    expires_us INTEGER NOT NULL
) STRICT;

CREATE TABLE devices (
    device_id TEXT NOT NULL PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes (node_id) ON DELETE CASCADE,
    -- What was found last, as a JSON object: transport, product, serial, place and more.
    found TEXT NOT NULL CHECK (json_valid(found)),
    service TEXT NOT NULL CHECK (service IN ('found', 'enabled', 'disabled')),
    driver TEXT NOT NULL,
    name TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    antenna TEXT NOT NULL DEFAULT '',
    capabilities TEXT CHECK (capabilities IS NULL OR json_valid(capabilities)),
    created_us INTEGER NOT NULL,
    seen_us INTEGER
) STRICT;

CREATE INDEX devices_by_node ON devices (node_id);

-- The id sorts by time. The record is the whole session as JSON.
CREATE TABLE sessions (
    session_id TEXT NOT NULL PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices (device_id) ON DELETE CASCADE,
    started_us INTEGER NOT NULL,
    ended_us INTEGER,
    record TEXT NOT NULL CHECK (json_valid(record))
) STRICT, WITHOUT ROWID;

CREATE INDEX sessions_by_device ON sessions (device_id, session_id);
CREATE INDEX sessions_open ON sessions (session_id) WHERE ended_us IS NULL;
