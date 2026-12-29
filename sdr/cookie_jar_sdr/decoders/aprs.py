"""Packets of radio amateurs, as far as they say where something is and how the weather is.

After the APRS Protocol Reference 1.0.1 (2000), chapters 6 to 12. A message to somebody and a
comment are not read, and only their length is told.
"""

from __future__ import annotations

import re
from typing import Final, NamedTuple

from ..contracts.activity import FieldValue
from .words import given, number, place

_CALL: Final = re.compile(rb"([A-Z0-9]{1,6}(?:-[0-9]{1,2})?)>([A-Z0-9]{1,6})(?:-[0-9]{1,2})?")
_PLAIN: Final = re.compile(
    rb"([0-9]{2})([0-9 ]{2}\.[0-9 ]{2})([NS])(.)([0-9]{3})([0-9 ]{2}\.[0-9 ]{2})([EW])(.)",
    re.DOTALL,
)
_PACKED: Final = re.compile(rb"([/\\A-Za-j])([!-{]{4})([!-{]{4})(.)([ -{]{2})(.)", re.DOTALL)
_WAY: Final = re.compile(rb"([0-9]{3})/([0-9]{3})")
_HEIGHT: Final = re.compile(rb"/A=(-?[0-9]{5,6})")
_WIND: Final = re.compile(rb"(?:([0-9]{3})/([0-9]{3})|c([0-9]{3})s([0-9]{3}))(?=g)")
_OBJECT: Final = re.compile(rb"(?:;(.{9})[*_][0-9]{6}[hz/]|\)([^!_]{3,9})[!_])", re.DOTALL)
_MPH: Final = 0.44704
_WEATHER_SIGN: Final = b"_"
#: What the picture on the map of the sender stands for. The rarer ones are left out.
_SIGNS: Final = {
    b">": "car",
    b"-": "house",
    b"_": "weather-station",
    b"#": "relay",
    b"&": "gateway",
    b"[": "person",
    b"k": "lorry",
    b"u": "lorry",
    b"v": "van",
    b"j": "jeep",
    b"b": "bicycle",
    b"<": "motorcycle",
    b"O": "balloon",
    b"s": "ship",
    b"Y": "yacht",
    b"^": "aircraft",
    b"'": "aircraft",
    b"X": "helicopter",
    b"r": "antenna",
}


class Packet(NamedTuple):
    sender: str
    fields: dict[str, FieldValue]
    #: What somebody has written.
    text_length: int


def read(line: bytes) -> Packet | None:
    """A packet as multimon-ng prints it: ``FROM>TO,PATH:DATA``."""
    head, colon, data = line.partition(b":")
    called = _CALL.match(head)
    if called is None or not colon or not data:
        return None
    sender, to = called[1].decode(), called[2]
    sort, fields, rest = "other", dict[str, FieldValue](), data[1:]
    first = data[:1]
    if first in b"!=" or (first in b"/@" and re.match(rb"[0-9]{6}[hz/]", data[1:8])):
        sort = "position"
        fields, rest = _where(data[1:] if first in b"!=" else data[8:])
    elif first in b";)" and (thing := _OBJECT.match(data)):
        sort = "object"
        fields, rest = _where(data[thing.end() :])
    elif first in b"`'" and (mice := _mic_e(to, data)) is not None:
        sort = "position"
        fields, rest = mice
    elif first == b"_":
        sort = "weather"
        fields, rest = _weather(data[9:]), b""
    elif first == b":":
        sort, rest = "message", data[11:]
    elif first == b">":
        sort = "status"
    elif first == b"T":
        sort, rest = "telemetry", b""
    if "temperature_c" in fields:
        sort, rest = "weather", b""
    return Packet(sender, {"sort": sort, **fields}, len(rest))


def _where(data: bytes) -> tuple[dict[str, FieldValue], bytes]:
    """A position in either form, and what follows it."""
    if found := _PLAIN.match(data):
        north = int(found[1]) + _minutes(found[2])
        east = int(found[5]) + _minutes(found[6])
        fields = place(-north if found[3] == b"S" else north, -east if found[7] == b"W" else east)
        return _more(fields, found[8], data[found.end() :])
    if found := _PACKED.match(data):
        fields = place(90 - _base91(found[2]) / 380_926, _base91(found[3]) / 190_463 - 180)
        course, speed = found[5]
        if fields and ord("!") <= course <= ord("z"):
            if (found[6][0] - 33) & 0x18 == 0x10:
                height = 1.002 ** ((course - 33) * 91 + speed - 33)
                fields |= given(altitude_ft=number(height, 0, 200_000, 0))
            elif found[4] != _WEATHER_SIGN:
                fields |= given(
                    course_deg=float((course - 33) * 4),
                    speed_kn=number(1.08 ** (speed - 33) - 1, 0, 2_000),
                )
        return _more(fields, found[4], data[found.end() :])
    return {}, data


