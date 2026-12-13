"""Regression tests for keeping Receiver registry I/O off HA's event loop."""

from __future__ import annotations

import asyncio

from wardrive_receiver import classification as classification_module
from wardrive_receiver import database as database_module
from wardrive_receiver import enrichment as enrichment_module


class ExecutorHass:
    """Minimal Home Assistant executor facade backed by a real worker thread."""

    async def async_add_executor_job(self, target, *args):
        return await asyncio.to_thread(target, *args)


def test_malformed_offline_registry_fails_closed(tmp_path) -> None:
    bad_csv = tmp_path / "broken.csv"
    bad_csv.write_bytes(b"prefix,vendor\n\xff\xfe\n")
    assert enrichment_module._csv_rows(bad_csv) == []


def test_oversized_classification_rules_fail_closed(tmp_path) -> None:
    oversized = tmp_path / "oversized-rules.json"
    oversized.write_bytes(b" " * (classification_module.MAX_RULE_FILE_BYTES + 1))
    assert classification_module.load_rules(oversized) == []


def test_database_constructor_rejects_event_loop_thread(tmp_path) -> None:
    async def construct_on_loop() -> None:
        import pytest

        with pytest.raises(RuntimeError, match="blocking I/O"):
            database_module.WardriveDatabase(tmp_path / "must-not-open-on-loop.sqlite")

    asyncio.run(construct_on_loop())
