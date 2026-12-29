"""The console: the files that a browser gets, and the parts of it that need no browser.

The modules run in Node as they are shipped; ``test_browser.py`` has them in a browser.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import msgspec
import numpy as np
import pytest
from air import configuration, profile
from bench import CONSOLE, platform, run
from samples import DEVICE, START
from test_frames import AUDIO, SPECTRUM

from cookie_jar_sdr.api.console import OWN, SHARED, Console
from cookie_jar_sdr.contracts import (
    ERROR_CODES,
    DecoderState,
    Detection,
    Flag,
    ReceiveMode,
    Reception,
    Resume,
    ScanMode,
    ScanState,
    Timing,
)
from cookie_jar_sdr.contracts.activity import DECODER_REASONS, RECORDING_REASONS, RecordingState
from cookie_jar_sdr.contracts.frames import numbered
from cookie_jar_sdr.contracts.scanning import REASONS
from cookie_jar_sdr.hardware import rtl2832u
from cookie_jar_sdr.interface.catalogue import ProfileDraft
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.runtime import ConfigError
from cookie_jar_sdr.scanner.plan import make_plan

OURS, OF_THE_APP = CONSOLE
MODULES = sorted((Path(__file__).parent / "console").glob("*.test.js"))
NODE = shutil.which("node")


def test_the_image_and_the_folder_have_the_same_files():
    assert {path.name for path in OURS.iterdir()} == set(OWN)
    assert len(set(OWN) | set(SHARED)) == len(OWN) + len(SHARED)


def test_a_page_gets_its_files_and_nothing_else():
    async def check():
        async with platform(console=Console(CONSOLE)) as p:
            page = await p.http.get(p.address + "/")
            text = await page.text()
            assert page.status == 200
            assert page.headers["Content-Type"] == "text/html; charset=utf-8"
            policy = page.headers["Content-Security-Policy"]
            assert policy.startswith("default-src 'none'; script-src 'self'; ")
            assert "unsafe" not in policy
            assert "http" not in policy
            for name, value in {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Cache-Control": "no-cache",
            }.items():
                assert page.headers[name] == value
            # Nothing on it but files, so nothing that its policy would stop.
            assert "<style" not in text
            assert " style=" not in text
            assert '<script type="module" src="/assets/sdr.js"></script>' in text
            assert text.lower().count("<script") == 1
            for path in re.findall(r'(?:src|href)="([^"#]+)"', text):
                assert (await p.http.get(p.address + path)).status == 200

            kinds = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
            for name in (*OWN, *SHARED):
                if name == "index.html":
                    continue
                got = await p.http.get(f"{p.address}/assets/{name}")
                folder = OF_THE_APP if name in SHARED else OURS
                assert await got.read() == (folder / name).read_bytes()
                assert got.headers["Content-Type"].startswith(kinds[Path(name).suffix])
                mark = {"If-None-Match": got.headers["ETag"]}
                again = await p.http.get(f"{p.address}/assets/{name}", headers=mark)
                assert (again.status, await again.read()) == (304, b"")

    run(check())


def test_other_paths_are_refused_and_only_they_are_counted(monkeypatch):
    async def check():
        async with platform(console=Console(CONSOLE)) as p:
            counted = []
            monkeypatch.setattr(p.pace, "take", counted.append)
            for name in (*OWN, *SHARED):
                path = "/" if name == "index.html" else f"/assets/{name}"
                assert (await p.http.get(p.address + path)).status == 200
            assert counted == []
            others = (
                *("/index.html", "/assets/", "/assets/index.html", "/assets/app.js"),
                *("/assets/..%2findex.html", "/assets/%2e%2e/console.py", "//assets/sdr.js"),
            )
            for path in others:
                assert (await p.http.get(p.address + path)).status == 404, path
            assert len(counted) == len(others)
            assert (await p.http.post(p.address + "/")).status == 405
        async with platform() as p:
            assert (await p.http.get(p.address + "/")).status == 404

    run(check())


def test_a_console_without_one_of_its_files_does_not_start(tmp_path):
    assert Console.configured({}) is None
    both = os.pathsep.join(map(str, CONSOLE))
    configured = Console.configured({"SDR_CONSOLE": both})
    assert configured is not None
    assert len(configured.paths) == len(OWN) + len(SHARED)
    with pytest.raises(ConfigError, match=r"no folder in SDR_CONSOLE has app\.css"):
        Console((OURS,))
    (tmp_path / "index.html").mkdir()
    with pytest.raises(ConfigError, match=r"index\.html of the console cannot be read"):
        Console((tmp_path, *CONSOLE))


def _node(folder: Path, *arguments: str) -> str:
    if NODE is None:
        # GitHub's runners have Node, and there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for source in (*(OURS / name for name in OWN), *(OF_THE_APP / name for name in SHARED)):
        shutil.copyfile(source, folder / source.name)
    (folder / "package.json").write_text('{"type": "module"}', "utf-8")
    done = subprocess.run(
        [NODE, *arguments], cwd=folder, capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@pytest.mark.parametrize("module", MODULES, ids=lambda path: path.name)
def test_the_modules_in_node(module, tmp_path):
    stamp = {"time_us": 1_798_372_800_250_000, "flags": Flag.GAP | Flag.UNCALIBRATED}
    spectrum = replace(
        SPECTRUM,
        stamp=replace(SPECTRUM.stamp, frequency_hz=5_800_000_001, **stamp),
        levels=bytes(range(256)) * 4,
    )
    values = np.array([0, 1, -32_768, 32_767], "<i2")
    stamp |= {"flags": Flag.OVERLOAD | Flag.SQUELCHED}
    sound = replace(
        AUDIO, stamp=replace(AUDIO.stamp, **stamp), channels=1, samples=values.tobytes()
    )
    frames = {
        "spectrum": numbered(spectrum.encode(), 7, 2**32 - 1),
        "sound": numbered(sound.encode(), 9, 5),
        "two channels": AUDIO.encode(),
    }
    (tmp_path / "frames.json").write_text(
        json.dumps({name: raw.hex() for name, raw in frames.items()}), "utf-8"
    )
    shutil.copyfile(module, tmp_path / module.name)
    _node(tmp_path, "--test", "--test-reporter=spec", module.name)


def test_the_console_knows_every_mode_and_every_kind_of_reception(tmp_path):
    script = (
        'import { MODES, RECEPTION } from "./catalogue.js";'
        "console.log(JSON.stringify([Object.keys(MODES), Object.keys(RECEPTION)]));"
    )
    (tmp_path / "ask.js").write_text(script, "utf-8")
    modes, reception = json.loads(_node(tmp_path, "ask.js"))
    assert sorted(modes) == sorted(ReceiveMode)
    assert sorted(reception) == sorted(Reception)


def test_the_console_knows_every_kind_of_scan(tmp_path):
    states = json.dumps(sorted(ScanState))
    reasons = json.dumps(sorted(REASONS))
    script = (
        'import { SCAN_MODES, RESUMES, FRESH, scanState, scanReason } from "./scanning.js";'
        f"const words = {states}.map((state) => scanState({{ state }})[0]);"
        f'const reasons = {reasons}.map((reason) => scanReason({{ reason, state: "holding" }}));'
        "const keys = [SCAN_MODES, RESUMES].map(Object.keys);"
        "console.log(JSON.stringify([...keys, words, reasons, FRESH]));"
    )
    (tmp_path / "ask.js").write_text(script, "utf-8")
    modes, resumes, words, reasons, fresh = json.loads(_node(tmp_path, "ask.js"))
    assert sorted(modes) == sorted(ScanMode)
    assert sorted(resumes) == sorted(Resume)
    # Nothing happens at a profile's beginning and its end that is called scanning.
    said = dict(zip(sorted(ScanState), words, strict=True))
    assert [state for state, word in said.items() if word != "scans"] == [
        *("acquiring_receiver", "completed", "failed", "idle", "loading_profile")
    ]
    assert len(set(reasons)) == len(REASONS)
    assert not [text for text in reasons if "The platform refused this" in text]
    # A new profile begins with what the platform would take if nothing was said.
    assert fresh["detection"] == json.loads(msgspec.json.encode(Detection()))
    assert fresh["timing"] == json.loads(msgspec.json.encode(Timing()))


def test_what_is_ready_made_works_as_it_is(tmp_path):
    (tmp_path / "ask.js").write_text(
        'import { READY } from "./ready.js"; console.log(JSON.stringify(READY));', "utf-8"
    )
    ready = json.loads(_node(tmp_path, "ask.js"))
    radio = rtl2832u.r820t(DEVICE, START)
    rounds = {}
    for one in ready:
        assert ("kind" in one) != ("profile" in one)
        if "kind" in one:
            assert not KINDS[one["kind"]].published.locked
            continue
        assert one["profile"]["name"] == one["name"]
        # The platform takes it as the console sends it, and a radio with this tuner can go there.
        draft = msgspec.convert(one["profile"], ProfileDraft)
        kept = profile(**{name: getattr(draft, name) for name in draft.__struct_fields__})
        rounds[one["name"]] = len(make_plan(kept, [], configuration(), radio).looks)
    assert [one["kind"] for one in ready if "kind" in one] == ["rtl433", "adsb"]
    # A short signal is heard where the radio does not have to move, and only there.
    assert rounds == {
        "FM stations": 11,
        "Weather balloons and satellites": 4,
        "Remote controls and sensors, 433 MHz": 1,
        "Remote controls and sensors, 868 MHz": 1,
        "Everything from 25 to 1,700 MHz": 873,
    }


def test_the_console_knows_every_state_of_a_decoder_and_every_unit(tmp_path):
    states, reasons = json.dumps(sorted(DecoderState)), json.dumps(sorted(DECODER_REASONS))
    fields = sorted({f for k in KINDS.values() for s in k.published.subjects for f in s.fields})
    script = (
        'import { decoderReason, decoderState, fieldName } from "./decoding.js";'
        f"const words = {states}.map((state) => decoderState({{ state }})[0]);"
        f"const said = {reasons}.map((reason) => decoderReason({{ enabled: true, reason }}));"
        f"console.log(JSON.stringify([words, said, {json.dumps(fields)}.map(fieldName)]));"
    )
    (tmp_path / "ask.js").write_text(script, "utf-8")
    words, said, read = json.loads(_node(tmp_path, "ask.js"))
    assert len(set(words)) == len(DecoderState)
    assert not set(words) & {state.value for state in DecoderState}
    assert len(set(said)) == len(DECODER_REASONS)
    assert not [text for text in said if "The platform refused this" in text]
    # A field without a unit has none in the list here, and no two fields read the same.
    plain = {name for name, (_, unit) in zip(fields, read, strict=True) if not unit}
    assert plain == {
        *("battery_ok", "block", "call_sign", "category", "channel", "device_class", "label"),
        *("latitude", "modulation"),
        *("lightning_strikes", "longitude", "model", "name", "on_ground", "ship_type"),
        "spreading_factor",
        *("sort", "squawk", "status", "symbol", "uv_index"),
    }
    assert len({tuple(one) for one in read}) == len(fields)


def test_the_console_knows_every_state_of_a_recording(tmp_path):
    states = json.dumps(sorted(RecordingState))
    script = (
        'import { recordingReason, recordingState } from "./recording.js";'
        f"const words = {states}.map((state) => recordingState({{ state }})[0]);"
        f"const said = {json.dumps([*RECORDING_REASONS, 'made_up'])}"
        ".map((reason) => recordingReason({ reason }));"
        "console.log(JSON.stringify([words, said]));"
    )
    (tmp_path / "ask.js").write_text(script, "utf-8")
    words, said = json.loads(_node(tmp_path, "ask.js"))
    assert len(set(words)) == len(RecordingState)
    assert said == [*RECORDING_REASONS.values(), "The platform refused this."]


def test_every_code_of_the_platform_has_a_text(tmp_path):
    codes = json.dumps(sorted(ERROR_CODES))
    script = (
        'import { errorText } from "./errors.js";'
        f"console.log(JSON.stringify({codes}.map(errorText)));"
        'console.log(JSON.stringify(errorText("made_up")));'
    )
    (tmp_path / "ask.js").write_text(script, "utf-8")
    known, unknown = map(json.loads, _node(tmp_path, "ask.js").splitlines())
    assert unknown not in known
    assert len(set(known)) == len(ERROR_CODES)
    named = set(re.findall(r"^  ([a-z_]+): \"", (OURS / "errors.js").read_text("utf-8"), re.M))
    assert named == set(ERROR_CODES)