def _minutes(text: bytes) -> float:
    """Digits that were left out on purpose make the place less exact."""
    return float(text.replace(b" ", b"0")) / 60


def _base91(text: bytes) -> int:
    value = 0
    for letter in text:
        value = value * 91 + letter - 33
    return value


def _more(
    fields: dict[str, FieldValue], sign: bytes, rest: bytes
) -> tuple[dict[str, FieldValue], bytes]:
    """What stands behind a position."""
    fields = {**fields, **given(symbol=_SIGNS.get(sign))}
    if sign == _WEATHER_SIGN:
        return fields | _weather(rest), b""
    if way := _WAY.match(rest):
        course = number(int(way[1]), 1, 360, 0)
        fields |= given(course_deg=course, speed_kn=number(int(way[2]), 0, 999, 0))
        rest = rest[way.end() :]
    if height := _HEIGHT.search(rest):
        fields |= given(altitude_ft=number(int(height[1]), -2_000, 200_000, 0))
        rest = rest[: height.start()] + rest[height.end() :]
    return fields, rest


def _weather(data: bytes) -> dict[str, FieldValue]:
    wind = _WIND.match(data)
    course = speed = None
    if wind:
        course, speed = (int(wind[1] or wind[3]), int(wind[2] or wind[4]) * _MPH)

    def after(letter: bytes, digits: bytes) -> int | None:
        found = re.search(letter + rb"(-?[0-9]" + digits + rb")", data)
        return None if found is None else int(found[1])

    fahrenheit, gust = after(b"t", b"{2,3}"), after(b"g", b"{3}")
    humidity, pressure = after(b"h", b"{2}"), after(b"b", b"{5}")
    return given(
        wind_from_deg=number(course, 0, 360, 0),
        wind_m_s=number(speed, 0, 150),
        gust_m_s=None if gust is None else number(gust * _MPH, 0, 150),
        temperature_c=None if fahrenheit is None else number((fahrenheit - 32) / 1.8, -90, 100),
        # Two digits have to do for 100 percent.
        humidity_percent=None if humidity is None else number(humidity or 100, 1, 100, 0),
        pressure_hpa=None if pressure is None else number(pressure / 10, 500, 1_200),
    )


def _mic_e(to: bytes, data: bytes) -> tuple[dict[str, FieldValue], bytes] | None:
    """The short form of most radios in cars. Half of the position is in the address."""
    if len(to) != 6 or len(data) < 9:
        return None
    digits, marks = "", []
    for letter in to:
        if ord("0") <= letter <= ord("9"):
            digits += chr(letter)
        elif ord("A") <= letter <= ord("J"):
            digits += chr(letter - 17)
        elif ord("P") <= letter <= ord("Y"):
            digits += chr(letter - 32)
        elif letter in b"KLZ":
            digits += "0"
        else:
            return None
        marks.append(letter >= ord("P"))
    north = int(digits[:2]) + float(f"{digits[2:4]}.{digits[4:]}") / 60
    degrees, minutes, hundredths = (letter - 28 for letter in data[1:4])
    degrees += 100 * marks[4]
    if 180 <= degrees <= 189:
        degrees -= 80
    elif 190 <= degrees <= 199:
        degrees -= 190
    minutes -= 60 * (minutes >= 60)
    if not (0 <= degrees < 180 and 0 <= minutes < 60 and 0 <= hundredths < 100):
        return None
    east = degrees + (minutes + hundredths / 100) / 60
    tens, both, units = (letter - 28 for letter in data[4:7])
    speed, course = tens * 10 + both // 10, both % 10 * 100 + units
    fields = place(north if marks[3] else -north, -east if marks[5] else east)
    fields |= given(
        speed_kn=number(speed % 800, 0, 799, 0), course_deg=number(course % 400, 1, 360, 0)
    )
    return _more(fields, data[7:8], data[9:])
