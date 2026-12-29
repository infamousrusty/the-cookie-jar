"""What the readers make of the words of a program, without the program."""

from __future__ import annotations

import json
import os

import pytest
from decoding import channel_of

from cookie_jar_sdr.decoders.readers import Aircraft, Sensors
from cookie_jar_sdr.decoders.sorts import SORTS, sort_of
from cookie_jar_sdr.kinds import fields
from cookie_jar_sdr.kinds.fields import can_be


def heard(tmp_path, **said):
    [fact] = Sensors(channel_of("rtl433"), tmp_path).line(json.dumps(said).encode())
    return fact


@pytest.mark.parametrize(
    ("description", "sort"),
    [
        ("Toyota TPMS", "tyre_sensor"),
        ("Unbranded SolarTPMS for trucks", "tyre_sensor"),
        ("Honda Car Key", "car_key"),
        ("Compustar 1WG3R Car Remote", "car_key"),
        ("Microchip HCS200/HCS300 KeeLoq Hopping Encoder based remotes", "key_fob"),
        ("Linear Megacode Garage/Gate Remotes", "gate_remote"),
        ("Security+ 2.0 (Keyfob, PIN pad)", "gate_remote"),
        ("Somfy RTS", "blind_remote"),
        ("Honeywell Door/Window Sensor, 2Gig DW10/DW11, RE208 repeater", "alarm_sensor"),
        ("Yale HSA (Home Security Alarm), YES-Alarmkit", "alarm_sensor"),
        ("Kidde RF-SM-DC wireless-interconnect smoke alarm", "smoke_alarm"),
        ("Govee Water Leak Detector H5054", "leak_sensor"),
        ("Elro DB286A Doorbell", "doorbell"),
        ("Wireless M-Bus, Mode T, 32.768kbps (-f 868.3M -s 1000k)", "meter"),
        ("Watchman Sonic Advanced / Plus, Tekelek", "tank_sensor"),
        ("Oregon Scientific Weather Sensor", "climate_sensor"),
        ("Acurite 592TXR temp/humidity, 592TX temp, water leak", "climate_sensor"),
        ("Homelead HG9901 (Geevon, Dr.Meter) soil moisture/temp", "climate_sensor"),
        ("ThermoPro Meat Thermometers, TP829B 4 probes", "food_thermometer"),
        ("KlikAanKlikUit Wireless Switch", "switch"),
        ("Generic Remote SC226x EV1527", "remote"),
        # Nobody can tell from that, so nobody says.
        ("Quhwa", ""),
        (None, ""),
        (7, ""),
    ],
)
def test_the_sort_of_a_device_by_what_its_authors_wrote(description, sort):
    assert sort_of(description) == sort
    assert not sort or can_be("device_class", sort)


def test_every_sort_can_be_told():
    assert len(set(SORTS)) == len(SORTS)
    assert fields.SORTS == SORTS
    assert all(can_be("device_class", sort) for sort in SORTS)
    assert not can_be("device_class", "burglar")
    assert not can_be("modulation", "none")


def test_how_something_was_sent_and_how_clear(tmp_path):
    fact = heard(
        tmp_path, model="FobX", id=77, description="Honda Car Key", mod="FSK", rssi=-9.1, snr=22.4
    )
    assert (fact.subject_kind, fact.subject) == ("device", ""), "whose it is goes nowhere"
    assert fact.fields == {"model": "FobX", "device_class": "car_key", "modulation": "FSK"}
    assert (fact.level_dbfs, fact.snr_db) == (-9.1, 22.4)
    # What cannot be is left out, and the rest stays.
    fact = heard(tmp_path, model="FobX", mod="Morse", snr="loud", description=["x"])
    assert (fact.fields, fact.snr_db) == ({"model": "FobX"}, None)


def test_a_tyre_that_tells_its_temperature_is_no_sensor(tmp_path):
    fact = heard(tmp_path, model="T", id="0a1b", temperature_C=20, description="Kia TPMS")
    assert (fact.subject_kind, fact.fields) == (
        "device",
        {"model": "T", "device_class": "tyre_sensor"},
    )


def test_how_well_aircraft_are_received(tmp_path):
    reader, file = Aircraft(channel_of("adsb"), tmp_path), tmp_path / "stats.json"
    assert reader.reception() is None, "there is no file yet"
    minute = {
        **{"start": 1_000.0, "end": 1_060.04, "messages_valid": 900, "position_count_total": 210},
        "local": {"signal": -18.2, "noise": -33.1, "peak_signal": -2.0, "strong_signals": 5},
    }
    said = {"aircraft_with_pos": 7, "aircraft_without_pos": 3, "last1min": minute}

    def write(what, at):
        file.write_text(json.dumps(what), "utf-8")
        os.utime(file, (at, at))

    write(said, 1)
    got = reader.reception()
    assert (got.seconds, got.messages, got.positions, got.senders) == (60.0, 900, 210, 10)
    assert (got.signal_dbfs, got.noise_dbfs, got.too_strong) == (-18.2, -33.1, 5)
    assert reader.reception() is None, "the same file is no news"
    # Right after the start there is nothing to average.
    write({"last1min": {"start": 5, "end": 5, "messages_valid": 0, "local": {}}}, 2)
    got = reader.reception()
    assert (got.seconds, got.messages, got.senders, got.signal_dbfs) == (0, 0, 0, None)
    # A file that somebody has made up breaks nothing.
    for at, odd in enumerate(
        (
            *([], {"last1min": 5}, {}),
            {"last1min": {"start": 9, "end": 1, "messages_valid": -4, "local": "x"}},
            {"last1min": {"start": "a", "messages_valid": 1e300}, "aircraft_with_pos": True},
        ),
        3,
    ):
        write(odd, at)
        got = reader.reception()
        assert got is None or (got.seconds, got.messages, got.senders) == (0, 0, 0)
    file.write_bytes(b"{")
    assert reader.reception() is None
