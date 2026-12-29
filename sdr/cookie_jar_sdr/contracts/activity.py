"""What was heard, decoded, recorded and done (contract v1)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final

import msgspec
from msgspec import Meta

from . import ids
from .base import (
    PLAIN,
    Code,
    Contract,
    Count,
    Dbfs,
    Decibels,
    Hertz,
    Label,
    Name,
    Part,
    SampleRate,
    Seconds,
    Sha256,
    Slug,
    Text,
    UtcTime,
    Width,
    whole,
)
from .capabilities import Gain
from .catalogue import ReceiveMode
from .devices import DeviceId
from .scanning import JobId

EventId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.EVENT))]
DecoderId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.DECODER))]
ResultId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.RESULT))]
RecordingId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.RECORDING))]
AuditId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.AUDIT))]


class ContentClass(StrEnum):
    """How far something heard reaches into what somebody said or owns.

    The switches for storing, showing and passing on work by this class and not
    by decoder, so a new decoder cannot widen what is kept.
    """

    #: That there was a signal: frequency, level, time.
    SIGNAL = "signal"
    #: Sent out for everyone in reach: positions of aircraft and ships, weather.
    BEACON = "beacon"
    #: The number of a thing that belongs to somebody: tyre sensors, key fobs.
    IDENTIFIER = "identifier"
    #: Text addressed to somebody.
    MESSAGE = "message"
    SPEECH = "speech"


class SignalEvent(Contract, frozen=True, kw_only=True):
    """A signal, from the first to the last moment in which it was heard. It says nothing
    of its content.

    A scan comes and goes, so a signal can be older than its beginning here, and there
    can be times between beginning and end in which nobody listened.
    """

    event_id: EventId
    device_id: DeviceId
    started_at: UtcTime
    #: ``None`` as long as nobody has heard that it is over.
    ended_at: UtcTime | None = None
    last_heard_at: UtcTime
    #: So long was it listened to. With pauses in between it is less than the time from
    #: beginning to end.
    heard_s: Seconds
    #: It was there already when the radio came, or still there when it left. Then it
    #: lasted for longer than what is written here.
    cut_start: bool = False
    cut_end: bool = False
    frequency_hz: Hertz
    #: The band that holds 99 percent of its power.
    bandwidth_hz: Width
    #: The level of the whole signal, without the noise: the highest, and the mean.
    peak_dbfs: Dbfs
    mean_dbfs: Dbfs
    #: The level of the noise in the same band.
    noise_dbfs: Dbfs
    #: The radio was at its limit at some moment, so the levels are too low, and the
    #: signal may not exist at all.
    overload: bool = False
    job_id: JobId | None = None
    recording_id: RecordingId | None = None
    simulated: bool = False

    def __post_init__(self) -> None:
        if self.last_heard_at < self.started_at:
            raise ValueError("a signal was heard before it began")
        if self.ended_at is not None and self.ended_at < self.last_heard_at:
            raise ValueError("a signal ends before it was heard last")
        if self.mean_dbfs > self.peak_dbfs:
            raise ValueError("a mean level is above the peak")


#: Why a decoder is in its state, besides the error codes. Like those they are never renamed.
DECODER_REASONS: Final[dict[str, str]] = {
    "taken_by_person": "A person has the radio, and it is tuned to another place.",
    "taken_by_decoder": "Another decoder has the radio, and both do not fit into its band.",
    "no_decoder": "The program for this kind does not run on the machine of the radio.",
    "too_slow": "The program does not keep up with the radio, or it hangs.",
    "too_many_restarts": "The program has ended too often within an hour.",
    "decoder_ended": "The program has ended by itself.",
    "decoder_missing": "The program is not installed there.",
    "cannot_start": "The program could not be started.",
}


class DecoderState(StrEnum):
    """The life of a decoder worker."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    #: Its radio is with a person or listens elsewhere. This is not a failure.
    PAUSED = "paused"
    #: It ended without being asked to and is started again after a wait.
    RESTARTING = "restarting"
    #: It failed too often. It stays down until a person starts it.
    FAILED = "failed"


class ReceptionReport(Part, frozen=True, kw_only=True):
    """How well a decoder receives, in the time that its program counts, up to now.

    The levels are those of the program, about its own band. A program that keeps no count of
    these things gives none of them.
    """

    #: The time that it covers. Right after the start that is less than usual.
    seconds: Annotated[float, Meta(ge=0, le=3600)]
    #: Messages that were whole, and how many of them said where the sender is.
    messages: Count
    positions: Count = 0
    #: Senders that it has heard of late.
    senders: Count = 0
    #: The mean of the messages, and of what is there between them.
    signal_dbfs: Dbfs | None = None
    noise_dbfs: Dbfs | None = None
    #: Messages near the limit of the radio. If there are many of them, the gain is too high.
    too_strong: Count = 0


