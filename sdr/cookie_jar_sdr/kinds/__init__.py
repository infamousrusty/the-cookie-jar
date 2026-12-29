"""The decoders that this platform has, and what each of them may tell. They are data.

A decoder is a program of somebody else that reads samples of strangers, so nothing that it
says is taken as it comes. What is not in the list here, no field and no sort of thing, goes
no further than the controller, whatever the program prints. A new decoder needs an entry
here, a reader for its output in :mod:`..decoders`, and a decision about both
(``docs/sdr/DECODER_PLUGINS.md``).
"""

from __future__ import annotations

from typing import Final, NamedTuple

from ..contracts import (
    ContentClass,
    DecoderKind,
    DecoderPlace,
    DecoderSubject,
    IdMode,
)


class Kind(NamedTuple):
    """A decoder as the platform works with it."""

    published: DecoderKind
    #: Whether the program wants the sound of an FM receiver, and not the samples.
    wants_sound: bool = False
    #: Of the same thing something is told once within this time.
    every_s: float = 10.0
    #: And this often at most it is stored. The pages hear of every time.
    kept_every_s: float = 60.0
    #: Each time the program says everything that it knows of a thing.
    tells_all: bool = False
    #: Of which sorts of things a broker for MQTT may hear, if there is one. Measurements may
    #: leave, and nothing that shows where somebody is or what a thing was called on the air.
    outside: tuple[str, ...] = ()

    @property
    def tells_places(self) -> bool:
        """Whether anything that it tells of has a place on the earth."""
        return any("latitude" in subject.fields for subject in self.published.subjects)

    def place(self, frequency_hz: int) -> DecoderPlace | None:
        """The place at this frequency."""
        return next((p for p in self.published.places if p.frequency_hz == frequency_hz), None)


def _place(name: str, frequency_hz: int, bandwidth_hz: int, sample_rate_sps: int) -> DecoderPlace:
    return DecoderPlace(
        name=name,
        frequency_hz=frequency_hz,
        bandwidth_hz=bandwidth_hz,
        sample_rate_sps=sample_rate_sps,
    )


_DEVICE: Final = ("model", "device_class", "modulation")
_WEATHER: Final = (
    *_DEVICE,
    *("channel", "battery_ok", "temperature_c", "humidity_percent", "pressure_hpa"),
    *("wind_m_s", "gust_m_s", "wind_from_deg", "rain_mm", "rain_mm_h", "light_lux"),
    *("uv_index", "moisture_percent", "co2_ppm", "pm2_5_ug_m3", "pm10_ug_m3"),
    *("lightning_km", "lightning_strikes"),
)
_PLACE_AND_WAY: Final = ("latitude", "longitude", "speed_kn", "course_deg")

