"""Every record: what is read back, what is refused, and that both checks agree.

A record is checked twice in life: by its class inside the platform, and by the
published JSON Schema at whoever reads it outside. The tests put the same damaged
records before both and expect the same answer.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import re
from typing import Any

import msgspec
import pytest
from export_sdr_schemas import record_schema
from jsonschema import Draft202012Validator
from samples import BOOKMARK, DEVICE, JOB, LATER, START, configuration, records

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.contracts.base import PLAIN

NAMES = sorted(c.RECORDS)
OTHER = c.new_id(c.IdKind.DEVICE)
LATEST = LATER + dt.timedelta(seconds=1)


def _validator(name: str) -> Draft202012Validator:
    schema = record_schema(name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _refused(name: str, data: Any) -> bool:
    try:
        c.from_mapping(c.RECORDS[name], data, strict=True)
    except c.ContractError:
        return True
    return False


def _paths(node: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """Every place in a record, from the outside in."""
    found = [path] if path else []
    items = node.items() if isinstance(node, dict) else enumerate(node)
    for key, value in items:
        if isinstance(value, dict | list):
            found += _paths(value, (*path, key))
        else:
            found.append((*path, key))
    return found


def _with(data: Any, path: tuple[Any, ...], value: Any) -> Any:
    changed = copy.deepcopy(data)
    place = changed
    for key in path[:-1]:
        place = place[key]
    place[path[-1]] = value
    return changed


def test_there_is_a_sample_of_every_published_record():
    samples = records()
    assert sorted(samples) == NAMES
    assert all(type(samples[name]) is c.RECORDS[name] for name in NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_a_record_comes_back_as_it_was(name):
    record = records()[name]
    raw = c.encode(record)
    assert c.decode(c.RECORDS[name], raw, strict=True) == record
    _validator(name).validate(json.loads(raw))


@pytest.mark.parametrize("name", NAMES)
def test_the_class_and_the_schema_refuse_the_same_values(name):
    data = json.loads(c.encode(records()[name]))
    validator = _validator(name)
    # Values that no field may take, or only some: both checks must say the same.
    values = [None, True, -1, 1.5, 10**20, "", "x", "x" * 600, "a\nb", "a\u202eb", [], {}, [None]]
    tried = 0
    for path in _paths(data):
        for value in values:
            damaged = _with(data, path, value)
            by_schema = not validator.is_valid(damaged)
            by_class = _refused(name, damaged)
            tried += 1
            if by_class and not by_schema:
                # Only a rule between two fields, or the form of a date, may be
                # known to the class alone.
                with pytest.raises(c.ContractError) as refusal:
                    c.from_mapping(c.RECORDS[name], damaged)
                assert _only_the_class_can_know(str(refusal.value)), (path, value, refusal.value)
            else:
                assert by_class == by_schema, (path, value)
    assert tried > 50


def _only_the_class_can_know(message: str) -> bool:
    return "RFC3339" in message or "Expected" not in message


@pytest.mark.parametrize("name", NAMES)
def test_a_text_cannot_end_in_a_line_break(name):
    data = json.loads(c.encode(records()[name]))
    validator = _validator(name)
    checked = 0
    for path in _paths(data):
        value = data
        for key in path:
            value = value[key]
        if isinstance(value, str):
            damaged = _with(data, path, value + "\n")
            assert _refused(name, damaged), path
            if "RFC3339" not in _message(name, damaged):
                assert not validator.is_valid(damaged), path
            checked += 1
    assert checked


def _message(name: str, data: Any) -> str:
    with pytest.raises(c.ContractError) as refusal:
        c.from_mapping(c.RECORDS[name], data)
    return str(refusal.value)


@pytest.mark.parametrize("name", NAMES)
def test_a_missing_field_is_refused_exactly_when_it_is_required(name):
    data = json.loads(c.encode(records()[name]))
    validator = _validator(name)
    for key in data:
        short = {k: v for k, v in data.items() if k != key}
        if _refused(name, short) and validator.is_valid(short):
            assert "Expected" not in _message(name, short), key
        else:
            assert _refused(name, short) == (not validator.is_valid(short)), key


@pytest.mark.parametrize("name", NAMES)
def test_an_unknown_field_is_ignored_between_services_and_refused_from_outside(name):
    record = records()[name]
    data = {**json.loads(c.encode(record)), "added_later": 1}
    assert c.from_mapping(c.RECORDS[name], data) == record
    with pytest.raises(c.ContractError) as refusal:
        c.from_mapping(c.RECORDS[name], data, strict=True)
    assert refusal.value.code == "bad_record"
    assert "added_later" not in str(refusal.value)
    assert not _validator(name).is_valid(data)


def test_an_unknown_field_is_found_at_any_depth():
    data = json.loads(c.encode(records()["scan-profile"]))
    data["ranges"][0]["power_dbm"] = 10
    c.from_mapping(c.ScanProfile, data)
    with pytest.raises(c.ContractError, match="unknown field"):
        c.from_mapping(c.ScanProfile, data, strict=True)


@pytest.mark.parametrize("name", NAMES)
def test_a_newer_version_is_named_as_such(name):
    data = {**json.loads(c.encode(records()[name])), "v": 2}
    with pytest.raises(c.ContractError) as refusal:
        c.from_mapping(c.RECORDS[name], data)
    assert refusal.value.code == "newer_schema"


@pytest.mark.parametrize("version", [0, -1, "1", True, 1.5, None])
def test_a_wrong_version_is_a_bad_record(version):
    data = {**json.loads(c.encode(configuration())), "v": version}
    with pytest.raises(c.ContractError) as refusal:
        c.from_mapping(c.ReceiverConfiguration, data)
    assert refusal.value.code == "bad_record"


def test_a_record_without_a_version_is_refused():
    data = json.loads(c.encode(configuration()))
    del data["v"]
    with pytest.raises(c.ContractError, match="no version"):
        c.from_mapping(c.ReceiverConfiguration, data)


@pytest.mark.parametrize("raw", [b"", b"{", b"\xff\xfe", b"[]", b"null", b"7", b"[" * 100_000])
def test_what_is_not_a_record_is_refused(raw):
    with pytest.raises(c.ContractError) as refusal:
        c.decode(c.SDRNode, raw)
    assert refusal.value.code == "bad_record"


def test_a_refusal_never_repeats_what_was_sent():
    for secret in (
        "correct horse battery staple",
        "x - at correct horse battery",
        "x - at `horse`",
        "x - at `$.horse",
    ):
        for name, record in records().items():
            data = json.loads(c.encode(record))
            for path in _paths(data):
                damaged = _with(data, path, secret)
                if _refused(name, damaged):
                    assert "horse" not in _message(name, damaged), (name, path)


def test_a_refusal_names_the_place():
    data = json.loads(c.encode(records()["sdr-node"]))
    assert "`$.kind`" in _message("sdr-node", {**data, "kind": "x"})
    assert "`$.created_at`" in _message("sdr-node", {**data, "created_at": "yesterday"})


@pytest.mark.parametrize(
    "record",
    [
        configuration(gain=math.nan),
        configuration(gain=math.inf),
        configuration(correction_ppm=math.nan),
        msgspec.structs.replace(records()["decoder-result"], fields={"x": math.nan}),
        msgspec.structs.replace(records()["decoder-result"], fields={"x": math.inf}),
        msgspec.structs.replace(records()["sdr-node"], name="a\udcff"),
        msgspec.structs.replace(records()["sdr-node"], created_at=START.replace(tzinfo=None)),
        msgspec.structs.replace(
            records()["sdr-node"],
            created_at=START.astimezone(dt.timezone(dt.timedelta(hours=5))),
        ),
        msgspec.structs.replace(
            records()["device-capabilities"],
            gain=c.GainRange(unit=c.GainUnit.DB, values=(math.nan,), automatic=True),
        ),
    ],
)
def test_what_nobody_could_read_back_is_not_written(record):
    with pytest.raises(c.ContractError) as refusal:
        c.encode(record)
    assert refusal.value.code == "bad_record"


def test_a_gain_that_is_no_number_does_not_rise():
    with pytest.raises(ValueError, match="must rise"):
        c.GainRange(unit=c.GainUnit.DB, values=(1.0, math.nan, 2.0), automatic=True)


@pytest.mark.parametrize("name", ["device-status", "receiver-session"])
def test_a_record_inside_a_record_has_its_version_too(name):
    data = json.loads(c.encode(records()[name]))
    inner = data["configuration"]
    without = {**data, "configuration": {k: v for k, v in inner.items() if k != "v"}}
    assert "no version" in _message(name, without)
    assert not _validator(name).is_valid(without)
    with pytest.raises(c.ContractError) as refusal:
        c.from_mapping(c.RECORDS[name], {**data, "configuration": {**inner, "v": 2}})
    assert refusal.value.code == "newer_schema"


def test_a_measured_value_called_v_is_no_version():
    result = _result(fields={"v": 3})
    assert c.decode(c.DecoderResult, c.encode(result)) == result


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-27T17:00:00+05:00",
        "2026-12-27T12:00:00+00:00",
        "2026-12-27t12:00:00z",
        "2026-12-27 12:00:00Z",
        "2026-12-27T12:00:00.1234567Z",
        "2026-12-27T12:00:00Z\n",
        "0001-01-01T00:00:00Z",
        "yesterday",
    ],
)
def test_a_time_has_one_form(text):
    data = {**json.loads(c.encode(records()["sdr-node"])), "created_at": text}
    assert _refused("sdr-node", data)
    assert not _validator("sdr-node").is_valid(data)


@pytest.mark.parametrize(
    "mark", ["\u00ad", "\u200b", "\u200e", "\u061c", "\u2060", "\ufeff", "\u3164", "\u202e"]
)
def test_what_nobody_can_see_is_no_part_of_a_name(mark):
    data = {**json.loads(c.encode(records()["sdr-node"])), "name": f"41{mark}"}
    assert _refused("sdr-node", data)
    assert not _validator("sdr-node").is_valid(data)


def test_a_foreign_text_loses_exactly_what_no_record_holds():
    """Drivers make their names with it, so nothing may slip through between the two."""
    for number in range(0x110000):
        mark = chr(number)
        kept = c.as_plain(mark) == mark
        # A half of a pair is refused by JSON itself.
        if number < 0x3000 or not kept or number % 997 == 0:
            assert kept is bool(re.match(PLAIN, mark)), hex(number)
        assert re.match(PLAIN, c.as_plain(mark))
    assert c.as_plain("a\u3164b" * 40) == ("a?b" * 40)[:80]


def test_a_record_built_in_code_is_checked_before_it_is_written():
    wrong = msgspec.structs.replace(configuration(), centre_hz=-1)
    with pytest.raises(c.ContractError):
        c.encode(wrong)
    with pytest.raises(c.ContractError):
        c.checked(msgspec.structs.replace(configuration(), centre_hz=object()))


def _bookmark(**changes):
    return msgspec.structs.replace(records()["frequency-bookmark"], **changes)


@pytest.mark.parametrize(
    ("build", "why"),
    [
        (lambda: configuration(automatic_gain=True), "either automatic or a value"),
        (lambda: configuration(spectrum_size=256), "exactly when the radio delivers"),
        (lambda: configuration(delivery=c.Delivery.SPECTRUM), "exactly when the radio delivers"),
        *(
            (lambda n=name, ch=changes: msgspec.structs.replace(records()[n], **ch), why)
            for name, changes, why in (
                ("receiver-lease", {"holder_id": JOB}, "cannot have a lease"),
                ("receiver-lease", {"purpose": c.LeasePurpose.SCAN}, "cannot have a lease"),
                ("receiver-lease", {"purpose": c.LeasePurpose.DECODER}, "cannot have a lease"),
                ("receiver-session", {"device_id": OTHER}, "of another radio"),
                ("device-status", {"device_id": OTHER}, "of another radio"),
                ("receiver-session", {"ended_at": None}, "exactly when it has ended"),
                (
                    "receiver-session",
                    {"state": c.SessionState.RUNNING},
                    "exactly when it has ended",
                ),
                ("receiver-session", {"started_at": LATEST}, "ends before it begins"),
                ("scan-job", {"ended_at": None}, "exactly when it has ended"),
                ("scan-job", {"state": c.ScanState.MEASURING}, "exactly when it has ended"),
                ("scan-job", {"started_at": LATEST}, "ends before it begins"),
            )
        ),
        (
            lambda: msgspec.structs.replace(records()["receiver-lease"], expires_at=START),
            "must end after",
        ),
        (lambda: _bookmark(tags=("a", "a")), "given twice"),
        (lambda: c.ScanRange(low_hz=2, high_hz=2), "must end after"),
        (lambda: c.Lockout(low_hz=2, high_hz=1), "before it begins"),
        (lambda: c.Detection(threshold=c.Threshold.FIXED), "exactly when"),
        (lambda: c.Detection(fixed_dbfs=-50.0), "exactly when"),
        (lambda: c.BandEntry(low_hz=2, high_hz=2, name="x"), "must end after"),
        (
            lambda: msgspec.structs.replace(
                records()["signal-event"], ended_at=START, started_at=LATER
            ),
            "ends before",
        ),
        (
            lambda: msgspec.structs.replace(records()["signal-event"], mean_dbfs=-10.0),
            "above the peak",
        ),
        (
            lambda: msgspec.structs.replace(records()["recording"], sha256=None),
            "has a checksum",
        ),
    ],
)
def test_rules_between_two_fields(build, why):
    with pytest.raises(ValueError, match=why):
        build()


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"mode": c.ScanMode.BOOKMARKS}, "has bookmarks and no ranges"),
        ({"ranges": ()}, "has ranges and no bookmarks"),
        ({"bookmarks": (BOOKMARK,)}, "has ranges and no bookmarks"),
        ({"mode": c.ScanMode.ACTIVITY}, "exactly for a range scan"),
    ],
)
def test_a_scan_profile_fits_its_mode(changes, why):
    with pytest.raises(ValueError, match=why):
        msgspec.structs.replace(records()["scan-profile"], **changes)


def test_a_bookmark_scan_needs_no_ranges():
    profile = msgspec.structs.replace(
        records()["scan-profile"], mode=c.ScanMode.BOOKMARKS, ranges=(), bookmarks=(BOOKMARK,)
    )
    assert c.checked(profile) == profile


def test_bands_of_a_plan_are_in_order_and_do_not_overlap():
    plan = records()["band-plan"]
    first = plan.entries[0]
    beside = msgspec.structs.replace(first, low_hz=first.high_hz, high_hz=first.high_hz + 1)
    msgspec.structs.replace(plan, entries=(first, beside))
    for wrong in ((beside, first), (first, first)):
        with pytest.raises(ValueError, match="must not overlap"):
            msgspec.structs.replace(plan, entries=wrong)


def _result(**changes):
    return msgspec.structs.replace(records()["decoder-result"], **changes)


@pytest.mark.parametrize("content", sorted(set(c.ContentClass) - {c.ContentClass.BEACON}))
def test_only_a_beacon_is_named_as_it_was_sent(content):
    with pytest.raises(ValueError, match="only a beacon"):
        _result(content=content)
    _result(content=c.ContentClass.IDENTIFIER, id_mode=c.IdMode.HASHED)
    _result(content=c.ContentClass.IDENTIFIER, id_mode=c.IdMode.NONE, subject="")


def test_text_exists_only_in_a_message():
    with pytest.raises(ValueError, match="only a message has text"):
        _result(text="hello", text_length=5)
    message = {"content": c.ContentClass.MESSAGE, "id_mode": c.IdMode.HASHED}
    _result(**message, text="hello", text_length=5)
    _result(**message, text="hel", text_length=5)
    _result(**message, text_length=5)
    with pytest.raises(ValueError, match="longer than its length"):
        _result(**message, text="hello", text_length=4)


@pytest.mark.parametrize("text", ["Patient John Smith", "x" * 41, "a\tb", "é"])
def test_the_fields_of_a_result_hold_words_and_no_sentences(text):
    with pytest.raises(c.ContractError):
        c.encode(_result(fields={"message": text}))
    c.encode(_result(fields={"model": "Acurite-606TX", "flight": "BAW123", "code": ""}))


def test_a_subject_and_its_kind_belong_together():
    with pytest.raises(ValueError, match="given together"):
        _result(id_mode=c.IdMode.NONE)


def test_empty_fields_are_not_shared_between_results():
    result = c.DecoderResult(
        result_id=c.new_id(c.IdKind.RESULT),
        decoder_id=c.new_id(c.IdKind.DECODER),
        device_id=DEVICE,
        heard_at=LATER,
        subject_kind="sensor",
        content=c.ContentClass.SIGNAL,
    )
    result.fields["left"] = 1
    again = msgspec.convert({**msgspec.to_builtins(result), "fields": {}}, c.DecoderResult)
    assert again.fields == {}


@pytest.mark.parametrize("action", ["device.take_over", "scan_job.start", "users.create"])
def test_an_action_can_have_a_name_of_two_words(action):
    c.encode(msgspec.structs.replace(records()["audit-event"], action=action))


def test_times_are_utc():
    assert c.now().utcoffset() == START.utcoffset()
    data = json.loads(c.encode(records()["sdr-node"]))
    with pytest.raises(c.ContractError):
        c.from_mapping(c.SDRNode, {**data, "created_at": "2026-12-27T12:00:00"})


def test_a_person_comes_before_a_machine():
    order = sorted(c.PRIORITY, key=lambda purpose: c.PRIORITY[purpose], reverse=True)
    assert order == [c.LeasePurpose.MANUAL, c.LeasePurpose.DECODER, c.LeasePurpose.SCAN]
    assert set(c.PRIORITY) == set(c.LeasePurpose)


def test_the_scanner_has_the_states_of_the_specification():
    assert [state.value for state in c.ScanState] == [
        "idle",
        "loading_profile",
        "acquiring_receiver",
        "tuning",
        "settling",
        "measuring",
        "signal_detected",
        "holding",
        "resuming",
        "completed",
        "failed",
    ]


def test_a_list_that_is_far_too_long_is_not_looked_at():
    """To look at every entry would take long, and the answer is the same."""
    with pytest.raises(c.ContractError, match=r"too long - at `\$\.entries`"):
        c.from_mapping(c.BandPlan, {"v": 1, "entries": [{}] * 10_001})
