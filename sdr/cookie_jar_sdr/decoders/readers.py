"""How each program is started, and how its words are read.

A reader takes what is of use and forgets the rest. It is given lines, and once a second it can
look for itself. It never raises for what a program has printed.
"""

from __future__ import annotations

import os
import platform
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar, Final, NamedTuple

from ..contracts.activity import FieldValue
from ..link.decoders import DecoderChannel
from . import aprs
from .words import Said, entry, given, level, number, place, word


class Fact(NamedTuple):
    """One thing that was understood."""

    subject_kind: str
    subject: str
    fields: dict[str, FieldValue]
    level_dbfs: float | None = None
    frequency_hz: int | None = None
    text_length: int = 0


class Reader(ABC):
    """One program."""

    #: Its file.
    program: ClassVar[str]
    #: What it is called where the versions are written down. Our own have that of the platform.
    source: ClassVar[str] = ""
    #: Without samples for so long it is let go. It costs memory for nothing.
    idle_s: ClassVar[float] = 60.0
    #: What it sets aside and never touches. The kernel counts that as its memory all the same,
    #: so the limit has to leave room for it.
    untouched_mib: ClassVar[int] = 0

    def __init__(self, channel: DecoderChannel, folder: Path) -> None:
        self.channel = channel
        #: Of this work alone, and empty at first.
        self.folder = folder

    @abstractmethod
    def options(self) -> list[str]:
        """What it is started with."""

    def environment(self) -> dict[str, str]:
        """What it is told besides, of the names in our environment."""
        return {}

    def line(self, line: bytes) -> Iterable[Fact]:
        """What it has printed."""
        return ()

    def look(self) -> Iterable[Fact]:
        """What is there now, for a program that writes files."""
        return ()


#: The names in what rtl_433 prints, ours, and what can be.
_WEATHER: Final = (
    ("temperature_C", "temperature_c", -90, 100, 1),
    ("humidity", "humidity_percent", 0, 100, 1),
    ("pressure_hPa", "pressure_hpa", 500, 1_200, 1),
    ("wind_avg_m_s", "wind_m_s", 0, 150, 1),
    ("wind_max_m_s", "gust_m_s", 0, 150, 1),
    ("wind_dir_deg", "wind_from_deg", 0, 360, 0),
    ("rain_mm", "rain_mm", 0, 1e6, 1),
    ("rain_rate_mm_h", "rain_mm_h", 0, 10_000, 1),
    ("light_lux", "light_lux", 0, 1e6, 0),
    ("uvi", "uv_index", 0, 50, 1),
    ("moisture", "moisture_percent", 0, 100, 0),
    ("co2_ppm", "co2_ppm", 0, 1e6, 0),
    ("pm2_5_ug_m3", "pm2_5_ug_m3", 0, 1e5, 1),
    ("pm10_ug_m3", "pm10_ug_m3", 0, 1e5, 1),
    ("storm_dist_km", "lightning_km", 0, 1_000, 0),
    ("strike_count", "lightning_strikes", 0, 1e9, 0),
)


class Sensors(Reader):
    """rtl_433. It knows several hundred sorts of devices.

    Only what measures the weather or a room is told as such, with a subject by which its next
    message is known again. A tyre belongs to a car and a key fob to a person, so of these and of
    all others nothing is told but the model.
    """

    program = "rtl_433"
    source = "rtl_433"

    def options(self) -> list[str]:
        rate = str(self.channel.sample_rate_sps)
        return [
            *("-r", "cs16:-", "-s", rate, "-C", "si"),
            *("-F", "json", "-M", "level", "-M", "time:off"),
        ]

    def line(self, line: bytes) -> Iterable[Fact]:
        said = entry(line)
        model = word(said.get("model")) if said else ""
        if said is None or not model:
            return
        fields = {
            name: number(said.get(theirs), low, high, digits)
            for theirs, name, low, high, digits in _WEATHER
        }
        for theirs, name in (("wind_avg_km_h", "wind_m_s"), ("wind_max_km_h", "gust_m_s")):
            speed = number(said.get(theirs), 0, 540, 3)
            if fields[name] is None and speed is not None:
                fields[name] = round(speed / 3.6, 1)
        heard = level(said.get("rssi"))
        if not _is_a_sensor(said) or not any(value is not None for value in fields.values()):
            yield Fact("device", "", given(model=model), heard)
            return
        channel = word(said.get("channel"), 8)
        battery = number(said.get("battery_ok"), 0, 1, 2)
        yield Fact(
            "sensor",
            ":".join((model, word(said.get("id")), channel))[:80],
            given(
                model=model,
                channel=channel,
                battery_ok=None if battery is None else battery > 0.1,
                **fields,
            ),
            heard,
        )


