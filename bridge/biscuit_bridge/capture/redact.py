"""Reduce a captured device line to its shape, with the personal data gone.

A capture exists so that a decoder can be written or checked, which needs the
*shape* of each line: its prefix, its delimiters, how many fields it has and
what kind of value each holds. It does not need whose network it was. So this
is an allow-list, not a search for things to hide: a word survives only when it
is part of the protocol's own vocabulary, and everything else is replaced.

What each part of a line becomes:

======================  =====================================================
Hardware address        A synthetic, locally administered one. The same address
                        gives the same stand-in throughout one capture, so a
                        decoder can still follow a device from line to line.
Network / device name   ``name-`` and a keyed hash, where the line's format says
                        which field the name is (``DATA:AP:``, ``DATA:BT:``).
                        Its commas are kept: they are what breaks parsers.
Advertisement payload   Zeros of the same length. A payload usually spells out
                        the device's name in hex.
Serial number, UUID,    Zeros of the same length, where the line's format says
a device's own details  which field it is (``DATA:FLOCK:``, ``DATA:IBEACON:``).
IPv4 / IPv6 address     A documentation address (RFC 5737) / zeroed digits.
Number, NMEA sentence   Zeroed digits, except where the line's format says what
                        the number is: channel, signal strength, frame count,
                        status code, telemetry version. A run of short numbers
                        is as good as a name (hex bytes, a telephone number, a
                        position).
Version                 Kept when written as such: ``v1.7.52``.
Protocol word           Kept.
Any other word          ``X`` / ``x`` / ``0`` for each character.
======================  =====================================================

``flagged`` marks a line in which something had to be masked without knowing
what it was. Nothing of the original shows in it either, but its format was not
fully recognised, so the operator is asked to look at it before it is shared;
a download leaves it out unless they pick it.

The stand-ins are keyed with a random salt that lives in memory for one capture
(HMAC-BLAKE2b, as ``identity.pseudonymise``), so they cannot be reversed by
trying every address, nor matched between two captures.

Pure: no I/O, no clock, no state beyond the salt.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from ..catalogue import CATALOGUE, build_cmd

SALT_BYTES = 16

# Why a line is flagged. Fixed tokens; the page words them.
REASON_TEXT = "text"  # a word outside the protocol's vocabulary
REASON_NUMBER = "number"  # a number in a place no format gives a meaning
REASON_ADDRESS = "address"  # an IP address
REASON_POSITION = "position"  # a satellite positioning (NMEA) sentence
REASON_ARGUMENTS = "arguments"  # operator-typed command arguments

_HEX_PAIR = "[0-9A-Fa-f]{2}"
_GROUP = "[0-9A-Fa-f]{1,4}"
_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
_MAC = f"(?<![0-9A-Za-z])(?:{_HEX_PAIR}[:-]){{5,}}{_HEX_PAIR}(?![0-9A-Za-z])"

# One left-to-right pass: each part of a line is matched, and replaced, once.
# So a stand-in is never itself taken for text, and nothing falls between two
# rules: printable ASCII punctuation and spaces are all that is not matched.
_PART = re.compile(
    rf"(?P<nmea>\$[A-Z]{{5}},\S*)"
    rf"|(?P<mac>{_MAC})"
    rf"|(?P<ipv6>(?<![0-9A-Za-z])(?:(?:{_GROUP}:){{7}}{_GROUP}"
    rf"|{_GROUP}(?::{_GROUP}){{0,6}}::(?:{_GROUP}(?::{_GROUP}){{0,6}})?)(?![0-9A-Za-z]))"
    rf"|(?P<ipv4>(?<![0-9A-Za-z.])(?:{_OCTET}\.){{3}}{_OCTET}(?![0-9A-Za-z]|\.[0-9]))"
    r"|(?P<version>(?<![0-9A-Za-z.])v[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?![0-9A-Za-z]|\.[0-9]))"
    r"|(?P<decimal>[0-9]+\.[0-9]+)"
    r"|(?P<word>[0-9A-Za-z]+)"
    r"|(?P<other>[^\x20-\x7e]+)"
)

# The records whose format says which field is a name. Greedy, so that a name
# holding a comma, or something that looks like an address, stays in the name.
_NAMED_RECORD = re.compile(rf"(DATA:(AP|BEACON|BT):)(.*),({_MAC}),(.*)", re.DOTALL)
_PAYLOAD = re.compile(r"(.*,)((?:[0-9A-Fa-f]{2})+)", re.DOTALL)
# After the payload: a bit mask of the kinds of advertisement the device takes
# it for (Apple, Fast Pair, a spam preset). It says nothing about whose it is.
_FAMILY_HINT = re.compile(r"(.*)(,SF=[0-9A-Fa-f]{2})", re.DOTALL)

# A channel and a signal strength, with the limits that ``parser.py`` has. Part of
# a name or of a serial number can stand in their place when that holds a comma,
# so a number that is neither is not kept.
_A_CHANNEL = "(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"  # 0 to 255
_BELOW_ZERO = "-(?:120|1[01][0-9]|[1-9]?[0-9])"  # to -120
_A_SIGNAL = f"(?:{_BELOW_ZERO}|20|1?[0-9])"  # to 20

# What a record's format gives a meaning, at the start of what follows its
# address, or of the whole line: numbers, and the reply that a scan has started,
# whose words are known only there. No other number is ever kept.
_KNOWN_NUMBERS = {
    "AP": re.compile(f"{_A_CHANNEL},{_A_SIGNAL}(?=,)"),
    "BEACON": re.compile(f"{_A_CHANNEL},{_A_SIGNAL}(?=,)"),
    "BT": re.compile(f"{_A_SIGNAL}(?=,)"),
}
# What the firmware says when something has ended, word for word and nothing after it.
_ENDED = "(?:Scan|EAPOL scan|Attack|Deauth|Foxhunt|Jam detect|Karma|Portal) stopped"
_KNOWN_LINE = re.compile(
    rf'STATUS:[0-9]{{1,3}}(?::Scan started(?=:)|:{_ENDED}\Z|(?=:))|\{{"v":[0-9]{{1,3}}(?=[,}}])'
)
# Station, access point, channel, signal. Shorter records are accepted too.
_STATION = re.compile(rf"(DATA:STA:{_MAC}(?:,{_MAC})?)((?:,(?:{_A_CHANNEL}|{_BELOW_ZERO})){{1,2}})")

# The records of the other scans (``parser.py`` has their formats): the kind of
# each field, and the words that may stand in it. A line that is not exactly so
# is treated like any other: masked, and flagged.
_NAME, _ADDRESS, _KEPT, _HIDDEN = "name", "address", "kept", "hidden"
_SIGNAL = (_KEPT, f"{_A_SIGNAL}|")
_CHANNEL = (_KEPT, f"{_A_CHANNEL}|")
# Not long enough to tell one device from all others.
_COUNT = (_KEPT, "[0-9]{1,5}")
# In records that hold no text at all: a long count, and a level that can be what
# the firmware starts from.
_FRAMES = (_KEPT, "[0-9]{1,10}")
_LEVEL = (_KEPT, "-?[0-9]{1,3}")
_SECRET = (_HIDDEN, "[^,]*")
_NAMED = (_NAME, ".*")
_WHO = (_ADDRESS, _MAC)
_FLOCK_FIELDS = (
    *(_WHO, _NAMED, _SIGNAL, _SECRET),
    (_KEPT, "MFR|NAME|WPROBE|SNAME|OUI|SOUI|COUI|WADDR1|WADDR2"),
)
_FORMATS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("PROBE", (_WHO, _NAMED, _CHANNEL, _SIGNAL)),
    ("DEAUTH", (_WHO, _WHO, _WHO, _CHANNEL, _SIGNAL, (_KEPT, "deauth|disassoc"))),
    # The fifth field is the same word on every one of them. Anything else there
    # could be the key it is known by.
    ("PWN", (_NAMED, _WHO, _CHANNEL, _SIGNAL, (_KEPT, "pwnagotchi"), _COUNT)),
    ("PWN", (_NAMED, _WHO, _CHANNEL, _SIGNAL, _SECRET, _COUNT)),
    ("PINE", (_NAMED, _WHO, _CHANNEL, _SIGNAL, (_KEPT, r"SUSP_OUI|TAG\+SUSP_CAP|OTHER"))),
    ("FLOCK", (*_FLOCK_FIELDS, (_KEPT, "WIFI|BLE|UNKNOWN"))),
    ("FLOCK", _FLOCK_FIELDS),
    ("FLOCKSIG", (_WHO, _SIGNAL, _CHANNEL, (_KEPT, "WIE4|WIEC"), (_KEPT, "FY1"))),
    ("META", (_WHO, _NAMED, _SIGNAL, _SECRET, _SECRET)),
    ("NYANBOX", (_WHO, _NAMED, _SIGNAL, *[_SECRET] * 5)),
    ("BISCUIT", (_WHO, _NAMED, _SIGNAL, _SECRET, _SECRET)),
    ("FINDMY", (_WHO, _SIGNAL, (_KEPT, "AIRTAG|FMNA|DULT"), _COUNT)),
    ("IBEACON", (_WHO, _SIGNAL, _SECRET, _SECRET, _SECRET, _LEVEL, _COUNT)),
    ("STATS", (*[_FRAMES] * 5, _LEVEL, _LEVEL)),
)
_RECORDS = [
    (
        re.compile(f"DATA:{kind}:" + ",".join(f"({p})" for _, p in fields), re.DOTALL),
        f"DATA:{kind}:",
        [what for what, _ in fields],
    )
    for kind, fields in _FORMATS
]
# Which record it was still shows when its format is not the one above.
_RECORD_PREFIX = re.compile(f"DATA:(?:{'|'.join(sorted({kind for kind, _ in _FORMATS}))}):")
_EVERYONE = re.compile("[Ff]{2}(?:[:-][Ff]{2}){5}")

_COMMAND = re.compile(r"CMD:([A-Za-z0-9_]+):(.*)", re.DOTALL)

# Words of the Biscuit's protocol (parser.py) and of the security labels its
# firmware prints. Compared without regard to case.
_PROTOCOL_WORDS = """
    AP AXON BLE BT C5 C5CONNECTED CLASSIC CMD CONNECTED DATA DISCONNECTED ERROR
    EVENT FAIL FAILED FALSE IBEACON IDLE JSON MESHTASTIC NULL OK READY REQUEST
    RSP SCANNING STA STATUS STOPPED SYNC TIME TRUE UNKNOWN V
    AES CCMP EAP ENT ENTERPRISE GCMP MIXED NONE OPEN OWE PSK SAE TKIP WAPI WEP
    WPA WPA2 WPA3 WPS
