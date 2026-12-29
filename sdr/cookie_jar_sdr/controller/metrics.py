"""How the platform does, as numbers in the text format of Prometheus.

They are the numbers that the console shows, for a program that keeps them and gives alarm. They
say nothing of what was heard: no frequency, no signal and nobody's name.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Final, NamedTuple

from .. import __version__
from ..contracts import DecoderState, RecordingState, ScanState
from ..interface.operations import Metrics
from .decoders import Decoders
from .desk import Desk, Handler, Reply, Request
from .recordings import Recordings
from .registry import Registry
from .scans import Scans

_PREFIX: Final = "cookie_jar_sdr_"
_Labels = dict[str, str]
_Sample = tuple[_Labels, float]


class _Family(NamedTuple):
    """One number, of everything that has it. ``kind`` is ``gauge`` or ``counter``."""

    name: str
    kind: str
    help: str
    samples: list[_Sample]


class Measuring:
    """What :mod:`.service` offers to a program that collects numbers."""

    def __init__(
        self, registry: Registry, scans: Scans, decoders: Decoders, recordings: Recordings
    ) -> None:
        self._registry = registry
        self._scans = scans
        self._decoders = decoders
        self._recordings = recordings

    def handlers(self) -> dict[str, Handler]:
        return {"metrics.read": self.read}

    async def read(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        free = await self._recordings.disk_free()
        return Reply(Metrics(text=in_words(self._families(free))))

    def _families(self, free: int) -> Iterator[_Family]:
        yield _Family("info", "gauge", "The version that runs", [({"version": __version__}, 1)])
        yield _Family(
            "node_connected",
            "gauge",
            "Whether a machine with radios is connected",
            [
                ({"node": row.node_id, "name": row.name}, self._registry.is_connected(row.node_id))
                for row in self._registry.nodes.values()
            ],
        )
        yield from self._radios()
        yield from self._work()
        yield from self._files(free)

    def _radios(self) -> Iterator[_Family]:
        now = [
            (
                {"radio": radio.row.device_id, "name": radio.row.name},
                self._registry.radio_record(radio, with_place=False),
            )
            for radio in self._registry.radios.values()
        ]
        yield _Family(
            "radio_connected",
            "gauge",
            "Whether a radio is there",
            [(who, one.device.connected) for who, one in now],
        )
        told = [(who, one.status) for who, one in now if one.status and one.status.session_id]
        yield _Family(
            "radio_open", "gauge", "Whether a radio is open", [(who, 1) for who, _ in told]
        )
        gauges: tuple[tuple[str, str, str], ...] = (
            ("radio_level_dbfs", "level_dbfs", "How strong everything is that the radio gives"),
            ("radio_load", "load", "The part of its time that the work for a radio takes"),
            ("radio_overload", "overload", "Whether the radio is driven too hard"),
        )
        for name, field, says in gauges:
            values = [(who, getattr(status, field)) for who, status in told]
            yield _Family(name, "gauge", says, [(w, v) for w, v in values if v is not None])
        counters: tuple[tuple[str, str, str], ...] = (
            ("dropped", "dropped_samples", "Samples thrown away since the radio was opened"),
            ("missing", "missing_samples", "Samples that never came, by the clock: an estimate"),
            ("skipped_frames", "skipped_frames", "Spectra that could not be sent in time"),
        )
        for name, field, says in counters:
            yield _Family(
                f"radio_{name}_total",
                "counter",
                says,
                [(who, getattr(status, field)) for who, status in told],
            )

    def _work(self) -> Iterator[_Family]:
        jobs = [one.state for one in self._scans.jobs()]
        yield _Family(
            "scans",
            "gauge",
            "Scans that have not ended",
            [({"state": state.value}, jobs.count(state)) for state in ScanState if not state.ended],
        )
        decoders = [
            ({"decoder": one.decoder_id, "name": one.name, "kind": one.kind}, one)
            for one in self._decoders.records()
        ]
        yield _Family(
            "decoder_running",
            "gauge",
            "Whether a decoder is at work",
            [(who, one.state is DecoderState.RUNNING) for who, one in decoders],
        )
        for name, field, says in (
            ("results", "results", "Results of a decoder"),
            ("refused", "refused", "Results that were too many or damaged"),
            ("lost_samples", "lost_samples", "Samples that never reached a decoder"),
            ("restarts", "restarts", "Times that a decoder had to be started again"),
        ):
            yield _Family(
                f"decoder_{name}_total",
                "counter",
                says,
                [(who, getattr(one, field)) for who, one in decoders],
            )

        heard = [(who, one.reception) for who, one in decoders if one.reception]
        for name, field, says in (
            (
                "decoder_reception_messages",
                "messages",
                "Whole messages that a decoder got in the last minute",
            ),
            ("decoder_reception_positions", "positions", "Positions among these messages"),
            ("decoder_reception_senders", "senders", "Senders that a decoder has heard of late"),
            ("decoder_reception_too_strong", "too_strong", "Messages near the limit of the radio"),
            ("decoder_reception_signal_dbfs", "signal_dbfs", "The mean level of these messages"),
            ("decoder_reception_noise_dbfs", "noise_dbfs", "The level of what is between them"),
        ):
            told = [(who, getattr(one, field)) for who, one in heard]
            yield _Family(
                name,
                "gauge",
                says,
                [(who, value) for who, value in told if value is not None],
            )

    def _files(self, free: int) -> Iterator[_Family]:
        writing = [one.state is RecordingState.WRITING for one in self._recordings.records()]
        used, limit = self._recordings.room()
        for name, says, value in (
            ("recordings_running", "Recordings that have not ended", sum(writing)),
            ("recordings_bytes", "Room that all recordings take", used),
            ("recordings_limit_bytes", "Room that they may take", limit),
            ("disk_free_bytes", "Free room on the disk of the recordings", free),
        ):
            yield _Family(name, "gauge", says, [({}, value)])


def in_words(families: Iterable[_Family]) -> str:
    """The text format, version 0.0.4. A number that nothing has is left out."""
    lines = list[str]()
    for family in families:
        if not family.samples:
            continue
        name = _PREFIX + family.name
        lines += [f"# HELP {name} {family.help}", f"# TYPE {name} {family.kind}"]
        for labels, value in family.samples:
            inside = ",".join(f'{key}="{_quoted(text)}"' for key, text in labels.items())
            where = f"{name}{{{inside}}}" if inside else name
            lines.append(f"{where} {_number(value)}")
    return "\n".join(lines) + "\n"


def _quoted(text: str) -> str:
    return text.replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def _number(value: float) -> str:
    return repr(float(value)) if isinstance(value, float) else str(int(value))
