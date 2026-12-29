"""What the receiver makes of what was heard: findings, each with its reasons.

A **module** looks at one upload after it is in the index, with what was heard before, and
gives what its **rules** found (:mod:`model`). What all uploads say of the same thing is one
**finding** (:mod:`store`), with six values that are never made into one number: how bad it
would be, what it could lead to, how sure the rule is, how good its evidence is, how long it
has gone on, and how many senders heard it for themselves.

A finding is a reason to look, and no verdict. Each says what else it could be and what is
missing to know. Everything here can be worked out again from the archive. Only what people
decide cannot, so that is in a file of its own (:mod:`decisions`).
"""
