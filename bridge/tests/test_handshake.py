"""Whether the app and the integration can work with each other (ADR-0034)."""

from __future__ import annotations

import pytest

from biscuit_bridge import handshake


def test_a_release_fits_itself():
    assert 1 <= handshake.API_OLDEST <= handshake.API
    assert handshake.fits(handshake.API, handshake.API_OLDEST) == handshake.FITS


@pytest.mark.parametrize("api", [None, "", "1", True, 1.0, 0, -1, [1], {}])
def test_a_half_that_states_no_number_is_older(api):
    assert handshake.fits(api, 1) == handshake.OLDER


@pytest.mark.parametrize("oldest", [None, "", "9", True, 9.0, -1, [9], {}])
def test_an_oldest_that_is_no_number_holds_nothing_back(oldest):
    assert handshake.fits(handshake.API, oldest) == handshake.FITS


def test_the_range_a_later_release_would_set(monkeypatch):
    """Two raises of the number later, with the first version given up."""
    monkeypatch.setattr(handshake, "API", 3)
    monkeypatch.setattr(handshake, "API_OLDEST", 2)
    assert [handshake.fits(api, 1) for api in (1, 2, 3, 4)] == ["older", "yes", "yes", "newer"]
    # What the other half still works with decides too: it may know nothing of this one's.
    assert [handshake.fits(5, oldest) for oldest in (1, 3, 4, 5)] == [
        "newer",
        "newer",
        "behind",
        "behind",
    ]


def test_two_releases_come_to_the_same_answer(monkeypatch):
    """Neither may use the other while Home Assistant says that they do not go together."""

    def seen_by(mine, other):
        monkeypatch.setattr(handshake, "API", mine[0])
        monkeypatch.setattr(handshake, "API_OLDEST", mine[1])
        return handshake.fits(*other) in handshake.APART

    releases = [(api, oldest) for api in range(1, 5) for oldest in range(1, api + 1)]
    for one in releases:
        for other in releases:
            assert seen_by(one, other) == seen_by(other, one), (one, other)
