"""Ids and error codes, which others keep and compare."""

from __future__ import annotations

import re
import time

import pytest

from cookie_jar_sdr.contracts import ERROR_CODES, ContractError, IdKind, first_id, ids, new_id
from cookie_jar_sdr.contracts.errors import CODE_RE

#: Every code that a release has contained, in order. A code is never renamed,
#: removed or given another meaning, so this list only grows at its end.
RELEASED = ("bad_frame", "bad_record", "newer_schema", "not_offered", "out_of_range")


def test_error_codes_only_grow():
    assert tuple(ERROR_CODES)[: len(RELEASED)] == RELEASED


def test_error_codes_follow_the_grammar():
    for code, meaning in ERROR_CODES.items():
        assert CODE_RE.match(code)
        assert meaning.endswith(".")


def test_an_unknown_code_is_a_mistake_in_the_program():
    with pytest.raises(ValueError, match="unknown error code"):
        ContractError("no_such_code")
    assert str(ContractError("bad_frame")) == "bad_frame"


@pytest.mark.parametrize("kind", list(IdKind))
def test_an_id_names_its_kind_and_no_other(kind):
    value = new_id(kind)
    matching = [other for other in IdKind if re.search(ids.pattern(other), value)]
    assert matching == [kind]
    assert not re.search(ids.pattern(kind), value + "\n")


def test_ids_are_not_repeated():
    made = {new_id(kind) for kind in IdKind for _ in range(2_000)}
    assert len(made) == 2_000 * len(IdKind)


#: Sorted by time. An id of any other kind must say nothing about its age.
HAPPENS = {
    *(IdKind.SESSION, IdKind.LEASE, IdKind.JOB, IdKind.EVENT),
    *(IdKind.RESULT, IdKind.RECORDING, IdKind.AUDIT, IdKind.SIGN_IN),
}


@pytest.mark.parametrize("kind", list(IdKind))
def test_which_ids_sort_by_time(kind):
    made = [new_id(kind) for _ in range(100)]
    assert (made == sorted(made)) is (kind in HAPPENS)


def test_things_that_happen_sort_by_time(monkeypatch):
    events = [new_id(IdKind.EVENT) for _ in range(1_000)]
    assert events == sorted(events)
    # The clock of a Raspberry Pi can jump back when it first hears the time.
    monkeypatch.setattr(time, "time_ns", lambda: 0)
    assert new_id(IdKind.EVENT) > events[-1]


def test_the_age_of_an_id_can_be_compared(monkeypatch):
    now_ms = time.time_ns() // 1_000_000
    event = new_id(IdKind.EVENT)
    assert first_id(IdKind.EVENT, now_ms) <= event < first_id(IdKind.EVENT, now_ms + 60_000)
    assert re.search(ids.pattern(IdKind.EVENT), first_id(IdKind.EVENT, now_ms))
    assert first_id(IdKind.EVENT, -1) == "e_" + "0" * 26


def test_things_that_stay_say_nothing_about_their_age():
    first, second = (sorted(new_id(IdKind.DEVICE) for _ in range(200)) for _ in range(2))
    assert first[0] < second[-1] and second[0] < first[-1]
