"""The generated files are up to date, and nothing else lies between them."""

from __future__ import annotations

import json

import export_sdr_schemas as export
from jsonschema import Draft202012Validator

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.interface import stream


def test_the_published_files_are_those_of_the_code():
    assert export.differences(export.TARGET) == [], "run: python scripts/export_sdr_schemas.py"


def test_the_check_sees_a_change_a_loss_and_a_stranger(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(export, "TARGET", tmp_path)
    assert export.main([]) == 0
    assert export.main(["--check"]) == 0
    (tmp_path / "error-codes.v1.txt").write_text("other\n", encoding="utf-8")
    (tmp_path / "sdr-node.v1.schema.json").unlink()
    (tmp_path / "stranger.json").write_text("{}", encoding="utf-8")
    assert export.differences(tmp_path) == [
        "error-codes.v1.txt",
        "sdr-node.v1.schema.json",
        "stranger.json",
    ]
    assert export.main(["--check"]) == 1
    assert "stranger.json" in capsys.readouterr().err
    assert export.main([]) == 0
    assert export.main(["--check"]) == 0


def test_every_example_passes_the_published_schema_and_the_class():
    folder = export.TARGET
    schema = json.loads((folder / "device-capabilities.v1.schema.json").read_text("utf-8"))
    validator = Draft202012Validator(schema)
    examples = sorted((folder / "examples").glob("*.json"))
    assert len(examples) == 21
    for path in examples:
        raw = path.read_bytes()
        validator.validate(json.loads(raw))
        assert c.decode(c.DeviceCapabilities, raw, strict=True)


def test_the_messages_of_a_stream_are_those_of_the_schema():
    published = json.loads((export.TARGET / "stream-messages.v1.schema.json").read_text("utf-8"))
    down = Draft202012Validator({**published, "anyOf": [{"$ref": "#/$defs/ToPage"}]})
    up = Draft202012Validator({**published, "anyOf": [{"$ref": "#/$defs/FromPage"}]})
    device = c.new_id(c.IdKind.DEVICE)
    status = c.DeviceStatus(device_id=device, at=c.now(), state=c.DeviceState.READY)
    peaks = c.Peaks(noise_dbfs=-90.0)
    for schema, messages in (
        (
            up,
            [
                stream.Watch(subscription=1, device_id=device),
                stream.Unwatch(subscription=1),
                stream.Drawn(subscription=1, sequence=2),
            ],
        ),
        (
            down,
            [
                stream.RadioStatus(status=status),
                stream.RadioRemoved(device_id=device),
                stream.StrongestSignals(subscription=1, found=peaks),
                stream.WatchRefused(subscription=1, code="not_found"),
                stream.Ended(code="not_signed_in"),
            ],
        ),
    ):
        other = up if schema is down else down
        for message in messages:
            data = json.loads(c.encode(message))
            schema.validate(data)
            assert not other.is_valid(data)
            assert not schema.is_valid({**data, "stranger": 1})
            assert not schema.is_valid({**data, "type": "stranger"})


def test_the_schema_of_every_record_is_closed_and_has_its_own_address():
    addresses = set()
    for name in c.RECORDS:
        schema = export.record_schema(name)
        addresses.add(schema["$id"])
        for definition in schema["$defs"].values():
            if "properties" in definition:
                assert definition["additionalProperties"] is False
    assert len(addresses) == len(c.RECORDS)
