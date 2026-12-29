"""What a decoder is made for, worked out from the published formats of the senders.

Nothing here was received anywhere. Every function gives complex samples with the channel
at zero and a level of 1, so a test can put them wherever it needs them in a band.
"""

from __future__ import annotations

import math

import numpy as np


def silence(seconds, rate):
    return np.zeros(round(seconds * rate), np.complex64)


def around(piece, before_s, after_s, rate):
    return np.concatenate((silence(before_s, rate), piece, silence(after_s, rate)))


def shifted(samples, hertz, rate, dbfs=0.0):
    """The same at another place in the band."""
    turns = np.arange(len(samples)) * (hertz / rate) % 1
    return (samples * 10 ** (dbfs / 20) * np.exp(2j * np.pi * turns)).astype(np.complex64)


def from_frequency(hertz, rate):
    """A carrier that goes to and fro by this much."""
    return np.exp(2j * np.pi * np.cumsum(hertz) / rate).astype(np.complex64)


def held(values, each_s, rate):
    """Every value for as long as this, however that fits the samples."""
    edges = np.rint(np.arange(len(values) + 1) * each_s * rate).astype(int)
    return np.repeat(np.asarray(values, dtype=float), np.diff(edges))


def bits_of(number, count):
    return [number >> (count - 1 - i) & 1 for i in range(count)]


# --- a thermometer of the "Nexus" kind, on and off, 433.92 MHz ---


def thermometer(rate, *, ident=0x5C, channel=2, celsius=-4.2, humidity=55):
    """The length of the pause after a pulse is the bit. The message comes twelve times."""
    word = [
        *bits_of(ident, 8),
        *(1, 0),
        *bits_of(channel - 1, 2),
        *bits_of(round(celsius * 10) & 0xFFF, 12),
        *(1, 1, 1, 1),
        *bits_of(humidity, 8),
    ]
    pauses = [2 if bit else 1 for bit in word] * 12
    for i in range(len(word), len(pauses) + len(word) // 12, len(word) + 1):
        pauses.insert(i, 4)
    pieces = [silence(0.001, rate)]
    for pause in [4, *pauses]:
        pieces += [np.ones(round(0.0005 * rate), np.complex64), silence(pause / 1000, rate)]
    return np.concatenate(pieces)


# --- an aircraft, 1090 MHz ---


def _crc24(data):
    rest = 0
    for byte in data:
        rest ^= byte << 16
        for _ in range(8):
            rest = rest << 1 ^ (0x1FFF409 if rest & 0x800000 else 0)
    return (rest & 0xFFFFFF).to_bytes(3, "big")


def _squitter(address, message):
    data = bytes([17 << 3 | 5]) + address.to_bytes(3, "big") + message.to_bytes(7, "big")
    return data + _crc24(data)


def call_sign(address, name):
    letters = " ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    word = 4 << 51 | 3 << 48
    for i, letter in enumerate(name.ljust(8)):
        code = ord(letter) if letter.isdigit() else letters.index(letter) or 32
        word |= code << (42 - 6 * i)
    return _squitter(address, word)


def _zones(latitude):
    if abs(latitude) >= 87:
        return 1 if abs(latitude) > 87 else 2
    part = (1 - math.cos(math.pi / 30)) / math.cos(math.radians(latitude)) ** 2
    return math.floor(2 * math.pi / math.acos(1 - part))


def position(address, latitude, longitude, feet, *, odd):
    """Half of a position. It takes an even one and an odd one to know it."""
    tall = 360 / (60 - odd)
    y = math.floor(131072 * (latitude % tall) / tall + 0.5)
    found = tall * (y / 131072 + math.floor(latitude / tall))
    wide = 360 / max(_zones(found) - odd, 1)
    x = math.floor(131072 * (longitude % wide) / wide + 0.5)
    steps = (feet + 1000) // 25
    height = (steps >> 4) << 5 | 1 << 4 | steps & 15
    word = 11 << 51 | height << 36 | odd << 34 | (y & 0x1FFFF) << 17 | x & 0x1FFFF
    return _squitter(address, word)


def mode_s(data, rate=2_400_000):
    """A message as pulses of half a microsecond."""
    fine = 12_000_000
    chips = [1, 0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0]
    for byte in data:
        for bit in bits_of(byte, 8):
            chips += [bit, 1 - bit]
    shape = held([*chips, 0, 0], 0.5e-6, fine)
    step = fine // rate
    shape = np.append(shape, np.zeros(-len(shape) % step))
    return shape.reshape(-1, step).mean(axis=1).astype(np.complex64)


# --- HDLC, for ships and for amateurs ---


def _crc16(data):
    rest = 0xFFFF
    for byte in data:
        rest ^= byte
        for _ in range(8):
            rest = rest >> 1 ^ (0x8408 if rest & 1 else 0)
    return (rest ^ 0xFFFF).to_bytes(2, "little")


def _hdlc(data, before):
    """The levels of a frame: flags, no more than five ones in a row, and a zero is a change
    of the level."""
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    bits, ones = [], 0
    for byte in data + _crc16(data):
        for bit in reversed(bits_of(byte, 8)):
            bits.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                bits.append(0)
                ones = 0
    level, levels = 1, []
    for bit in [*before, *flag, *bits, *flag, 0, 0]:
        level = level if bit else -level
        levels.append(level)
    return levels


# --- a ship, 162 MHz ---


def ship_report(mmsi, latitude, longitude, *, knots, course):
    """Message 1: where it is."""
    bits = [
        *bits_of(1, 6),
        *bits_of(0, 2),
        *bits_of(mmsi, 30),
        *bits_of(0, 4),
        *bits_of(128, 8),
        *bits_of(round(knots * 10), 10),
        1,
        *bits_of(round(longitude * 600_000) & 0xFFFFFFF, 28),
        *bits_of(round(latitude * 600_000) & 0x7FFFFFF, 27),
        *bits_of(round(course * 10), 12),
        *bits_of(511, 9),
        *bits_of(30, 6),
        *([0] * 25),
    ]
    return _octets(bits)


def ship_name(mmsi, name):
    """Message 24, part A: what it is called."""
    letters = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"
    bits = [*bits_of(24, 6), 0, 0, *bits_of(mmsi, 30), 0, 0]
    for letter in name.ljust(20, "@"):
        bits += bits_of(letters.index(letter), 6)
    return _octets([*bits, *([0] * (-len(bits) % 8))])


def _octets(bits):
    return bytes(int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8))