class Area(Part, frozen=True, kw_only=True):
    """A circle on the ground. Decoders leave out what is not in it."""

    latitude: Annotated[float, Meta(ge=-90, le=90)]
    longitude: Annotated[float, Meta(ge=-180, le=180)]
    radius_km: Annotated[float, Meta(gt=0, le=1000)]


class DecoderLimits(Part, frozen=True, kw_only=True):
    """What one decoder may use."""

    memory_mib: Annotated[int, Meta(ge=16, le=4096)] = 256
    results_per_s: Annotated[int, Meta(ge=1, le=1000)] = 50
    restarts_per_hour: Annotated[int, Meta(ge=0, le=60)] = 6
    #: Silence of the program itself, not of the band, before it counts as hung.
    silence_s: Annotated[float, Meta(ge=5, le=3600)] = 60.0


class DecoderInstance(Contract, frozen=True, kw_only=True):
    """One decoder at work on one radio."""

    decoder_id: DecoderId
    #: The kind in the catalogue, such as ``rtl433``.
    kind: Slug
    name: Name
    device_id: DeviceId
    frequency_hz: Hertz
    #: The settings with which it opens the radio, if nobody has it.
    automatic_gain: bool = False
    gain: Gain | None = None
    correction_ppm: Annotated[float, Meta(ge=-1000, le=1000)] = 0.0
    enabled: bool
    state: DecoderState
    #: Why it waits: an error code, or a word of ``DECODER_REASONS``.
    reason: Code | None = None
    program_version: Label = ""
    limits: DecoderLimits = DecoderLimits()
    #: Only what is in here is told and kept, for kinds that tell where something is.
    area: Area | None = None
    restarts: Count = 0
    results: Count = 0
    #: Results that were left out, because there were too many or they were damaged.
    refused: Count = 0
    #: Results that were left out because they were not about anything in the area.
    outside: Count = 0
    #: ``None`` while it does not work, or if its program does not say.
    reception: ReceptionReport | None = None
    #: Samples that never reached the program.
    lost_samples: Count = 0
    last_result_at: UtcTime | None = None
    error: Code | None = None
    changed_at: UtcTime

    def __post_init__(self) -> None:
        if self.automatic_gain and self.gain is not None:
            raise ValueError("gain is either automatic or a value")


class IdMode(StrEnum):
    """What ``subject`` is."""

    #: As sent, for beacons.
    PLAIN = "plain"
    #: A keyed hash that means nothing outside this installation.
    HASHED = "hashed"
    NONE = "none"


FieldName = Annotated[str, Meta(pattern=whole(r"[a-z][a-z0-9_]{0,47}"))]
#: One short word, such as a model or a callsign. No sentence fits.
FieldText = Annotated[str, Meta(max_length=40, pattern=whole(r"[A-Za-z0-9._+/:-]*"))]
FieldNumber = Annotated[float, Meta(ge=-1e15, le=1e15)]
FieldCount = Annotated[int, Meta(ge=-(2**53) + 1, le=2**53 - 1)]
FieldValue = FieldText | FieldCount | FieldNumber | bool


class DecoderPlace(Part, frozen=True, kw_only=True):
    """Where a decoder can listen, and how much of the band it needs there."""

    name: Name
    frequency_hz: Hertz
    bandwidth_hz: Width
    sample_rate_sps: SampleRate


class DecoderSubject(Part, frozen=True, kw_only=True):
    """What a decoder can tell of one sort of thing. Nothing else is kept."""

    kind: Slug
    id_mode: IdMode
    #: The names of the fields, each with its unit.
    fields: tuple[FieldName, ...]


class DecoderKind(Contract, frozen=True, kw_only=True):
    """A decoder that this platform has."""

    kind: Slug
    title: Name
    about: Text
    #: The program that does the work, and its licence.
    program: Label
    licence: Label
    content: ContentClass
    places: Annotated[tuple[DecoderPlace, ...], Meta(min_length=1, max_length=32)]
    subjects: tuple[DecoderSubject, ...]
    #: Why it cannot be used, if it cannot.
    locked: Text | None = None


