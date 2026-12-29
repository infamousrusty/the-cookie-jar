"""Samples whose content is known."""

from __future__ import annotations

import numpy as np


def carrier(hertz, rate, count, dbfs=0.0, first=0):
    """One frequency, with an angle that goes on from piece to piece."""
    turns = np.arange(first, first + count) * (hertz / rate) % 1
    return (10 ** (dbfs / 20) * np.exp(2j * np.pi * turns)).astype(np.complex64)


def noise(count, dbfs, seed=1):
    """White noise with this power over the whole band."""
    parts = np.random.default_rng(seed).normal(0, np.sqrt(0.5), (count, 2))
    return (10 ** (dbfs / 20) * (parts @ np.array([1, 1j]))).astype(np.complex64)


def decibels(power):
    return 10 * np.log10(np.maximum(power, 1e-30))


def mean_level(samples):
    return float(decibels(np.mean(np.abs(samples) ** 2)))


def as_bytes(samples, kind="u1", middle=127.5, scale=127.5):
    """As a radio gives them."""
    parts = np.asarray(samples).astype(np.complex64).view(np.float32) * scale + middle
    if np.dtype(kind).kind != "f":
        limits = np.iinfo(kind)
        parts = np.clip(np.rint(parts), limits.min, limits.max)
    return parts.astype(kind).tobytes()
