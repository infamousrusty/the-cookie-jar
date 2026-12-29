"""What other programs conclude: a Biscuit's firmware, a board's, or a detector on a phone.

They say what they take something for, and not why. So this is the weakest evidence there is,
and the finding says whose word it is. The modules for cellular networks, for satellites and
for ultrasound have nothing else to go by until a sensor sends its readings.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from ..categories import CAMERAS, GROUP_OF, TOOLS, TROUBLE
from .model import MAX_OBSERVATIONS, Found, Grade, Quality, Rule, Verdict, View, shown

#: Another module looks at these for itself.
_NOT_THESE = frozenset({"DISCONNECT_FRAMES"})
MOST = 0.5
MAX_THINGS = 2000


def _rule(name: str, title: str, verdict: Verdict, grades: str, *said: tuple[str, ...]) -> Rule:
    severity, impact = (Grade(grade) for grade in grades.split())
    return Rule(name, title, verdict, severity, impact, 0.3, Quality.REPORT, said[0], said[1])


_WHY = "From what the program concluded it"
CAMERA = _rule(
    "report.camera",
    "Another program names a camera or other surveillance",
    Verdict.INFORMATIONAL,
    "low medium",
    ("Something else with a similar name or address",),
    (_WHY,),
)
TOOL = _rule(
    "report.tool",
    "Another program names a security tool",
    Verdict.SUSPICIOUS,
    "medium medium",
    ("Something else with a similar name", "Your own tool", "Somebody's hobby"),
    (_WHY, "Whether it does anything"),
)
RADIO = _rule(
    "report.radio",
    "Another program reports trouble on a radio",
    Verdict.SUSPICIOUS,
    "medium medium",
    ("Interference by ordinary devices",),
    (_WHY,),
)
CELL = _rule(
    "report.cellular",
    "Another program reports something odd in the mobile network",
    Verdict.SUSPICIOUS,
    "medium high",
    (
        "Ordinary change of cell, or poor reception",
        "Works by the network's operator",
    ),
    (
        _WHY,
        "The phone's own readings of the cell, its neighbours and its signal",
        "What the network and the modem said to each other: no app is told that",
    ),
)
SATELLITES = _rule(
    "report.gnss",
    "Another program reports trouble with satellite positions",
    Verdict.SUSPICIOUS,
    "medium medium",
    ("Buildings, a tunnel or a car park", "A phone in a pocket or a car"),
    (_WHY, "Signal and number of the satellites"),
)
SOUND = _rule(
    "report.ultrasound",
    "Another program reports ultrasound",
    Verdict.INFORMATIONAL,
    "low medium",
    ("Lamps, chargers, screens and motion sensors sound above hearing too",),
    (_WHY, "The sound itself, which is not kept on purpose"),
)

_BY_RADIO = {
    "CELLULAR": CELL,
    "SATELLITE": CELL,
    "GNSS": SATELLITES,
    "AUDIO": SOUND,
}
_BY_GROUP = {CAMERAS: CAMERA, TOOLS: TOOL, TROUBLE: RADIO}
_KINDS = sorted(
    name for name, group in GROUP_OF.items() if group in _BY_GROUP and name not in _NOT_THESE
)
_SAID = f"""SELECT detection_category,technology,mac,max(ssid) AS name,
        min(coalesce(timestamp,?1)) AS first,max(coalesce(timestamp,?1)) AS last,
        count(*) AS times,max(classification_confidence) AS sure,max(method) AS method,
        group_concat(id) AS ids,
        max(classification_rule_id='builtin.another-detector') AS is_of_a_phone
    FROM observations WHERE upload_id=?2 AND detection_category IN
        ({",".join(f"?{at + 4}" for at in range(len(_KINDS)))})
    GROUP BY detection_category,technology,mac ORDER BY first LIMIT ?3"""  # nosec B608


class Reports:
    name = "reports"
    title = "What other programs say"
    radios: tuple[str, ...] = (
        "WIFI",
        "BLE",
        "BLUETOOTH",
        "CELLULAR",
        "SATELLITE",
        "GNSS",
        "AUDIO",
        "RF",
    )
    needs = "A sensor whose own program recognises things, such as a phone with Flock You"
    rules: tuple[Rule, ...] = (CAMERA, TOOL, RADIO, CELL, SATELLITES, SOUND)

    def look(self, view: View) -> Iterator[Found]:
        upload = view.upload
        for row in view.rows(_SAID, upload.received_at, upload.id, MAX_THINGS, *_KINDS):
            category, radio = row["detection_category"], row["technology"]
            rule = _BY_RADIO.get(radio) or _BY_GROUP[GROUP_OF[category]]
            kind = category.replace("_", " ").lower()
            who = "A detector on the phone" if row["is_of_a_phone"] else "The sensor"
            what = row["mac"] or shown(row["name"]) or "something without an address"
            ids = [int(number) for number in str(row["ids"]).split(",")[:MAX_OBSERVATIONS]]
            yield Found(
                rule=_at_most(rule, row["sure"]),
                technology=radio,
                # Without an address it is one finding for each sender: nothing tells two apart.
                subject=f"{category}/{(row['mac'] or upload.source_id).lower()}",
                said=f"{who} “{shown(upload.source_name)}” says that {what} is: {kind}.",
                first=row["first"],
                last=row["last"],
                times=row["times"],
                facts={"kind": category, "name": shown(row["name"]), "how": row["method"]},
                observations=tuple(ids),
            )


def _at_most(rule: Rule, sure: float | None) -> Rule:
    """The rule, with how sure the index is of the category, as far as another's word goes."""
    return replace(rule, sure=round(min(MOST, max(rule.sure, sure or 0.0)), 2))
