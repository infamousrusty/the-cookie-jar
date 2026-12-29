"""The service that decides: accounts, rights, settings, the audit log.

It is the only one that opens the database, and it has no port. Later parts add
the radios and their leases.
"""
