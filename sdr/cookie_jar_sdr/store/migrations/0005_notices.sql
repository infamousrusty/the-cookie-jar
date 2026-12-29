-- Notices that an administrator has accepted. The name of whoever did it is kept as it was
-- then, because the account can be removed.
CREATE TABLE notices (
    name TEXT NOT NULL PRIMARY KEY,
    version INTEGER NOT NULL CHECK (version > 0),
    accepted_us INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    user_name TEXT NOT NULL
) STRICT;
