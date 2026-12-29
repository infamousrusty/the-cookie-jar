"""The numbers for Prometheus: what they say, to whom, and in what form."""

from __future__ import annotations

import re

from bench import platform, run, until
from test_recordings import asked, studio
from test_sound import FIRST

from cookie_jar_sdr.controller.metrics import _Family, in_words

_LINE = re.compile(
    r'(?P<name>[a-z_]+)(?:\{(?P<labels>(?:[a-z]+="(?:[^"\\\n]|\\["\\n])*",?)+)\})? (?P<value>\S+)'
)


def numbers(text: str) -> dict[str, list[tuple[str, float]]]:
    """All samples by name, after a look at the form."""
    assert text.endswith("\n")
    found: dict[str, list[tuple[str, float]]] = {}
    known = set[str]()
    for line in text.splitlines():
        if line.startswith("#"):
            _, word, name, *rest = line.split(" ")
            assert rest, line
            if word == "TYPE":
                assert name not in known, "one family is one block"
                assert rest[0] == ("counter" if name.endswith("_total") else "gauge"), line
                known.add(name)
            continue
        match = _LINE.fullmatch(line)
        assert match, line
        assert match["name"] in known, line
        found.setdefault(match["name"], []).append((match["labels"] or "", float(match["value"])))
    return found


def test_the_numbers_of_an_open_radio_and_a_recording():
    async def check() -> None:
        async with studio() as (p, _, desk, rec, _one):
            await rec.begin(asked(FIRST, longest_s=30))

            async def written():
                got = numbers((await p.ask("metrics.read", cookie=desk.cookie)).data)
                there = got["cookie_jar_sdr_recordings_bytes"][0][1] > 10_000
                return got if there and "cookie_jar_sdr_radio_level_dbfs" in got else None

            got = await until(written)
            who = desk.places["device_id"]
            for name, value in (("connected", 1), ("open", 1), ("overload", 0)):
                [(labels, there)] = got[f"cookie_jar_sdr_radio_{name}"]
                assert f'radio="{who}"' in labels
                assert there == value, name
            assert -120 < got["cookie_jar_sdr_radio_level_dbfs"][0][1] < 0
            assert got["cookie_jar_sdr_recordings_running"] == [("", 1)]
            assert got["cookie_jar_sdr_recordings_limit_bytes"] == [("", 2_000 * 1024**2)]
            assert got["cookie_jar_sdr_disk_free_bytes"][0][1] > 0
            assert all(value == 0 for _, value in got["cookie_jar_sdr_scans"])
            assert "cookie_jar_sdr_decoder_running" not in got, "there is no decoder"

    run(check())


def test_a_program_reads_them_with_a_token_and_nobody_without():
    async def check() -> None:
        async with platform() as p:
            admin = await p.administrator()
            made = await p.ask("tokens.create", {"name": "Prometheus"}, cookie=admin)
            got = await p.ask("metrics.read", token=made.data["secret"])
            assert got.status == 200
            assert got.headers["Content-Type"].startswith("text/plain; version=0.0.4")
            assert got.headers["Cache-Control"] == "no-store"
            assert numbers(got.data)["cookie_jar_sdr_info"][0][1] == 1
            assert "cookie_jar_sdr_radio_open" not in numbers(got.data)
            assert (await p.ask("metrics.read")).code == "not_signed_in"

    run(check())


def test_a_name_cannot_break_the_form():
    text = in_words([_Family("a", "gauge", "It", [({"name": 'a"b\\c\nd'}, 1.5), ({}, True)])])
    assert text.splitlines()[2:] == [
        r'cookie_jar_sdr_a{name="a\"b\\c\nd"} 1.5',
        "cookie_jar_sdr_a 1",
    ]
