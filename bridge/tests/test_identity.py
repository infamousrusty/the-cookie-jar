"""Key handling for the hashed MAC mode.

The key is what makes a pseudonym irreversible for anyone who can enumerate
the 2^48 MAC space, so a stored value is used only if it is exactly what this
project generates: hex, and long enough.
"""

from __future__ import annotations

import pytest

from biscuit_bridge.identity import (
    GENERATED_KEY_BYTES,
    MIN_KEY_BYTES,
    MacMode,
    generate_key_hex,
    key_from_hex,
    pseudonymise,
)

MAC = "AA:BB:CC:DD:EE:FF"


def test_a_generated_key_is_random_hex_of_the_full_size():
    first, second = generate_key_hex(), generate_key_hex()
    assert first != second
    assert len(bytes.fromhex(first)) == GENERATED_KEY_BYTES == 32
    assert first == first.lower()


def test_a_generated_key_round_trips_and_hashes():
    key_hex = generate_key_hex()
    key = key_from_hex(key_hex)
    assert key == bytes.fromhex(key_hex)
    assert len(pseudonymise(MAC, MacMode.HASHED, key)) == 24


def test_the_shortest_accepted_key_is_the_documented_minimum():
    assert MIN_KEY_BYTES == 16
    assert key_from_hex("ab" * MIN_KEY_BYTES) == b"\xab" * MIN_KEY_BYTES
    assert key_from_hex("ab" * (MIN_KEY_BYTES - 1)) is None


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "",
        "not hex at all",
        "abc",  # odd length
        "zz" * 32,
        12345,
        b"ab" * 32,  # bytes, not the stored text form
        ["ab" * 32],
    ],
)
def test_anything_that_is_not_a_usable_hex_key_is_no_key(stored):
    assert key_from_hex(stored) is None


def test_hashed_mode_refuses_a_key_one_byte_short():
    with pytest.raises(ValueError, match=f">= {MIN_KEY_BYTES} bytes"):
        pseudonymise(MAC, MacMode.HASHED, b"k" * (MIN_KEY_BYTES - 1))
    assert pseudonymise(MAC, MacMode.HASHED, b"k" * MIN_KEY_BYTES)
