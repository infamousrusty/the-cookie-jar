"""One valid record of every kind, with every optional field filled in."""

from __future__ import annotations

import datetime as dt

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.contracts.activity import RecordingKind
from cookie_jar_sdr.hardware import rtl2832u

START = dt.datetime(2026, 12, 27, 12, 0, 0, tzinfo=dt.UTC)
LATER = START + dt.timedelta(seconds=30)

NODE = c.new_id(c.IdKind.NODE)
DEVICE = c.new_id(c.IdKind.DEVICE)
SESSION = c.new_id(c.IdKind.SESSION)
USER = c.new_id(c.IdKind.USER)
JOB = c.new_id(c.IdKind.JOB)
PROFILE = c.new_id(c.IdKind.PROFILE)
BOOKMARK = c.new_id(c.IdKind.BOOKMARK)
DECODER = c.new_id(c.IdKind.DECODER)
RECORDING = c.new_id(c.IdKind.RECORDING)


def configuration(**changes: object) -> c.ReceiverConfiguration:
    """An ordinary setting of an RTL-SDR stick."""
    fields: dict[str, object] = {
        "device_id": DEVICE,
        "run": 3,
        "revision": 7,
        "centre_hz": 100_000_000,
        "sample_rate_sps": 2_400_000,
        "gain": 28.0,
        "correction_ppm": 1.0,
    }
    return c.ReceiverConfiguration(**{**fields, **changes})  # type: ignore[arg-type]