def _is_a_sensor(said: Said) -> bool:
    """Whether this is no tyre. All of those say so, or how hard they are pumped."""
    return said.get("type") != "TPMS" and not said.keys() & {"pressure_kPa", "pressure_PSI"}


class Aircraft(Reader):
    """readsb. It writes everything that it knows into a file, again and again.

    Only aircraft that send out where they are count. One that has only answered a radar has
    not told that to everyone.
    """

    program = "readsb"
    source = "readsb"
    #: It has a watchdog that ends it after about ten seconds without samples, and calls that
    #: a fault.
    idle_s = 5.0
    #: Heard since the file was written the last time but one.
    _FRESH_S: Final = 2.0
    _LONGEST: Final = 8 << 20

    def options(self) -> list[str]:
        return [
            *("--device-type", "ifile", "--ifile", "-", "--iformat", "SC16"),
            *("--freq", str(self.channel.frequency_hz)),
            *("--write-json", str(self.folder), "--write-json-every", "1"),
            *("--quiet", "--no-interactive"),
        ]

    def __init__(self, channel: DecoderChannel, folder: Path) -> None:
        super().__init__(channel, folder)
        self._read_at = 0

    def look(self) -> Iterable[Fact]:
        try:
            with (self.folder / "aircraft.json").open("rb") as file:
                written_at = os.fstat(file.fileno()).st_mtime_ns
                if written_at == self._read_at:
                    return  # without samples it writes nothing, and the old file is no news
                self._read_at = written_at
                said = entry(file.read(self._LONGEST))
        except OSError:
            return
        known = said.get("aircraft") if said else None
        for one in known if isinstance(known, list) else ():
            if isinstance(one, dict):
                yield from self._read(one)

    def _read(self, one: Said) -> Iterable[Fact]:
        address, seen = word(one.get("hex"), 8), number(one.get("seen"), 0, 1e9, 3)
        if not address or not str(one.get("type")).startswith("adsb"):
            return
        if seen is None or seen > self._FRESH_S:
            return
        height, where = one.get("alt_baro"), {}
        if (number(one.get("seen_pos"), 0, 1e9, 3) or 0) <= self._FRESH_S:
            where = place(one.get("lat"), one.get("lon"))
        yield Fact(
            "aircraft",
            address,
            given(
                call_sign=word(one.get("flight"), 8),
                category=word(one.get("category"), 4),
                squawk=word(one.get("squawk"), 4),
                on_ground=True if height == "ground" else None,
                altitude_ft=number(height, -2_000, 130_000, 0),
                climb_ft_min=number(one.get("baro_rate"), -50_000, 50_000, 0),
                speed_kn=number(one.get("gs"), 0, 5_000),
                course_deg=number(one.get("track"), 0, 360),
                **where,
            ),
            level(one.get("rssi")),
        )


class Ships(Reader):
    """AIS-catcher. The channel is the middle between the two that ships use."""

    program = "AIS-catcher"
    source = "AIS-catcher"

    _WHERE: Final = frozenset({1, 2, 3, 4, 9, 18, 19, 21, 27})
    _WHAT: Final = frozenset({5, 19, 24})
    #: Neither ships nor aircraft: stations on the coast, and buoys.
    _STATIONS: Final = frozenset({4, 21})

    def options(self) -> list[str]:
        return ["-r", "cs16", ".", "-s", str(self.channel.sample_rate_sps), "-o", "5"]

    def line(self, line: bytes) -> Iterable[Fact]:
        said = entry(line)
        if said is None:
            return
        sort, ident = said.get("type"), number(said.get("mmsi"), 1, 999_999_999, 0)
        if ident is None or not isinstance(sort, int) or sort not in self._WHERE | self._WHAT:
            return  # messages from one to another, and what holds nothing of use
        fields = given(name=word(said.get("shipname") or said.get("name")))
        if sort in self._WHERE:
            fields |= place(said.get("lat"), said.get("lon"))
        if sort not in self._STATIONS:
            fields |= self._way(said) if sort in self._WHERE else {}
            fields |= self._ship(said) if sort in self._WHAT else {}
        if fields:
            sides = {"A": -25_000, "B": 25_000}
            offset = sides.get(str(said.get("channel")))
            yield Fact(
                "station" if sort in self._STATIONS else "ship",
                f"{round(ident):09}",
                fields,
                level(said.get("signalpower")),
                None if offset is None else self.channel.frequency_hz + offset,
            )

    @staticmethod
    def _way(said: Said) -> dict[str, FieldValue]:
        # 102.3 knots, 360 degrees and a heading of 511 mean that nobody knows.
        return given(
            speed_kn=number(said.get("speed"), 0, 102.2),
            course_deg=number(said.get("course"), 0, 359.9),
            heading_deg=number(said.get("heading"), 0, 359, 0),
            status=word(said.get("status_text")),
        )

    @staticmethod
    def _ship(said: Said) -> dict[str, FieldValue]:
        sides = [number(said.get(f"to_{side}"), 0, 511, 0) for side in ("bow", "stern")]
        across = [number(said.get(f"to_{side}"), 0, 63, 0) for side in ("port", "starboard")]
        return given(
            call_sign=word(said.get("callsign"), 8),
            ship_type=word(said.get("shiptype_text")),
            length_m=sum(side or 0 for side in sides) or None,
            width_m=sum(side or 0 for side in across) or None,
            draught_m=number(said.get("draught"), 0.1, 30),
        )


