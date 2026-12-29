"""What the programs print, as strangers can make it look."""

from __future__ import annotations

import json
import random

import msgspec
import pytest
from decoding import channel_of

from cookie_jar_sdr.contracts import decode, encode
from cookie_jar_sdr.decoders import aprs
from cookie_jar_sdr.decoders.readers import READERS
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.link.decoders import Reading


@pytest.fixture
def reader(tmp_path):
    return lambda kind: READERS[kind](channel_of(kind), tmp_path)


def read(one, **said):
    return list(one.line(json.dumps(said).encode()))


def as_reading(fact):
    """It fits into a message, whatever is in it."""
    reading = Reading(
        subject_kind=fact.subject_kind,
        subject=fact.subject,
        heard_us=0,
        frequency_hz=fact.frequency_hz,
        level_dbfs=fact.level_dbfs,
        fields=fact.fields,
        text_length=fact.text_length,
    )
    return decode(Reading, encode(reading))


def test_every_kind_has_a_reader_and_every_reader_a_kind():
    assert READERS.keys() == KINDS.keys()


@pytest.mark.parametrize("kind", READERS)
def test_nothing_that_is_printed_does_any_harm(kind, reader, tmp_path):
    """Lines like those of the program with something else in them, and pure noise."""
    chance, one = random.Random(kind), reader(kind)
    known = {s.kind: set(s.fields) for s in KINDS[kind].published.subjects}
    names = [
        *("model", "id", "channel", "rssi", "battery_ok", "temperature_C", "humidity", "type"),
        *("mmsi", "lat", "lon", "speed", "course", "heading", "shipname", "callsign", "draught"),
        *("to_bow", "to_stern", "to_port", "status_text", "signalpower", "wind_max_km_h"),
        *("tail", "label", "block_id", "text", "level", "strike_count"),
        *("spreading_factor", "bandwidth_hz", "offset_hz"),
        *("hex", "seen", "seen_pos", "flight", "alt_baro", "gs", "track", "squawk"),
    ]
    values = [
        *(None, True, False, 0, 1, 5, 24, -1, 235012345, 10**30, 1e308, -1e-300, 0.05),
        *("", "NaN", "a" * 100, "\0\n\x1b[31m", "<b>", "é" * 50, "adsb_icao", "TPMS", "ground"),
        *([], [1], {}, {"a": 1}, [[]] * 9),
    ]
    usual = {
        "adsb": {"hex": "4ca123", "type": "adsb_icao", "seen": 0.2},
        "ais": {"type": 5, "mmsi": 235012345},
        "lora": {"spreading_factor": 7, "bandwidth_hz": 125_000, "offset_hz": 0},
    }.get(kind, {})
    seen = 0
    for _ in range(4000):
        some = usual | {name: chance.choice(values) for name in chance.sample(names, 14)}
        line = json.dumps(some).encode()
        if kind == "adsb":
            (tmp_path / "aircraft.json").write_text(json.dumps({"aircraft": [some, 7]}))
        if chance.random() < 0.2:
            cut = chance.randrange(len(line))
            line = line[:cut] + chance.randbytes(9) + line[cut:]
        if kind == "aprs":
            sort = bytes([chance.choice(b"!=/@`';)_")])
            line = b"APRS: N0CALL>APRS:" + sort + chance.randbytes(30)
        for fact in (*one.line(line), *one.look(), *one.line(chance.randbytes(60))):
            seen += 1
            as_reading(fact)
            assert fact.fields.keys() <= known[fact.subject_kind]
    assert seen > 20


def test_of_what_belongs_to_somebody_only_the_model_is_told(reader):
    one = reader("rtl433")
    tyre = {"type": "TPMS", "model": "Tyre-X", "id": "abcdef", "temperature_C": 21}
    for said in (
        tyre,
        {"model": "Tyre-Y", "id": "123", "pressure_kPa": 220, "temperature_C": 21},
        {"model": "Tyre-Z", "id": "123", "pressure_PSI": 32, "temperature_C": 21},
        {"model": "Key-Fob", "id": 77, "code": "a1b2", "button": 3},
        {"model": "Door", "id": 5, "opened": 1, "battery_ok": 1},
    ):
        [fact] = read(one, **said)
        assert (fact.subject_kind, fact.subject) == ("device", "")
        assert fact.fields == {"model": said["model"]}
    assert read(one, id=5, temperature_C=20) == []