def records() -> dict[str, c.Contract]:
    """A record for each published schema, under the name of the schema."""
    return {
        "sdr-node": c.SDRNode(
            node_id=NODE,
            name="Loft",
            kind=c.NodeKind.REMOTE,
            state=c.NodeState.ONLINE,
            software="0.1.0",
            machine="aarch64",
            created_at=START,
            last_seen_at=LATER,
        ),
        "sdr-device": c.SDRDevice(
            device_id=DEVICE,
            node_id=NODE,
            driver="rtlsdr",
            drivers=("rtlsdr", "soapy"),
            name="Discone",
            state=c.DeviceState.READY,
            connected=True,
            model="NESDR SMArt v4",
            chip="R820T",
            locator="usb:1-4:0bda:2838:00000001",
            antenna="Discone, 8 m",
            created_at=START,
            last_seen_at=LATER,
        ),
        "device-capabilities": rtl2832u.r820t(DEVICE, START),
        "device-status": c.DeviceStatus(
            device_id=DEVICE,
            at=LATER,
            state=c.DeviceState.IN_USE,
            session_id=SESSION,
            configuration=configuration(),
            locked=None,
            level_dbfs=-21.5,
            overload=True,
            dropped_samples=512,
            missing_samples=1024,
            skipped_frames=2,
            load=0.12,
            error="bad_frame",
        ),
        "receiver-configuration": configuration(),
        "receiver-session": c.ReceiverSession(
            session_id=SESSION,
            device_id=DEVICE,
            state=c.SessionState.CLOSED,
            configuration=configuration(),
            started_at=START,
            ended_at=LATER,
            error="bad_frame",
            samples=72_000_000,
            dropped_samples=512,
            missing_samples=1024,
            reconnects=1,
        ),
        "receiver-lease": c.ReceiverLease(
            lease_id=c.new_id(c.IdKind.LEASE),
            device_id=DEVICE,
            purpose=c.LeasePurpose.MANUAL,
            holder_id=USER,
            holder_name="operator",
            term=4,
            fence=19,
            acquired_at=START,
            expires_at=LATER,
        ),
        "scan-profile": c.ScanProfile(
            profile_id=PROFILE,
            name="Airband",
            mode=c.ScanMode.RANGE,
            ranges=(
                c.ScanRange(
                    low_hz=118_000_000,
                    high_hz=137_000_000,
                    step_hz=8_333,
                    mode=c.ReceiveMode.AM,
                    bandwidth_hz=8_000,
                ),
            ),
            priority=(c.PriorityChannel(bookmark_id=BOOKMARK, every_s=5.0),),
            lockouts=(c.Lockout(low_hz=121_500_000, high_hz=121_500_000),),
            detection=c.Detection(threshold=c.Threshold.FIXED, fixed_dbfs=-60.0),
            created_at=START,
            changed_at=LATER,
        ),
        "scan-job": c.ScanJob(
            job_id=JOB,
            profile_id=PROFILE,
            device_id=DEVICE,
            name="Airband",
            state=c.ScanState.COMPLETED,
            reason="stopped",
            position_hz=119_000_000,
            heard_share=0.12,
            round_s=41.5,
            rounds=3,
            signals=2,
            started_at=START,
            changed_at=LATER,
            ended_at=LATER,
        ),
        "frequency-bookmark": c.FrequencyBookmark(
            bookmark_id=BOOKMARK,
            name="Local station",
            frequency_hz=95_800_000,
            mode=c.ReceiveMode.WFM,
            bandwidth_hz=180_000,
            squelch_dbfs=-70.0,
            tags=("music", "fm band"),
            note="Strong here",
            created_at=START,
            changed_at=LATER,
        ),
        "band-plan": c.BandPlan(
            plan_id=c.new_id(c.IdKind.PLAN),
            name="Broadcast",
            region="United Kingdom",
            source="Test data",
            licence="CC0-1.0",
            entries=(
                c.BandEntry(
                    low_hz=87_500_000,
                    high_hz=108_000_000,
                    name="FM radio",
                    service="Broadcasting",
                    mode=c.ReceiveMode.WFM,
                    bandwidth_hz=180_000,
                    reception=c.Reception.GENERAL,
                ),
            ),
            changed_at=LATER,
        ),
        "signal-event": c.SignalEvent(
            event_id=c.new_id(c.IdKind.EVENT),
            device_id=DEVICE,
            started_at=START,
            last_heard_at=LATER,
            ended_at=LATER,
            heard_s=12.5,
            frequency_hz=118_500_000,
            bandwidth_hz=6_000,
            peak_dbfs=-31.0,
            mean_dbfs=-38.0,
            noise_dbfs=-82.0,
            job_id=JOB,
            recording_id=RECORDING,
            simulated=True,
        ),
        "decoder-kind": c.DecoderKind(
            kind="rtl-433",
            title="Wireless sensors",
            about="Thermometers and other sensors.",
            program="rtl_433 25.12",
            licence="GPL-2.0-or-later",
            content=c.ContentClass.BEACON,
            places=(
                c.DecoderPlace(
                    name="433.92 MHz",
                    frequency_hz=433_920_000,
                    bandwidth_hz=200_000,
                    sample_rate_sps=250_000,
                ),
            ),
            subjects=(
                c.DecoderSubject(
                    kind="sensor", id_mode=c.IdMode.HASHED, fields=("temperature_c", "model")
                ),
            ),
            locked="It is not reviewed yet.",
        ),
        "decoder-instance": c.DecoderInstance(
            decoder_id=DECODER,
            kind="rtl-433",
            name="Weather sensors",
            device_id=DEVICE,
            frequency_hz=433_920_000,
            enabled=True,
            state=c.DecoderState.PAUSED,
            program_version="25.12",
            area=c.Area(latitude=51.5, longitude=-0.12, radius_km=50.0),
            outside=4,
            reception=c.ReceptionReport(
                seconds=60.0,
                messages=1_200,
                positions=300,
                senders=12,
                signal_dbfs=-18.0,
                noise_dbfs=-32.0,
                too_strong=6,
            ),
            restarts=1,
            results=20,
            refused=1,
            error="bad_record",
            changed_at=LATER,
        ),
        "decoder-result": c.DecoderResult(
            result_id=c.new_id(c.IdKind.RESULT),
            decoder_id=DECODER,
            device_id=DEVICE,
            heard_at=LATER,
            subject_kind="sensor",
            subject="41",
            id_mode=c.IdMode.PLAIN,
            content=c.ContentClass.BEACON,
            frequency_hz=433_920_000,
            level_dbfs=-12.0,
            snr_db=21.5,
            fields={"temperature_c": 7.5, "battery_ok": True, "model": "Example", "channel": 1},
            simulated=True,
        ),
        "recording": c.Recording(
            recording_id=RECORDING,
            kind=RecordingKind.AUDIO,
            content=c.ContentClass.SPEECH,
            state=c.RecordingState.COMPLETE,
            device_id=DEVICE,
            frequency_hz=95_800_000,
            bandwidth_hz=200_000,
            mode=c.ReceiveMode.WFM,
            sample_rate_sps=48_000,
            started_at=START,
            length_s=30.0,
            size_bytes=2_880_044,
            lost_samples=0,
            sha256="0" * 64,
            started_by="operator",
            delete_after=LATER,
        ),
        "audit-event": c.AuditEvent(
            audit_id=c.new_id(c.IdKind.AUDIT),
            at=LATER,
            actor=USER,
            action="device.take_over",
            object_id=DEVICE,
            outcome=c.Outcome.REFUSED,
            code="not_offered",
            address="192.0.2.7",
        ),
    }
