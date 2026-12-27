"""Every frame the bridge can send, written out.

``fixtures/biscuit_frames.v1.json`` was typed from docs/command-catalogue.md, not
made by the code it checks. For each entry of the catalogue it says what the
command is (passive, active, managing or an attack: ADR-0036), whether it is
written to the audit log, and which arguments make which frame. A frame with a
password in it is ``shown`` without: in the audit log, the log and every answer.

A test here fails when a frame changes, when a command is added or taken away,
and when one changes its class. All three are decisions, so the table is changed
by hand, in the same pull request, with the reason.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from biscuit_bridge.catalogue import ACTIVE, INDEX, PASSIVE, ParamKind
from biscuit_bridge.commands import plan

TABLE = json.loads(
    (Path(__file__).parent / "fixtures" / "biscuit_frames.v1.json").read_text(encoding="utf-8")
)
ENTRIES = TABLE["catalogue"]
CASES = [(key, case) for key, entry in ENTRIES.items() for case in entry["cases"]]


def _run(key: str, args: str) -> dict:
    # Confirmed, and allowed below: what is refused, and where, is the subject of
    # test_interlock_matrix.py.
    return {"command": "run", "key": key, "args": args, "confirm": key}


def test_the_table_and_the_catalogue_hold_the_same_commands():
    assert list(ENTRIES) == list(INDEX), "the same keys, in the catalogue's order"


@pytest.mark.parametrize("key", ENTRIES)
def test_a_command_is_what_the_table_says_it_is(key):
    spec = INDEX[key]
    assert (spec.kind.value, spec.audited) == (ENTRIES[key]["class"], ENTRIES[key]["audited"])


def test_what_a_command_does_fits_its_class():
    """So that the page's "It transmits" and the class cannot tell two stories."""
    for key, spec in INDEX.items():
        assert spec.active or spec.kind is not ACTIVE, key
        assert not (spec.active and spec.kind is PASSIVE), key


@pytest.mark.parametrize(("key", "case"), CASES, ids=[f"{k}-{c['args']}" for k, c in CASES])
def test_the_frame_is_the_one_in_the_table(key, case):
    planned = plan(_run(key, case["args"]), attacks_enabled=True, terms_accepted=True)
    assert planned.ble_command == case["frame"]
    assert planned.shown == case.get("shown", case["frame"])
    assert planned.command == key
    assert planned.audit is ENTRIES[key]["audited"]
    assert planned.is_attack is (ENTRIES[key]["class"] == "attack")


def test_a_password_is_in_the_frame_and_nowhere_else():
    with_one = [key for key, case in CASES if "not-a-password" in case["frame"]]
    takes_one = [
        key for key, s in INDEX.items() if any(p.kind is ParamKind.CREDENTIAL for p in s.params)
    ]
    assert with_one == takes_one == ["portal_remote", "portal_download"]
    for key in with_one:
        [case] = ENTRIES[key]["cases"]
        planned = plan(_run(key, case["args"]), attacks_enabled=True, terms_accepted=True)
        assert "not-a-password" in planned.ble_command
        assert "not-a-password" not in planned.shown + repr(planned)


@pytest.mark.parametrize("key", ENTRIES)
def test_every_argument_a_command_takes_is_in_a_case(key):
    """A parameter, or a word from a fixed list, that no case uses is not checked."""
    frames = [case["frame"] for case in ENTRIES[key]["cases"]]
    for param in INDEX[key].params:
        used = [frame for frame in frames if f"{param.name}=" in frame.replace(":", ",", 2)]
        assert used, f"{key}: no case with {param.name}"
        for word in param.allowed or ():
            assert any(f"{param.name}={word}" in f.split(":", 2)[2].split(",") for f in used), (
                f"{key}: no case with {param.name}={word}"
            )


@pytest.mark.parametrize(
    "row", TABLE["named"], ids=lambda row: "-".join(str(value) for value in row["command"].values())
)
def test_the_named_scan_commands_make_the_frame_in_the_table(row):
    planned = plan(row["command"])
    assert planned.ble_command == planned.shown == row["frame"]
    assert (planned.audit, planned.is_attack) == (False, False)