"""


def _catalogue_words() -> set[str]:
    words: set[str] = set()
    for spec in CATALOGUE:
        words.update(re.findall(r"[0-9A-Za-z]+", f"{spec.command} {spec.fixed_params}"))
        for param in spec.params:
            words.update(re.findall(r"[0-9A-Za-z]+", param.name))
    return words


_VOCABULARY = frozenset(word.upper() for word in _catalogue_words() | set(_PROTOCOL_WORDS.split()))
# A command that carries nothing the operator typed is known in full.
_FIXED_COMMANDS = frozenset(build_cmd(spec) for spec in CATALOGUE)
# So is an argument the catalogue itself lists, such as ``type=airtag``.
_LISTED_ARGUMENTS = frozenset(
    [
        f"{param.name}={value}"
        for spec in CATALOGUE
        for param in spec.params
        for value in param.allowed or ()
    ]
    + [part for spec in CATALOGUE for part in spec.fixed_params.split(",")]
)


@dataclass(frozen=True, slots=True)
class RedactedLine:
    """One line after redaction. Holds nothing of the original's free text."""

    text: str
    flagged: bool
    reasons: tuple[str, ...]


def new_salt() -> bytes:
    """A fresh salt for one capture. Held in memory only; never stored."""
    return secrets.token_bytes(SALT_BYTES)


