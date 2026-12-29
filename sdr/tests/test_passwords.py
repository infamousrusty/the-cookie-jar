"""Password hashes and the limits of guessing."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.controller import passwords
from cookie_jar_sdr.controller.attempts import PER_ADDRESS, WINDOW_S, Attempts
from cookie_jar_sdr.controller.passwords import Passwords, refuse_weak

GOOD = "correct horse battery staple"


@pytest.fixture
def real_cost(monkeypatch):
    """The suite runs with a cheap hash; here it is the one that is shipped."""
    monkeypatch.setattr(passwords, "_NOW", (passwords._LOG_N, passwords._R, passwords._P))


def test_the_shipped_hash_is_scrypt_as_owasp_gives_it(real_cost):
    stored = passwords._hash(GOOD)
    name, log_n, r, p, salt, _ = stored.split("$")
    assert (name, log_n, r, p) == ("scrypt", "15", "8", "3")
    assert passwords._matches(GOOD, stored)
    assert not passwords._matches(GOOD + "x", stored)
    assert passwords._hash(GOOD).split("$")[4] != salt


def test_the_hash_is_that_of_the_standard_library():
    # RFC 7914, section 12, second vector: guards the order of the parameters.
    wanted = hashlib.scrypt(b"password", salt=b"NaCl", n=1024, r=8, p=16, dklen=32)
    assert passwords._derive("password", b"NaCl", 10, 8, 16) == wanted
    assert wanted.hex().startswith("fdbabe1c9d3472007856e7190d01e9fe")


def test_the_same_characters_typed_in_another_way():
    stored = passwords._hash("Zürich ist eine Stadt")
    assert passwords._matches("Zu\u0308rich ist eine Stadt", stored)


@pytest.mark.parametrize(
    "password",
    [
        "tiny",
        "fourteen chars",
        "aaaaaaaaaaaaaaaaaaaa",
        "abababababababababab",
        "123456789012345",
        "0987654321098765",
        "qwertyuiopasdfghjkl",
        "abcdefghijklmnopq",
        "alexalexalexalexalex",
        "the-cookie-jar!!!",
        "passwordpassword",
        "Alex.Password.Admin!",
    ],
)
def test_passwords_that_anybody_would_try(password):
    with pytest.raises(ContractError) as refused:
        refuse_weak(password, "alex")
    assert refused.value.code == "weak_password"
    assert password not in str(refused.value)


@pytest.mark.parametrize(
    "password",
    [
        GOOD,
        "fifteen letters",
        "Übergrößenträger",
        "".join(map(chr, range(0x1F400, 0x1F40F))),
        "!@#$%^&*()_+-=[]",
    ],
)
def test_passwords_that_are_long_enough(password):
    refuse_weak(password, "alex")


def test_two_hashes_at_once_and_a_short_queue(monkeypatch):
    async def check() -> None:
        keeper = Passwords()
        try:
            wanted = passwords._AT_ONCE + passwords._WAITING
            answers = await asyncio.gather(
                *(keeper.matches(GOOD, None) for _ in range(wanted + 3)), return_exceptions=True
            )
            refused = [a for a in answers if isinstance(a, ContractError)]
            assert [a.code for a in refused] == ["too_many_attempts"] * 3
            assert answers.count(False) == wanted
            assert await keeper.matches(GOOD, None) is False
        finally:
            keeper.close()

    asyncio.run(check())


def test_nobody_has_no_password():
    async def check() -> None:
        keeper = Passwords()
        try:
            keeper._nobody = await keeper.hash(GOOD)
            assert await keeper.matches(GOOD, keeper._nobody) is True
            assert await keeper.matches(GOOD, None) is False
        finally:
            keeper.close()

    asyncio.run(check())


class Clock:
    now = 1_000.0

    def __call__(self) -> float:
        return self.now


def test_an_address_is_closed_and_opens_by_itself():
    clock = Clock()
    attempts = Attempts(clock)
    for number in range(PER_ADDRESS):
        clock.now += 1
        attempts.begin("192.0.2.1", f"name{number}")
    with pytest.raises(ContractError) as refused:
        attempts.begin("192.0.2.1", "alex")
    assert refused.value.wait_s == round(WINDOW_S - PER_ADDRESS + 1)
    attempts.begin("192.0.2.2", "alex")
    clock.now += refused.value.wait_s
    attempts.begin("192.0.2.1", "alex")


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", True),
        ("2001:db8:1:2::1", "2001:db8:1:3::1", False),
        ("::ffff:192.0.2.1", "192.0.2.1", True),
        ("", "", True),
    ],
)
def test_what_counts_as_one_address(first, second, same):
    attempts = Attempts(Clock())
    for _ in range(PER_ADDRESS):
        attempts.begin(first, "x")
    if same:
        with pytest.raises(ContractError):
            attempts.begin(second, "x")
    else:
        attempts.begin(second, "x")


def test_an_account_answers_more_slowly_and_is_never_closed():
    attempts = Attempts(Clock())
    delays = [attempts.begin(f"192.0.2.{number}", "alex") for number in range(100)]
    assert delays[:5] == [0.0] * 5
    assert delays[5:10] == [0.25, 0.5, 1.0, 2.0, 4.0]
    assert set(delays[10:]) == {4.0}
    assert attempts.begin("198.51.100.1", "somebody-else") == 0.0
    # The right password ends the slowness, and does not count for the address.
    attempts.succeeded("192.0.2.1", "alex")
    assert attempts.begin("192.0.2.1", "alex") == 0.0


def test_good_attempts_do_not_close_an_address():
    attempts = Attempts(Clock())
    for _ in range(PER_ADDRESS * 3):
        attempts.begin("192.0.2.1", "alex")
        attempts.succeeded("192.0.2.1", "alex")


def test_what_is_remembered_has_a_limit(monkeypatch):
    from cookie_jar_sdr.controller import attempts as module

    monkeypatch.setattr(module, "_REMEMBERED", 50)
    attempts = Attempts(Clock())
    for number in range(500):
        attempts.begin(f"10.0.{number // 250}.{number % 250}", f"name{number}")
    assert len(attempts._addresses._times) == len(attempts._accounts._times) == 50