def test_a_weather_station(reader):
    [fact] = read(
        reader("rtl433"),
        model="Station",
        id=5,
        channel="A",
        battery_ok=0,
        temperature_C=-12.34,
        humidity=101,
        wind_avg_km_h=36,
        wind_max_m_s=12.34,
        rain_mm=float("inf"),
    )
    assert fact.subject == "Station:5:A"
    # What cannot be is left out.
    assert fact.fields == {
        "model": "Station",
        "channel": "A",
        "battery_ok": False,
        "temperature_c": -12.3,
        "wind_m_s": 10.0,
        "gust_m_s": 12.3,
    }


def test_aircraft_that_do_not_say_where_they_are_are_left_out(reader, tmp_path):
    def looked(*aircraft):
        (tmp_path / "aircraft.json").write_text(json.dumps({"aircraft": aircraft}))
        return list(reader("adsb").look())

    assert list(reader("adsb").look()) == []
    plane = {"hex": "4ca123", "type": "adsb_icao", "seen": 0.2, "gs": 440.4}
    assert looked({**plane, "type": "mode_s"}, {**plane, "seen": 9}, {"type": "adsb_icao"}) == []
    [fact] = looked({**plane, "lat": 51.5, "lon": -0.4, "seen_pos": 1.0, "alt_baro": "ground"})
    assert fact.fields == {
        "on_ground": True,
        "speed_kn": 440.4,
        "latitude": 51.5,
        "longitude": -0.4,
    }
    # The place where it was before is no news.
    [fact] = looked({**plane, "lat": 51.5, "lon": -0.4, "seen_pos": 30})
    assert fact.fields == {"speed_kn": 440.4}
    (tmp_path / "aircraft.json").write_text("{")
    assert list(reader("adsb").look()) == []


def test_ships_and_stations(reader):
    one = reader("ais")
    [ship] = read(
        one,
        type=5,
        mmsi=235012345,
        shipname="EXAMPLE ONE",
        callsign="2ABC3",
        shiptype_text="Cargo",
        to_bow=100,
        to_stern=20,
        to_port=8,
        to_starboard=9,
        draught=5.4,
        channel="A",
    )
    assert ship.fields == {
        **{"name": "EXAMPLE_ONE", "call_sign": "2ABC3", "ship_type": "Cargo"},
        **{"length_m": 120, "width_m": 17, "draught_m": 5.4},
    }
    [buoy] = read(one, type=21, mmsi=992351000, name="BUOY 4", lat=50.0, lon=-1.0, speed=3)
    assert (buoy.subject_kind, buoy.frequency_hz) == ("station", None)
    assert buoy.fields == {"name": "BUOY_4", "latitude": 50.0, "longitude": -1.0}
    # Not known, or a message from one to another.
    assert read(one, type=1, mmsi=235012345, lat=91.0, lon=181.0, speed=102.3, course=360) == []
    assert read(one, type=12, mmsi=235012345, text="SECRET") == []
    assert read(one, type=1, mmsi=0, lat=1, lon=1) == []
    [short] = read(one, type=1, mmsi=2350123, lat=1.5, lon=1.5)
    assert short.subject == "002350123"


@pytest.mark.parametrize(
    ("packet", "fields", "text"),
    [
        (
            b"N0CALL-9>APRS,WIDE1-1:!4903.50N/00114.25W>Hello",
            {
                "sort": "position",
                "symbol": "car",
                "latitude": 49.05833,
                "longitude": -1.2375,
            },
            5,
        ),
        # With a time, a height, and a course.
        (
            b"N0CALL>APRS:/092345z4903.50N/07201.75W>088/036/A=001234",
            {
                "sort": "position",
                "symbol": "car",
                "latitude": 49.05833,
                "longitude": -72.02917,
                "course_deg": 88,
                "speed_kn": 36,
                "altitude_ft": 1234,
            },
            None,
        ),
        # Less exact on purpose.
        (
            b"N0CALL>APRS:!49  .  N/001  .  W-",
            {"sort": "position", "symbol": "house", "latitude": 49.0, "longitude": -1.0},
            0,
        ),
        # A message to somebody.
        (b"N0CALL>APRS::N1CALL   :Meet me at six", {"sort": "message"}, None),
        (b"N0CALL>APRS:>On the air", {"sort": "status"}, None),
    ],
)
def test_packets_of_amateurs(packet, fields, text):
    found = aprs.read(packet)
    assert found.sender.startswith("N0CALL")
    assert found.fields == {
        name: pytest.approx(value, abs=1e-4) if isinstance(value, float) else value
        for name, value in fields.items()
    }
    if text is not None:
        assert found.text_length == text
    assert b"Hello" not in msgspec.json.encode(found.fields)


@pytest.mark.parametrize("packet", [b"", b"NOBODY", b"n0call>APRS:!", b">APRS:x", b"A" * 5000])
def test_what_is_no_packet(packet):
    assert aprs.read(packet) is None
