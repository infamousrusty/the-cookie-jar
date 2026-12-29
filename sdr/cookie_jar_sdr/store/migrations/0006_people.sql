-- Whose account it is, by the id that Home Assistant has for a person. Only where people
-- come in through Home Assistant.
CREATE TABLE people (
    person_id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE REFERENCES users (user_id) ON DELETE CASCADE
) STRICT;