def ship(data, rate):
    """9,600 bits in a second with soft edges. A frame's octets go out as they are, and
    HDLC sends the lowest bit first."""
    levels = _hdlc(data, before=[0, 1] * 12)
    fine = held([0] * 4 + levels + [0] * 4, 1 / 9_600, rate)
    spread = math.sqrt(math.log(2)) / (2 * math.pi * 0.4 * 9_600) * rate
    places = np.arange(-round(4 * spread), round(4 * spread) + 1)
    soft = np.exp(-(places**2) / (2 * spread**2))
    return from_frequency(np.convolve(fine, soft / soft.sum(), "same") * 2_400, rate)


# --- an amateur's beacon, 144.8 MHz ---


def _address(call, last):
    name, _, number = call.partition("-")
    letters = bytes(ord(letter) << 1 for letter in name.ljust(6))
    return letters + bytes([0x60 | int(number or 0) << 1 | last])


def packet(sender, to, text, path=()):
    calls = [to, sender, *path]
    head = b"".join(_address(call, i == len(calls) - 1) for i, call in enumerate(calls))
    return head + b"\x03\xf0" + text.encode("latin-1")


def packet_radio(data, rate):
    """Two tones, 1,200 bits in a second, on a carrier with narrow FM."""
    levels = _hdlc(data, before=[0, 1, 1, 1, 1, 1, 1, 0] * 40)
    tones = held([1_200 if level > 0 else 2_200 for level in levels], 1 / 1_200, rate)
    return from_frequency(3_000 * np.sin(2 * np.pi * np.cumsum(tones) / rate), rate)


# --- a message to an aircraft, 131 MHz ---


def acars(label, text, *, registration=".G-TEST", rate):
    """Tones of 1,200 and 2,400 Hz as the loudness of a carrier. A lower tone is a change."""

    def odd(code):
        return code | (0 if bin(code).count("1") % 2 else 0x80)

    body = [odd(ord(c)) for c in f"2{registration}\x15{label}1\x02{text}"] + [odd(3)]
    rest = 0
    for byte in body:
        rest ^= byte
        for _ in range(8):
            rest = rest >> 1 ^ (0x8408 if rest & 1 else 0)
    octets = [*([0xFF] * 16), *map(odd, b"+*\x16\x16\x01"), *body, *rest.to_bytes(2, "little")]
    octets.append(odd(0x7F))
    bits = [bit for octet in octets for bit in reversed(bits_of(octet, 8))]
    before, tones = 1, []
    for bit in bits:
        tones.append(2_400 if bit == before else 1_200)
        before = bit
    angle = 2 * np.pi * np.cumsum(held(tones, 1 / 2_400, rate)) / rate
    return ((1 + 0.8 * np.sin(angle)) / 1.8).astype(np.complex64)


# --- the beginning of a LoRa message ---


def chirps(rate, *, spread=9, width_hz=125_000, count=8, seconds_of_data=0.1):
    """The same upward sweep again and again, two different ones, two and a quarter
    downwards, and then sweeps that begin anywhere."""
    long = 2**spread / width_hz

    def sweep(begin=0.0, share=1.0, down=False):
        places = (np.arange(round(long * share * rate)) / (long * rate) + begin) % 1
        hertz = (places - 0.5) * width_hz
        return -hertz if down else hertz

    some = np.random.default_rng(7).random(max(1, round(seconds_of_data / long)))
    pieces = [sweep()] * count + [sweep(8 / 2**spread), sweep(16 / 2**spread)]
    pieces += [sweep(down=True), sweep(down=True), sweep(share=0.25, down=True)]
    return from_frequency(np.concatenate([*pieces, *map(sweep, some)]), rate)
