-- Accounts, sign-ins, tokens, settings and the audit log.
-- Times are microseconds since 1970, UTC. Secrets are kept as SHA-256 only: they
-- are 256 random bits, so a hash without salt cannot be searched.

CREATE TABLE users (
    user_id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'administrator')),
    password TEXT NOT NULL,
    disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
    created_us INTEGER NOT NULL,
    used_us INTEGER
) STRICT;

CREATE TABLE sign_ins (
    sign_in_id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    secret BLOB NOT NULL UNIQUE CHECK (length(secret) = 32),
    created_us INTEGER NOT NULL,
    used_us INTEGER NOT NULL,
    expires_us INTEGER NOT NULL,
    proved_us INTEGER NOT NULL
) STRICT;

CREATE INDEX sign_ins_by_user ON sign_ins (user_id);

CREATE TABLE tokens (
    token_id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'administrator')),
    secret BLOB NOT NULL UNIQUE CHECK (length(secret) = 32),
    created_us INTEGER NOT NULL,
    used_us INTEGER,
    expires_us INTEGER NOT NULL
) STRICT;

CREATE INDEX tokens_by_user ON tokens (user_id);

CREATE TABLE settings (
    name TEXT NOT NULL PRIMARY KEY,
    value TEXT NOT NULL CHECK (json_valid(value))
) STRICT;

-- The id sorts by time, so it is the key and the order at once.
CREATE TABLE audit (
    audit_id TEXT NOT NULL PRIMARY KEY,
    at_us INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    object_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    code TEXT,
    address TEXT NOT NULL
) STRICT, WITHOUT ROWID;
