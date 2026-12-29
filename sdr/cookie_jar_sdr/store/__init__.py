"""The database. Only ``controller`` opens it."""

from __future__ import annotations

from .database import Database, History, StoreError
from .migrate import SCHEMA_VERSION

__all__ = ["SCHEMA_VERSION", "Database", "History", "StoreError"]
