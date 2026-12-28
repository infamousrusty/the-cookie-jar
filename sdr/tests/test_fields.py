"""What a result can say, for every field and every name that there is."""

from __future__ import annotations

import math

import pytest

from cookie_jar_sdr.contracts import IdMode
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.kinds.fields import _LOOKS, _NAMES, can_be, is_a_name


def test_every_field_and_every_plain_name_has_a_look():
    subjects = [(k, s) for k, kind in KINDS.items() for s in kind.published.subjects]
    assert {field for _, subject in subjects for field in subject.fields} == set(_LOOKS)
    plain = {(kind, s.kind) for kind, s in subjects if s.id_mode is IdMode.PLAIN}
    assert plain == set(_NAMES)


@pytest.mark.parametrize("field", sorted(_LOOKS))
def test_no_field_takes_a_sentence_or_what_is_no_number(field):
    for value in ("MEET ME AT NINE", "", "<b>", "x\n", math.nan, math.inf, -1e300, 1e300):
        assert not can_be(field, value)


@pytest.mark.parametrize(
    ("field", "right", "wrong"),
    [
        ("temperature_c", -40.5, "MEET_ME"),
        ("altitude_ft", 38_000, True),
        ("on_ground", True, 1),
        ("call_sign", "BAW123", "TOOLONG12"),
        ("squawk", "7700", "7800"),
        ("sort", "weather", "secret"),
        ("symbol", "weather-station", "Car"),
        ("bandwidth_hz", 125_000, 5),
    ],
)
def test_what_a_field_can_say(field, right, wrong):
    assert can_be(field, right)
    assert not can_be(field, wrong)


@pytest.mark.parametrize(
    ("kind", "subject", "right", "wrong"),
    [
        ("adsb", "aircraft", "4ca1fa", "MEET_ME_AT_THE_PUB"),
        ("ais", "ship", "235012345", "23501234"),
        ("aprs", "station", "M0ABC-9", "m0abc"),
        ("rtl433", "sensor", None, "Thermo:1"),
    ],
)
def test_how_something_can_be_called(kind, subject, right, wrong):
    assert right is None or is_a_name(kind, subject, right)
    assert not is_a_name(kind, subject, wrong)


def test_a_field_that_is_not_known_can_say_nothing():
    assert not can_be("password", "x")