class DecoderResult(Contract, frozen=True, kw_only=True):
    """One thing that a decoder understood.

    ``fields`` holds single values with a unit in the name, and words but no
    sentences. Text that somebody wrote goes to ``text`` alone, and only where the
    class of the result may be kept; otherwise ``text_length`` says that there was
    some. Whether a *number* in ``fields`` identifies somebody is for the part that
    reads the decoder's output to know; no form can tell.
    """

    result_id: ResultId
    decoder_id: DecoderId
    device_id: DeviceId
    heard_at: UtcTime
    #: What it is about, such as ``aircraft`` or ``sensor``.
    subject_kind: Slug
    subject: Annotated[str, Meta(max_length=80, pattern=PLAIN)] = ""
    id_mode: IdMode = IdMode.NONE
    content: ContentClass
    frequency_hz: Hertz | None = None
    level_dbfs: Dbfs | None = None
    #: How far it was above the noise, if the program has measured that.
    snr_db: Decibels | None = None
    fields: Annotated[dict[FieldName, FieldValue], Meta(max_length=64)] = msgspec.field(
        default_factory=dict
    )
    text: Text | None = None
    #: Of the whole text, also where less of it or nothing is kept.
    text_length: Count = 0
    simulated: bool = False

    def __post_init__(self) -> None:
        if (self.id_mode is IdMode.NONE) != (not self.subject):
            raise ValueError("a subject and its id mode must be given together")
        if self.id_mode is IdMode.PLAIN and self.content is not ContentClass.BEACON:
            raise ValueError("only a beacon is named as it was sent")
        if self.text is not None and self.content is not ContentClass.MESSAGE:
            raise ValueError("only a message has text")
        if self.text is not None and self.text_length < len(self.text):
            raise ValueError("a text is longer than its length")


#: Why a recording has ended before its time, besides the error codes. Like those they are
#: never renamed.
RECORDING_REASONS: Final[dict[str, str]] = {
    "nothing_came": "Nothing came from the radio for a while. Its machine may have been away.",
    "other_rate": "The radio was set to another rate, and a file has only one.",
    "largest_file": "The file has reached the largest size that there is.",
}


class RecordingKind(StrEnum):
    """What a recording holds."""

    AUDIO = "audio"  # WAV, 16 bit
    IQ = "iq"  # SigMF, one filtered channel


class RecordingState(StrEnum):
    """The life of a recording."""

    WRITING = "writing"
    COMPLETE = "complete"
    #: It broke off. What was written is kept and marked.
    PARTIAL = "partial"
    #: The file is deleted. The row stays until the retention of the audit ends.
    DELETED = "deleted"


class Recording(Contract, frozen=True, kw_only=True):
    """A recording and where it came from. The file's name is its id."""

    recording_id: RecordingId
    kind: RecordingKind
    content: ContentClass
    state: RecordingState
    #: Why it broke off, or why there is nothing in it: an error code, or a word of
    #: ``RECORDING_REASONS``.
    reason: Code | None = None
    device_id: DeviceId
    frequency_hz: Hertz
    bandwidth_hz: Width
    #: How it was received. Absent where the samples themselves were written.
    mode: ReceiveMode | None = None
    #: Of the file. Absent as long as nothing was heard.
    sample_rate_sps: SampleRate | None = None
    started_at: UtcTime
    length_s: Seconds = 0.0
    #: Of the file as it can be fetched.
    size_bytes: Count = 0
    #: Samples of the file that nobody has heard. There is silence in their place.
    lost_samples: Count = 0
    #: The converter of the radio was at its limit at some moment.
    overload: bool = False
    #: Of the file as it can be fetched.
    sha256: Sha256 | None = None
    #: Who or what started it.
    started_by: Name
    #: The scan that has made it, and the signal that it was made of.
    job_id: JobId | None = None
    event_id: EventId | None = None
    delete_after: UtcTime
    simulated: bool = False

    def __post_init__(self) -> None:
        if (self.state is RecordingState.COMPLETE) and self.sha256 is None:
            raise ValueError("a complete recording has a checksum")
        if (self.kind is RecordingKind.AUDIO) != (self.mode is not None):
            raise ValueError("a mode is given exactly for sound")


class Outcome(StrEnum):
    """How an audited action ended."""

    DONE = "done"
    REFUSED = "refused"
    FAILED = "failed"


class AuditEvent(Contract, frozen=True, kw_only=True):
    """Who did what to what, and how it ended. Never what was heard."""

    audit_id: AuditId
    at: UtcTime
    #: The user id, or the name of a service.
    actor: Name
    #: A dotted verb such as ``device.lease``.
    action: Annotated[str, Meta(pattern=whole(r"[a-z][a-z_]*(\.[a-z_]+)+"), max_length=60)]
    object_id: Label = ""
    outcome: Outcome
    code: Code | None = None
    #: The client's address as the entry service saw it.
    address: Annotated[str, Meta(max_length=45, pattern=PLAIN)] = ""
