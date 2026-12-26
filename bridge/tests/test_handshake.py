"""Whether the app and the integration can work with each other (ADR-0034)."""

from __future__ import annotations

import pytest

from biscuit_bridge import handshake


def test_a_release_fits_itself():
    assert 1 <= handshake.API_OLDEST <= handshake.API
    assert handshake.fits(handshake.API) == handshake.FITS


@pytest.mark.parametrize("api", [None, "", "1", True, 1.0, 0, -1, [1], {}])
def test_a_half_that_states_no_number_is_older(api):
    assert handshake.fits(api) == handshake.OLDER


def test_the_range_a_later_release_would_set(monkeypatch):
    """Two raises of the number later, with the first version given up."""
    monkeypatch.setattr(handshake, "API", 3)
    monkeypatch.setattr(handshake, "API_OLDEST", 2)
    assert [handshake.fits(api) for api in (1, 2, 3, 4)] == ["older", "yes", "yes", "newer"]