class Beacons(Reader):
    """multimon-ng, for the packets of radio amateurs."""

    program = "multimon-ng"
    source = "multimon-ng"

    def options(self) -> list[str]:
        return ["-q", "-t", "raw", "-a", "AFSK1200", "-A", "-"]

    def line(self, line: bytes) -> Iterable[Fact]:
        # The text of a packet can hold anything, so it stays bytes until it is measured.
        head, _, rest = line.partition(b"APRS: ")
        found = None if head else aprs.read(rest.rstrip(b"\r\n"))
        if found is not None:
            yield Fact("station", found.sender, found.fields, text_length=found.text_length)


class AircraftMessages(Reader):
    """acarsdec. What was written is counted, and goes no further than here."""

    program = "acarsdec"
    source = "acarsdec"

    def options(self) -> list[str]:
        rate, middle = self.channel.sample_rate_sps, f"{self.channel.frequency_hz / 1e6:.6f}"
        return [
            *("--output", "json:file", "-c", middle),
            *("--iqfile", f"file=/dev/stdin,sr={rate},format=S16", middle),
        ]

    def line(self, line: bytes) -> Iterable[Fact]:
        said = entry(line)
        label = word(said.get("label"), 4) if said else ""
        if said is None or not label:
            return
        text = said.get("text")
        yield Fact(
            "aircraft",
            word(said.get("tail"), 10),
            given(label=label, block=word(said.get("block_id"), 2)),
            level(said.get("level")),
            text_length=len(text) if isinstance(text, str) else 0,
        )


class Lora(Reader):
    """Our own program, that says when somebody sends with LoRa."""

    program = sys.executable
    # On this processor OpenBLAS, which comes with numpy, has 188 MiB of zeros in it.
    untouched_mib = 192 if platform.machine() == "aarch64" else 0

    def options(self) -> list[str]:
        return ["-m", "cookie_jar_sdr.detectors.lora", str(self.channel.sample_rate_sps)]

    def environment(self) -> dict[str, str]:
        paths = os.environ.get("PYTHONPATH", "")
        # One radio is work for one processor.
        return {"PYTHONPATH": paths, "PYTHONSAFEPATH": "1", "OPENBLAS_NUM_THREADS": "1"}

    def line(self, line: bytes) -> Iterable[Fact]:
        said = entry(line)
        if said is None:
            return
        spread = number(said.get("spreading_factor"), 5, 12, 0)
        width = number(said.get("bandwidth_hz"), 7_000, 500_000, 0)
        half = self.channel.sample_rate_sps // 2
        offset = number(said.get("offset_hz"), -half, half, 0)
        if spread is not None and width is not None and offset is not None:
            yield Fact(
                "transmission",
                "",
                {"spreading_factor": int(spread), "bandwidth_hz": int(width)},
                level(said.get("level_dbfs")),
                self.channel.frequency_hz + int(offset),
            )


READERS: Final[dict[str, type[Reader]]] = {
    "rtl433": Sensors,
    "adsb": Aircraft,
    "ais": Ships,
    "aprs": Beacons,
    "acars": AircraftMessages,
    "lora": Lora,
}
