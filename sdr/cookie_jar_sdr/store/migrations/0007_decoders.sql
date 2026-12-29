-- Decoders, as an administrator has set them up. The record is the whole of it as JSON. How
-- a decoder is at the moment is not stored.
CREATE TABLE decoders (
    decoder_id TEXT NOT NULL PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices (device_id) ON DELETE CASCADE,
    record TEXT NOT NULL CHECK (json_valid(record))
) STRICT;

CREATE INDEX decoders_by_device ON decoders (device_id);

-- Keys that this installation has made for itself. They are in a backup, or nothing that was
-- hashed with them could be recognised again.
CREATE TABLE own_keys (
    name TEXT NOT NULL PRIMARY KEY,
    value BLOB NOT NULL CHECK (length(value) = 32)
) STRICT;
