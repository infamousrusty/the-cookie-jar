"""What the interface says of an entry in the live list, and of the scans that run.

The words are in ``heard.js`` and ``listen.js`` and are run here as shipped. The
codes come from the shared core, so each one it can produce must have a word.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app
from biscuit_bridge.heard import FINDS, KINDS, HeardTable
from biscuit_bridge.parser import parse_line
from biscuit_bridge.scan_rota import INTERNAL, NOT_TAKEN, RESTARTED, TAKEN_OVER
from biscuit_bridge.scans import TOPICS, looked_for, turns

_STATIC = Path(webui_app.__file__).parent / "static"
_NODE = shutil.which("node")

NETWORK = "02:00:00:00:01:01"
DEVICE = "02:00:00:00:02:01"


def _found_as_any_device(topic: str) -> bool:
    """Whether a scan for ``topic`` reports its finds as any Bluetooth device."""
    [scan] = turns([topic])
    return looked_for(scan.key, scan.args.partition("=")[2], scan.device_type) == topic


def _run(tmp_path: Path, script: str) -> str:
    if _NODE is None:
        # As in test_webui_confirm_button.py: GitHub's runners have Node, and
        # there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for name in ("ui.js", "biscuits.js", "heard.js", "listen.js"):
        shutil.copyfile(_STATIC / name, tmp_path / name)
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    test = tmp_path / "test.js"
    test.write_text(
        'import { aboutText, KINDS, kindText, unnamedText } from "./heard.js";\n'
        'import { isOf } from "./heard.js";\n'
        "import { endedText, nothingYetText, refusedText, rotaText, roundSeconds, roundTexts } "
        'from "./listen.js";\n' + script,
        encoding="utf-8",
    )
    done = subprocess.run(
        [_NODE, str(test)], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _entry(line: str, times: int = 1, looked_for: str = "") -> dict:
    """The entry in the live list that a line from a Biscuit makes."""
    table = HeardTable()
    record = parse_line(line)
    for _ in range(times):
        if line.startswith("DATA:DEAUTH:"):
            table.disconnect(record, record.shown_id(str))
        elif line.startswith("DATA:PROBE:"):
            table.probe(record, record.mac)
        elif line.startswith(("DATA:FINDMY:", "DATA:IBEACON:", "DATA:BT:")):
            table.bluetooth(record, record.mac, looked_for=looked_for)
        else:
            table.detection(record, record.mac)
    [item] = table.snapshot(1)["items"]
    return item


def _words(tmp_path: Path, entries: list[dict]) -> list[list[str]]:
    script = f"""
    const names = new Map([[{json.dumps(NETWORK)}, "Depot"]]);
    const titles = new Map({json.dumps([(t.id, t.title) for t in TOPICS])});
    const say = (item) => [kindText(item), aboutText(item, names, titles), unnamedText(item)];
    console.log(JSON.stringify({json.dumps(entries)}.map(say)));
    """
    return json.loads(_run(tmp_path, script))


def test_every_kind_and_finding_has_a_word(tmp_path):
    script = f"""
    const say = (what) => kindText({{ kind: "find", what, detail: "" }});
    const finds = {json.dumps(list(FINDS))}.map(say);
    console.log(JSON.stringify([KINDS.map(([kind]) => kind), finds]));
    """
    kinds, finds = json.loads(_run(tmp_path, script))
    assert sorted(kinds) == sorted(KINDS)
    assert not set(finds) & set(FINDS), "a finding is shown by its code"


@pytest.mark.parametrize(
    ("record", "kind", "about"),
    [
        # An address says who made the radio, so it is a lead and not a camera.
        ("FLOCK:{m},,-70,,MFR,BLE", "Flock camera", "by what it announces"),
        ("FLOCK:{m},,-70,,NAME,BLE", "Flock camera", "by its name"),
        (
            "FLOCK:{m},,-70,,WPROBE,WIFI",
            "Flock camera",
            "by its address and how it looks for a network",
        ),
        ("FLOCK:{m},,-70,,OUI,WIFI", "Possible Flock camera", "by its address alone"),
        ("FLOCK:{m},,-70,,WADDR2,WIFI", "Possible Flock camera", "by its address alone"),
        ("FLOCK:{m},0000000001,-70,,SNAME", "Possible Flock camera", "by a name of ten digits"),
        ("FLOCK:{m},,-70,,NEWWAY,WIFI", "Possible Flock camera", "NEWWAY"),
        ("FLOCKSIG:{m},-88,6,WIE4,FY1", "Flock camera", "by its address and its fingerprint"),
        ("FLOCKSIG:{m},-88,6,WIEC,FY1", "Possible Flock camera", "by its fingerprint alone"),
        ("PINE:Free,{m},6,-60,SUSP_OUI", "Possible Wi-Fi Pineapple", "by its address alone"),
        ("PINE:Free,{m},6,-60,TAG+SUSP_CAP", "Possible Wi-Fi Pineapple", "by its unusual settings"),
        ("PINE:Free,{m},6,-60,OTHER", "Possible Wi-Fi Pineapple", ""),
        ("PWN:alpha,{m},6,-60,pwnagotchi,1", "Pwnagotchi", "says it holds 1 handshake"),
        ("PWN:alpha,{m},6,-60,pwnagotchi,42", "Pwnagotchi", "says it holds 42 handshakes"),
        ("META:{m},Glasses,-60,01AB,MFR", "Meta or Ray-Ban glasses", "by what it announces"),
        ("BISCUIT:{m},Biscuit,-60,MODEL,Pro", "Biscuit", "Pro"),
        ("BISCUIT:{m},Biscuit,-60,MODEL,", "Biscuit", "by the model it announces"),
        # Only one that announces its model is certain to be one.
        ("BISCUIT:{m},Kitchen,-60,NAME,", "Possible Biscuit", "by its name"),
        ("BISCUIT:{m},Kitchen,-60,SNAME,Pro", "Possible Biscuit", "by its name"),
        (
            "BISCUIT:{m},,-60,UUID,",
            "Possible Biscuit",
            "by a service identifier that other devices use too",
        ),
        ("FINDMY:{m},-60,AIRTAG,1", "Bluetooth", "AirTag"),
        ("FINDMY:{m},-60,DULT,1", "Bluetooth", "Tracker (DULT standard)"),
        ("BT:Speaker,{m},-60,CLASSIC", "Bluetooth", "CLASSIC"),
        ("PROBE:{m},,6,-60", "Wi-Fi client", "Looking for a network"),
        ("PROBE:{m},Old, home,6,-60", "Wi-Fi client", "Looking for “Old, home”"),
        (
            f"DEAUTH:{NETWORK},FF:FF:FF:FF:FF:FF,{NETWORK},6,-60,deauth",
            "Disconnect frames",
            "Deauthentication of everyone. On Depot",
        ),
        (
            f"DEAUTH:{DEVICE},{NETWORK},{NETWORK},6,-60,disassoc",
            "Disconnect frames",
            "Disassociation of one device. On Depot",
        ),
    ],
)
def test_the_words_for_a_record(tmp_path, record, kind, about):
    [[said_kind, said_about, _unnamed]] = _words(
        tmp_path, [_entry("DATA:" + record.replace("{m}", DEVICE))]
    )
    assert (said_kind, said_about) == (kind, about)


def test_many_disconnect_frames_at_once_are_pointed_out(tmp_path):
    line = f"DATA:DEAUTH:{NETWORK},FF:FF:FF:FF:FF:FF,{NETWORK},6,-60,deauth"
    now_and_then = {**_entry(line, 10), "seen": 4000}  # what a network does in a day
    then = {**_entry(line, 11), "burst_age": 1201.0}
    few, many, earlier, before = _words(
        tmp_path, [now_and_then, _entry(line, 11), then, {**_entry(line, 11), "burst": 0}]
    )
    assert "attack" not in few[1]
    assert many[1].endswith(". 11 within a minute, which can be an attack")
    assert earlier[1].endswith(". 11 within a minute, 20 min ago, which can be an attack")
    assert "attack" not in before[1]  # an older integration does not count them


@pytest.mark.parametrize("topic", [topic.id for topic in TOPICS if _found_as_any_device(topic.id)])
def test_a_device_that_a_scan_looked_for_says_so_and_counts_as_a_detection(tmp_path, topic):
    entry = _entry(f"DATA:BT:,{DEVICE},-60,BLE", looked_for=topic)
    title = next(each.title for each in TOPICS if each.id == topic)
    [[kind, about, unnamed]] = _words(tmp_path, [entry])
    assert (kind, unnamed) == ("Bluetooth", "No name given")
    assert about == f"BLE. Found by the scan “{title}”"
    script = f"""
    const item = {json.dumps(entry)};
    const kinds = KINDS.map(([kind]) => kind);
    const listed = (item) => kinds.filter((kind) => isOf(kind, item));
    console.log(JSON.stringify([listed(item), listed({{ ...item, found_by: "" }})]));
    """
    assert json.loads(_run(tmp_path, script)) == [["bt", "find"], ["bt"]]


def test_an_entry_from_an_older_integration_can_be_shown(tmp_path):
    client = {"kind": "sta", "name": "", "detail": "", "id": DEVICE}
    device = {"kind": "bt", "name": "", "detail": "BLE", "id": DEVICE}
    assert _words(tmp_path, [client, device]) == [
        ["Wi-Fi client", "", ""],
        ["Bluetooth", "BLE", "No name given"],
    ]


def _rota(**fields) -> dict:
    return {
        "chosen": ["probes", "airtag"],
        "turns": [["probes"], ["airtag"]],
        "now": 1,
        "next": 0,
        "seconds": 60,
        "left": 24,
        "waiting": "",
        "refused": [],
        "ended": "",
        "ended_age": None,
        **fields,
    }


def _say(tmp_path: Path, expression: str) -> list:
    """What the page makes of ``rota``, with short names for the topics."""
    script = f"""
    const titles = new Map([["probes", "Looking"], ["airtag", "AirTags"]]);
    titles.set("networks", "Networks");
    const rota = {json.dumps(_rota())};
    const said = (change, connected = true) =>
      rotaText({{ rota: {{ ...rota, ...change }}, connected, scan_known: connected }}, titles);
    console.log(JSON.stringify({expression}));
    """
    return json.loads(_run(tmp_path, script))


def test_the_line_about_the_running_scans(tmp_path):
    lines = _say(
        tmp_path,
        """[
        rotaText({ rota: null, connected: true }, titles), said({}), said({ ended: "x" }),
        said({ turns: [["networks", "airtag"]], now: 0, left: null }), said({}, false),
        said({ turns: [["networks"]] }, false), said({ now: null, next: 1 }),
        rotaText({ rota: { ...rota, turns: [["networks"]] }, connected: true, scan_known: false },
          titles),
        ]""",
    )
    assert lines == [
        "",
        "Taking turns. Now: AirTags (24 s left). Next: Looking.",
        "",  # said elsewhere, where it is announced
        "Listening for: Networks, AirTags.",
        "Taking turns. The Biscuit is not connected; the app tries the next scan in 24 s."
        " Next: Looking.",
        "",
        "Taking turns. Next: AirTags.",  # the one before was refused
        "",  # connected to again since, and it may have been switched off meanwhile
    ]


@pytest.mark.parametrize(
    ("why", "words"),
    [
        ("biscuit_unreachable", "Home Assistant could not reach that Biscuit."),
        ("ha_unavailable", "Home Assistant is not answering."),
        ("integration_missing", "has not loaded The Cookie Jar's integration"),
        (NOT_TAKEN, "The Biscuit answered that it does not run it."),
        ("unknown_param", "does not take one of those arguments"),
        ("something_new", ""),
    ],
)
def test_why_a_scan_is_waited_for_is_said(tmp_path, why, words):
    line = _say(tmp_path, f"said({{ waiting: {json.dumps(why)} }})")
    assert line.startswith("Taking turns. This scan could not be started: Looking. ")
    assert words in line and line.endswith(" The app keeps trying.")
    assert why not in line and "undefined" not in line


def test_what_the_biscuit_refuses_is_named_with_the_reason(tmp_path):
    none, one, two, more, over = _say(
        tmp_path,
        """[
          [], [[1, "NOT_TAKEN"]], [[0, "NOT_TAKEN"], [1, "NOT_TAKEN"]],
          [[0, "unknown_param"], [1, "something_new"]],
        ].map((refused) => refusedText(
          { ...rota, refused: refused.map(([turn, why]) => ({ turn, why })) }, titles,
        )).concat(refusedText({ ...rota, ended: "x", refused: [{ turn: 0, why: "x" }] }, titles))
        """.replace("NOT_TAKEN", NOT_TAKEN),
    )
    answered = "The Biscuit answered that it does not run it."
    assert (none, over) == ("", "")
    assert one == f"Not listened for: AirTags. {answered}"
    assert two == f"Not listened for: Looking, AirTags. {answered}"
    assert more.startswith("Not listened for: Looking. ")
    assert more.endswith(" Not listened for: AirTags.")


def test_what_another_scan_hears_as_well_is_not_called_missing(tmp_path):
    one, both = _say(
        tmp_path,
        """[[1], [1, 2]].map((turns) => refusedText({
          ...rota,
          turns: [["probes"], ["networks", "airtag"], ["networks", "flock"]],
          refused: turns.map((turn) => ({ turn, why: "NOT_TAKEN" })),
        }, titles))""".replace("NOT_TAKEN", NOT_TAKEN),
    )
    assert one.startswith("Not listened for: AirTags. ")
    assert both.startswith("Not listened for: Networks, AirTags, flock. ")


@pytest.mark.parametrize(
    ("why", "words"),
    [
        (RESTARTED, "Home Assistant cannot say whether somebody stopped the Biscuit"),
        (TAKEN_OVER, "The Biscuit was stopped, or given another command, from somewhere else."),
        (INTERNAL, "The app hit an error."),
        ("ha_unavailable", "Home Assistant is not answering."),
        ("link_lost", "The connection to the Biscuit was lost."),
        (NOT_TAKEN, "The Biscuit answered that it does not run it."),
        ("something_new", "The Biscuit did not take the next one."),
    ],
)
def test_why_the_turns_ended_is_said(tmp_path, why, words):
    ended = json.dumps({**_rota(), "ended": why, "ended_age": 7})
    going_on, none, text, there = _say(
        tmp_path,
        "[{ rota }, { rota: null }, { rota: ENDED, connected: false },"
        " { rota: ENDED, connected: true }].map(endedText)".replace("ENDED", ended),
    )
    assert (going_on, none) == ("", "")
    assert text.startswith("The scans no longer take turns. " + words)
    # Nobody is sent to connect to a Biscuit that is connected, or told that
    # Home Assistant does not answer when it does again.
    if why == "ha_unavailable":
        words = "The app could not use the Biscuit through Home Assistant for a while."
    assert there.startswith("The scans no longer take turns. " + words)
    assert ("Connect to it again" in text, "Connect" in there) == (why == "link_lost", False)


def test_a_round_is_as_long_as_its_turns_and_has_a_text_for_each(tmp_path):
    rounds, texts, none = _say(
        tmp_path,
        """[
        [null, rota, { ...rota, ended: "x" }, { ...rota, turns: [["probes"]] }].map(roundSeconds),
        roundTexts({ rota: { ...rota, waiting: "x" }, connected: false }, titles),
        [null, { ...rota, ended: "x" }].map((rota) => roundTexts({ rota }, titles)),
        ]""",
    )
    assert rounds == [0, 120, 0, 0]
    # At their longest, whatever the present one says: the page keeps that much room.
    assert texts == [
        "Taking turns. Now: Looking (60 s left). Next: AirTags.",
        "Taking turns. Now: AirTags (60 s left). Next: Looking.",
    ]
    assert none == [[], []]


@pytest.mark.parametrize(
    ("chosen", "words"),
    [
        (["networks"], "within seconds"),
        (["pwnagotchi", "bluetooth"], "within seconds"),
        (["pwnagotchi", "frames"], "Nothing found so far."),
        (["frames"], "lists no devices"),
        (None, "Listening. What the Biscuit hears appears here."),  # started somewhere else
    ],
)
def test_an_empty_list_promises_no_more_than_the_scan_can_hold(tmp_path, chosen, words):
    rota = None if chosen is None else _rota(chosen=chosen)
    heard = {"rota": rota, "connected": True}
    assert words in _say(tmp_path, f"nothingYetText({json.dumps(heard)})")


@pytest.mark.parametrize(
    ("connected", "waiting"),
    [(False, ""), (True, "biscuit_unreachable"), (False, "ha_unavailable")],
)
def test_an_empty_list_promises_nothing_while_the_biscuit_is_out_of_reach(
    tmp_path, connected, waiting
):
    heard = {"rota": _rota(chosen=["networks"], waiting=waiting), "connected": connected}
    said = _say(tmp_path, f"nothingYetText({json.dumps(heard)})")
    assert "when it can reach the Biscuit again" in said
    assert "Listening" not in said


def test_what_is_found_everywhere_is_a_topic(tmp_path):
    """The page names a few topics itself."""
    source = (_STATIC / "listen.js").read_text(encoding="utf-8")
    [named] = re.findall(r"const EVERYWHERE = (\[.*?\]);", source)
    assert set(json.loads(named)) < {topic.id for topic in TOPICS}