def _mask(text: str) -> str:
    """Every letter, digit and non-ASCII character replaced; punctuation kept."""
    masked = []
    for ch in text:
        if "0" <= ch <= "9":
            masked.append("0")
        elif "a" <= ch <= "z":
            masked.append("x")
        elif "A" <= ch <= "Z":
            masked.append("X")
        elif " " <= ch <= "~":
            masked.append(ch)
        else:
            masked.append("?")
    return "".join(masked)


class Redactor:
    """Redacts the lines of one capture, with one salt."""

    __slots__ = ("_salt",)

    def __init__(self, salt: bytes | None = None) -> None:
        self._salt = salt if salt is not None else new_salt()

    def redact(self, line: str) -> RedactedLine:
        """A line received from the device."""
        reasons: set[str] = set()
        if (record := _NAMED_RECORD.fullmatch(line)) is not None:
            prefix, kind, name, mac, tail = record.groups()
            text = f"{prefix}{self._name(name)},{self._mac(mac)},"
            payload = hint = ""
            if kind == "BT":
                if (found := _FAMILY_HINT.fullmatch(tail)) is not None:
                    tail, hint = found.groups()
                if (found := _PAYLOAD.fullmatch(tail)) is not None:
                    tail, payload = found[1], "0" * len(found[2])
            text += self._after(_KNOWN_NUMBERS[kind], tail, reasons) + payload + hint
        elif (station := _STATION.fullmatch(line)) is not None:
            text = self._parts(station[1], reasons) + station[2]
        elif (known := self._record(line)) is not None:
            text = known
        elif (other := _RECORD_PREFIX.match(line)) is not None:
            text = other[0] + self._parts(line[other.end() :], reasons)
            reasons.add(REASON_TEXT)
        else:
            text = self._after(_KNOWN_LINE, line, reasons)
        return RedactedLine(text, bool(reasons), tuple(sorted(reasons)))

    def redact_command(self, line: str) -> RedactedLine:
        """A command sent to the device.

        One from the catalogue with nothing typed in is kept as it is. A typed
        argument may be a password, so it is masked throughout, short numbers
        included.
        """
        if line in _FIXED_COMMANDS:
            return RedactedLine(line, False, ())
        command = _COMMAND.fullmatch(line)
        if command is None or command[1].upper() not in _VOCABULARY:
            return RedactedLine(_mask(line), True, (REASON_TEXT,))
        parts = command[2].split(",")
        if _LISTED_ARGUMENTS.issuperset(parts):
            return RedactedLine(line, False, ())
        arguments = ",".join(self._argument(part) for part in parts)
        return RedactedLine(f"CMD:{command[1]}:{arguments}", True, (REASON_ARGUMENTS,))

    # -- parts ----------------------------------------------------------------

    @staticmethod
    def _argument(part: str) -> str:
        if part in _LISTED_ARGUMENTS:
            return part
        name, separator, value = part.partition("=")
        if separator and name.upper() in _VOCABULARY:
            return f"{name}={_mask(value)}"
        return _mask(part)

    def _record(self, line: str) -> str | None:
        """``line`` redacted field by field, or ``None`` when its format is not known."""
        for pattern, prefix, kinds in _RECORDS:
            if (found := pattern.fullmatch(line)) is not None:
                fields = zip(kinds, found.groups(), strict=True)
                return prefix + ",".join(self._field(kind, value) for kind, value in fields)
        return None

    def _field(self, kind: str, value: str) -> str:
        if kind == _NAME:
            return self._name(value)
        if kind == _ADDRESS:
            return self._mac(value)
        # Its separators stay, so that a UUID still looks like one to a decoder.
        return value if kind == _KEPT else re.sub("[^.-]", "0", value)

    def _after(self, known: re.Pattern[str], text: str, reasons: set[str]) -> str:
        """``text`` redacted, but for the numbers ``known`` accounts for at its start."""
        start = known.match(text)
        end = start.end() if start is not None else 0
        return text[:end] + self._parts(text[end:], reasons)

    def _parts(self, text: str, reasons: set[str]) -> str:
        def replace(match: re.Match[str]) -> str:
            kind, value = str(match.lastgroup), match[0]
            if kind == "mac":
                return self._mac(value)
            if kind == "version":
                return value
            if kind == "word":
                if value.isdecimal():
                    reasons.add(REASON_NUMBER)
                    return _mask(value)
                if value.upper() in _VOCABULARY:
                    return value
                reasons.add(REASON_TEXT)
                return _mask(value)
            if kind == "ipv4":
                reasons.add(REASON_ADDRESS)
                return f"192.0.2.{1 + self._digest('ip', value)[0] % 254}"
            if kind == "ipv6":
                reasons.add(REASON_ADDRESS)
                return re.sub("[0-9A-Fa-f]", "0", value)
            if kind == "nmea":
                reasons.add(REASON_POSITION)
                return value[:6] + _mask(value[6:])
            reasons.add(REASON_NUMBER if kind == "decimal" else REASON_TEXT)
            return _mask(value)

        return _PART.sub(replace, text)

    def _name(self, name: str) -> str:
        """A stand-in for each part of a name between its commas."""
        return ",".join(
            f"name-{self._digest('name', part)[:3].hex()}" if part.strip(" ") else part
            for part in name.split(",")
        )

    def _mac(self, address: str) -> str:
        """A synthetic address: unicast and locally administered, so no vendor's.

        Always in lower case. Following the case of the original would tell
        whether that has letters in it. The address that means everybody is
        nobody's, and stays.
        """
        if _EVERYONE.fullmatch(address):
            return address.lower()
        octets = bytearray(self._digest("mac", address.upper().replace("-", ":")))
        octets[0] = (octets[0] & 0xFE) | 0x02
        separators = re.findall("[:-]", address)
        parts = [f"{octets[i % len(octets)]:02x}" for i in range(len(separators) + 1)]
        return parts[0] + "".join(s + p for s, p in zip(separators, parts[1:], strict=True))

    def _digest(self, kind: str, value: str) -> bytes:
        message = f"{kind}:{value}".encode("utf-8", "surrogatepass")
        return hmac.new(self._salt, message, hashlib.blake2b).digest()
