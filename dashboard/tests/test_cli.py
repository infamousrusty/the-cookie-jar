"""The command line, on a kept snapshot and with settings that cannot hold."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from project_dashboard import __main__ as cli
from project_dashboard import build, server
from project_dashboard.model import Snapshot, Source


def run(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> int:
    monkeypatch.setattr(sys, "argv", ["project_dashboard", *arguments])
    return cli.main()


def test_the_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    page = tmp_path / "page.html"
    assert run(monkeypatch, "export", str(page)) == 1
    assert "collect" in capsys.readouterr().err

    async def collected(*_: object) -> Snapshot:
        sources = [Source("a", "A", "m"), Source("b", "B", "m", "unavailable", "No answer.")]
        return Snapshot(
            "2026-12-28T00:00:00Z", "c", {"repository": "a/b", "name": "x"}, {}, sources
        )

    monkeypatch.setattr(build, "collect", collected)
    assert run(monkeypatch, "collect") == 0
    told = capsys.readouterr().out
    assert "b: No answer." in told and "1 of 2 sources read." in told
    assert run(monkeypatch, "export", str(page)) == 0
    assert "Content-Security-Policy" in page.read_text()
    assert run(monkeypatch, "sbom", str(tmp_path / "bill.json")) == 0
    assert json.loads((tmp_path / "bill.json").read_text())["specVersion"] == "1.6"
    monkeypatch.setattr(server, "run", lambda *_: 0)
    assert run(monkeypatch, "serve") == 0


def test_wrong_settings_are_one_line_and_exit_78(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "c.toml"
    file.write_text('[server]\nhost = "0.0.0.0"')
    assert run(monkeypatch, "--config", str(file), "serve") == 78
    told = capsys.readouterr().err
    assert told.startswith("error: server.host") and "Traceback" not in told
