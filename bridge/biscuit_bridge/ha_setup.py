"""What is left to do before Home Assistant can reach a Biscuit (ADR-0034).

The Cookie Jar has two halves: this app, and an integration inside Home
Assistant, which holds the Bluetooth link through Home Assistant's proxies. The
app installs the integration itself: a program that runs before the bridge
(``addon/install_integration.py``) puts it in place and writes down what came
of it. The bridge has no access to Home Assistant's files.

This module puts that together with what Home Assistant says, and names the one
step that comes next. The interface has the words for it, and offers the step:

``ready``      nothing to do
``restart``    the integration is in place, and Home Assistant has not loaded it
``unload``     it has been taken away, and Home Assistant still runs it
``add``        it is loaded, and no Biscuit has been added
``idle``       a Biscuit has been added, and Home Assistant does not run it: it is
               still starting, was disabled or could not be set up
``renew``      a Biscuit is still set up in the integration's earlier form,
               Biscuit Recon, and can be taken over
``differs``    Home Assistant runs another version than this app's, and the
               operator looks after it; ``fits`` says whether the two can work
               together all the same (``handshake.py``)
``absent``     it is not there, and the app was told not to install it
``failed``     the app could not install it; ``reason`` says why

When a restart is due, the app also says so once in Home Assistant's own
notifications: an update of the app is often installed without opening it. So it
does with two other things the installer finds out: that somebody had changed the
copy it replaced, and where that one is kept; and that the system does not hold
the app to its AppArmor profile. The installer names the changed copies at every
start. This module remembers the ones that Home Assistant has taken the
notification for, and says no more about those from the next start on.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__, handshake
from .ha_devices import HaDevicesError
from .preflight import Finding

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable

    from .ha_devices import HaDevices

log = logging.getLogger("biscuit_bridge.ha_setup")

NOTIFICATION_ID = "the_cookie_jar_restart"
UNCONFINED_ID = "the_cookie_jar_unconfined"
CHANGED_ID = "the_cookie_jar_changed"

# Set-up finding: nothing but the app's own code keeps it where it belongs.
UNCONFINED = "HOST-01"

# The installer's outcomes (install_integration.py) and its reasons for `failed`.
_IN_PLACE = frozenset({"installed", "updated", "current"})
_OUTCOMES = _IN_PLACE | {"elsewhere", "left", "removed", "failed"}
_REASONS = frozenset(
    {
        "no_access",
        "no_space",
        "unusual_folder",
        "not_an_integration",
        "incomplete",
        "write_failed",
    }
)
# Where the installer keeps a copy that had been changed.
_KEPT = re.compile(r"\.the_cookie_jar/changed-[1-9][0-9]{0,5}-[0-9a-f]{6}")
_MAX_STATUS = 4096
# How long to wait before asking Home Assistant again whether it has loaded the
# integration, when it does not answer. After a reboot it takes its time.
_PATIENCE = (0, 10, 30, 60, 120, 300, 600, 1200)
# How often to tell the integration the app's version once it is there.
_NOW_AND_THEN = 600


def _said(path: Path | None) -> dict[str, Any]:
    """What was written down there; nothing if there is none or it is not readable."""
    if path is None:
        return {}
    try:
        with path.open("rb") as file:
            said = json.loads(file.read(_MAX_STATUS))
    except (OSError, ValueError):
        return {}
    return said if isinstance(said, dict) else {}


def _copies(said: dict[str, Any]) -> list[str]:
    """The changed copies named there, and nothing that is not the name of one."""
    places = said.get("changed")
    return [
        place
        for place in (places if isinstance(places, list) else [])
        if isinstance(place, str) and _KEPT.fullmatch(place)
    ]


def host_findings(status: str) -> tuple[Finding, ...]:
    """What is wrong with the system the app runs on, as the installer found it.

    Nothing is said of a system nothing is known about: the bridge also runs
    where no installer does.
    """
    if not status or _said(Path(status)).get("confined") is not False:
        return ()
    return (
        Finding(
            UNCONFINED,
            "this system does not hold the app to its AppArmor profile, so nothing but the app's "
            "own code keeps it away from Home Assistant's passwords and sign-in tokens",
            "Run The Cookie Jar on Home Assistant OS, or on a system that has AppArmor switched on",
        ),
    )


class HaSetup:
    """The way from an installed app to a Biscuit in Home Assistant."""

    def __init__(
        self,
        ha: HaDevices,
        status: str = "",
        version: str = __version__,
        *,
        changed_marker: str = "",
    ):
        self._ha = ha
        self._status = Path(status) if status else None
        self._version = version
        self._marker = Path(changed_marker) if changed_marker else None
        # As it was when the app started: what is reported in this run stays on
        # the page for as long as the app runs.
        self._reported = frozenset(_copies(_said(self._marker)))

    def installed(self) -> tuple[str, str]:
        """The installer's outcome and, when it failed, the reason; "" if none is known."""
        said = _said(self._status)
        # Words this module knows, or none: compared as text, whatever they are.
        outcome, reason = str(said.get("outcome")), str(said.get("reason"))
        if outcome not in _OUTCOMES:
            return "", ""
        return outcome, reason if outcome == "failed" and reason in _REASONS else ""

    def changed(self) -> str:
        """Where the installer put what somebody had changed; "" if there is nothing new.

        One place, or more where Home Assistant was not there to be told of the first.
        """
        kept = _copies(_said(self._status))
        return " and ".join(place for place in kept if place not in self._reported)

    async def next_step(self, *, found: bool, biscuits: int) -> dict[str, Any]:
        """The step that comes next, given what asking for the Biscuits brought.

        ``found``: the integration answered. ``biscuits``: how many it has.
        """
        outcome, reason = self.installed()
        fits = self._ha.fit or ""
        loaded = await self._ha.loaded_version()
        step = self._to_load(outcome, loaded, fits)
        if not step:
            if fits in handshake.APART:
                step = "differs"
            elif await self._ha.left_behind():
                step = "renew"
            elif not found or not biscuits:
                step = "idle" if await self._ha.added() else "add"
            else:
                step = "ready" if loaded == self._version else "differs"
        return {
            "step": step,
            "loaded": loaded or "",
            "installer": outcome,
            "reason": reason,
            "fits": fits,
            "changed": self.changed(),
        }

    def _to_load(self, outcome: str, loaded: str | None, fits: str) -> str:
        """The step left before Home Assistant has the integration, or is rid of it; "" for none."""
        if outcome == "removed" and loaded is not None:
            return "unload"
        # One of the app's own version that does not go together with the app is a
        # changed copy, which Home Assistant runs until it is restarted.
        if loaded != self._version or fits in handshake.APART:
            if outcome in _IN_PLACE:
                return "restart"
            if outcome == "failed":
                return "failed"
        if loaded is None:
            # A copy that somebody else put there has not been loaded either.
            return "restart" if outcome == "elsewhere" else "absent"
        return ""

    async def remind(self) -> None:
        """Say in Home Assistant's notifications what its administrator has to know, once."""
        await asyncio.gather(
            self._tell(self._warn, "that this system does not enforce the app's AppArmor profile"),
            self._tell(self._say_what_was_kept, "where a changed copy of the integration is"),
            self._tell(self._ask_for_restart, "that it needs a restart"),
        )

    async def introduce(self) -> None:
        """Ask for the list now and then, which tells the integration the app's version.

        It says in Home Assistant's Repairs when the two do not go together, and
        takes that back when they do: without this only once somebody opens the app.
        What it said is gone when Home Assistant restarts, and another integration
        may be there from then on. So this does not end.
        """
        waits, knew = iter(_PATIENCE), False
        while True:
            await asyncio.sleep(next(waits, _NOW_AND_THEN))
            try:
                await self._ha.devices()
            except HaDevicesError as err:
                log.debug("asked the integration for its version: %s", err.code)
            # An answer from Biscuit Recon alone is none from the integration.
            knows = bool(self._ha.fit)
            if knows != knew:
                waits, knew = iter(() if knows else _PATIENCE), knows

    async def _tell(self, tell: Callable[[], Awaitable[None]], what: str) -> None:
        for seconds in _PATIENCE:
            await asyncio.sleep(seconds)
            try:
                return await tell()
            except HaDevicesError as err:
                log.debug("Home Assistant was not told %s yet: %s", what, err.code)
            except Exception:
                # Nobody waits for this to end, and the interface says it as well.
                log.exception("a fault in the app: Home Assistant was not told %s", what)
                return
        log.warning("Home Assistant could not be told %s", what)

    async def _warn(self) -> None:
        for finding in host_findings(str(self._status or "")):
            text = f"{finding.problem}. The app works all the same. {finding.fix}."
            await self._ha.notify(UNCONFINED_ID, "The Cookie Jar", text[0].upper() + text[1:])

    async def _say_what_was_kept(self) -> None:
        if not (where := self.changed()):
            return
        text = (
            "The integration in Home Assistant had been changed since the app put it there. "
            f"The changed copy is kept in Home Assistant's configuration folder, under {where}."
        )
        if self.installed()[0] in _IN_PLACE:
            text += (
                " The app's own is back in its place. If Home Assistant has not been restarted "
                "since then, it may still run the changed copy: restart it once. To look after "
                "the integration yourself, set the app's option Home Assistant integration to "
                "leave."
            )
        await self._ha.notify(CHANGED_ID, "The Cookie Jar", text)
        self._remember()

    def _remember(self) -> None:
        """Home Assistant has it: the next start need not say it again."""
        if self._marker is None:
            return
        new = self._marker.with_name(f"{self._marker.name}.new")
        try:
            new.write_text(json.dumps({"changed": _copies(_said(self._status))}), encoding="utf-8")
            new.replace(self._marker)
        except OSError as err:
            log.warning("cannot write %s, so it is said again: %s", self._marker, err.strerror)

    async def _ask_for_restart(self) -> None:
        outcome = self.installed()[0]
        if outcome not in _IN_PLACE and outcome != "removed":
            return
        wanted = self._version if outcome in _IN_PLACE else None
        loaded = await self._ha.loaded_version()
        if loaded == wanted:
            return
        await self._ha.notify(NOTIFICATION_ID, "The Cookie Jar", self._reminder(loaded, wanted))
        log.info("Home Assistant needs a restart for its integration %s", wanted or "to go")

    def _reminder(self, loaded: str | None, wanted: str | None) -> str:
        if wanted is None:
            done, to = "The app has taken its integration out of Home Assistant.", "stop using it"
        elif loaded:
            done, to = f"The app has updated its integration to version {wanted}.", "load it"
        else:
            done, to = "The app has put its integration into Home Assistant.", "load it"
        return (
            f"{done} Restart Home Assistant to {to}: open The Cookie Jar, which has a "
            "button for it, or use Settings > System."
        )
