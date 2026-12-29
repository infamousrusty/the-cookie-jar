-- What decoders understood. The id sorts by the time at which it arrived here.
CREATE TABLE results (
    result_id TEXT NOT NULL PRIMARY KEY,
    device_id TEXT NOT NULL,
    decoder_id TEXT NOT NULL,
    subject_kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    heard_us INTEGER NOT NULL,
    record TEXT NOT NULL CHECK (json_valid(record))
) STRICT;

CREATE INDEX results_by_device ON results (device_id, result_id);
CREATE INDEX results_by_decoder ON results (decoder_id, result_id);
CREATE INDEX results_by_subject ON results (subject_kind, subject, result_id);