_ALL: Final = (
    Kind(
        DecoderKind(
            kind="rtl433",
            title="Weather and garden sensors",
            about="Thermometers, rain gauges and other sensors that send every few minutes. Of "
            "everything else that this program knows, such as key fobs, door contacts and "
            "tyre sensors, the platform keeps only that one was heard, its model and its sort.",
            program="rtl_433",
            licence="GPL-2.0-or-later",
            content=ContentClass.IDENTIFIER,
            places=(
                _place("433.92 MHz, Europe", 433_920_000, 240_000, 250_000),
                _place("868.3 MHz, Europe", 868_300_000, 1_000_000, 1_024_000),
                _place("315 MHz, North America", 315_000_000, 240_000, 250_000),
                _place("915 MHz, North America", 915_000_000, 1_000_000, 1_024_000),
            ),
            subjects=(
                DecoderSubject(kind="sensor", id_mode=IdMode.HASHED, fields=_WEATHER),
                DecoderSubject(kind="device", id_mode=IdMode.NONE, fields=_DEVICE),
            ),
        ),
        outside=("sensor",),
    ),
    Kind(
        DecoderKind(
            kind="adsb",
            title="Aircraft",
            about="The positions that aircraft send out for everyone round them (ADS-B).",
            program="readsb",
            licence="GPL-3.0-or-later",
            content=ContentClass.BEACON,
            places=(_place("1090 MHz", 1_090_000_000, 2_300_000, 2_400_000),),
            subjects=(
                DecoderSubject(
                    kind="aircraft",
                    id_mode=IdMode.PLAIN,
                    fields=(
                        *("call_sign", "category", "squawk", "on_ground", *_PLACE_AND_WAY),
                        *("altitude_ft", "climb_ft_min"),
                    ),
                ),
            ),
        ),
        tells_all=True,
    ),
    Kind(
        DecoderKind(
            kind="ais",
            title="Ships",
            about="The positions and names that ships and buoys send out for everyone round "
            "them (AIS). Messages from one ship to another are left out.",
            program="AIS-catcher",
            licence="GPL-3.0-or-later",
            content=ContentClass.BEACON,
            places=(_place("162 MHz, both channels", 162_000_000, 75_000, 96_000),),
            subjects=(
                DecoderSubject(
                    kind="ship",
                    id_mode=IdMode.PLAIN,
                    fields=(
                        *("name", "call_sign", "ship_type", "status", *_PLACE_AND_WAY),
                        *("heading_deg", "length_m", "width_m", "draught_m"),
                    ),
                ),
                DecoderSubject(
                    kind="station",
                    id_mode=IdMode.PLAIN,
                    fields=("name", "latitude", "longitude"),
                ),
            ),
        ),
    ),
    Kind(
        DecoderKind(
            kind="aprs",
            title="Amateur radio beacons",
            about="Positions and weather that radio amateurs send out for everyone (APRS). What "
            "they write is left out, and only its length is kept.",
            program="multimon-ng",
            licence="GPL-2.0-or-later",
            content=ContentClass.BEACON,
            places=(
                _place("144.8 MHz, Europe", 144_800_000, 16_000, 22_050),
                _place("144.39 MHz, North America", 144_390_000, 16_000, 22_050),
                _place("145.175 MHz, Australia", 145_175_000, 16_000, 22_050),
            ),
            subjects=(
                DecoderSubject(
                    kind="station",
                    id_mode=IdMode.PLAIN,
                    fields=(
                        *("sort", "symbol", "altitude_ft", *_PLACE_AND_WAY),
                        *("temperature_c", "humidity_percent", "pressure_hpa"),
                        *("wind_m_s", "gust_m_s", "wind_from_deg"),
                    ),
                ),
            ),
        ),
        wants_sound=True,
    ),
    Kind(
        DecoderKind(
            kind="acars",
            title="Messages to and from aircraft",
            about="Short texts between an aircraft and its airline (ACARS). Nothing of the text "
            "would be kept, only its length and its label.",
            program="acarsdec",
            licence="GPL-2.0-only",
            content=ContentClass.MESSAGE,
            places=(
                _place("131.725 MHz, Europe", 131_725_000, 12_000, 48_000),
                _place("131.525 MHz, Europe", 131_525_000, 12_000, 48_000),
                _place("131.55 MHz, worldwide", 131_550_000, 12_000, 48_000),
            ),
            subjects=(
                DecoderSubject(kind="aircraft", id_mode=IdMode.HASHED, fields=("label", "block")),
            ),
            locked="These messages are meant for one aircraft and its airline, and not for "
            "everyone. In the United Kingdom it can be an offence to use a radio to learn "
            "what they say (Wireless Telegraphy Act 2006, section 48). They stay locked until "
            "a lawyer has looked at it.",
        ),
    ),
    Kind(
        DecoderKind(
            kind="lora",
            title="LoRa activity",
            about="Says that somebody sends with LoRa, as Meshtastic, MeshCore and LoRaWAN do: "
            "when, where, how strong and with which settings. Nothing of what is sent is read.",
            program="its own",
            licence="Apache-2.0",
            content=ContentClass.SIGNAL,
            places=(
                _place("869.4 to 869.65 MHz, Europe, mesh radios", 869_525_000, 300_000, 500_000),
                _place("868.1 to 868.5 MHz, Europe, LoRaWAN", 868_300_000, 540_000, 625_000),
                _place("906.875 MHz, North America, Meshtastic", 906_875_000, 300_000, 500_000),
            ),
            subjects=(
                DecoderSubject(
                    kind="transmission",
                    id_mode=IdMode.NONE,
                    fields=("spreading_factor", "bandwidth_hz"),
                ),
            ),
        ),
        # Each of them counts.
        every_s=0.0,
        kept_every_s=0.0,
        outside=("transmission",),
    ),
)

KINDS: Final[dict[str, Kind]] = {kind.published.kind: kind for kind in _ALL}
