#!/usr/local/bin/python3 -I
"""Put The Cookie Jar's integration into Home Assistant, and keep it current.

The app carries the integration of its own release. ``run.sh`` runs this program
at every start, before the bridge, with one of three words (the ``integration``
option):

``install``  copy the integration to Home Assistant's ``custom_components``
             folder, unless the copy there is already this one;
``leave``    touch nothing;
``remove``   take away the copy that this program made.

It is the only part of the app that reaches Home Assistant's configuration
folder. The app's AppArmor profile (``apparmor.txt``) gives this program, and
nothing else in the container, three paths there: the integration's own folder,
a folder of the app's (``.the_cookie_jar``) to work in, and
``custom_components`` itself to put the integration in (ADR-0034). It takes no
path, no file name and no content from an option, the network or the other
processes.

What it will not do:

* overwrite a copy it did not make (from the Marketplace, HACS or by hand). It
  knows its own by the note it leaves in the folder, and says which version the
  other one is. A folder that Home Assistant could not load either is left alone
  as well, and reported;
* throw away what somebody has changed in its own copy. The app's files are put
  back in place, and the changed copy is kept in ``.the_cookie_jar``, the last
  few of them, and reported. Until it has been, it has another name there, so
  that the next start reports it when this one is cut short;
* leave half a copy: the new folder is written and checked elsewhere, the old one
  is moved out and the new one in. If the power goes between the two, the next
  start puts the old one back first.

The outcome goes to ``STATUS``, where the bridge reads what to tell the
operator. The exit status is 0 whatever happened, except for a wrong call: the
app is worth starting without it.

Standard library only, and no import from the bridge: this file is all there is
to review.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import TypedDict

DOMAIN = "the_cookie_jar"
SOURCE = Path("/usr/share/the-cookie-jar/integration") / DOMAIN
COMPONENTS = Path("/homeassistant/custom_components")
STATUS = Path("/run/the-cookie-jar/integration.json")
# What says that a copy is this program's: which release, and what each file was.
NOTE = ".installed-by-the-app.json"
# Read at most this much of a file that somebody else may have written.
MAX_JSON = 256 * 1024
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}")
# The copies that somebody had changed: numbered, and the last few of them. One
# that has not been reported yet has a name that ends in UNREPORTED.
_CHANGED = re.compile(r"changed-([0-9]{1,6})(?:\.new)?")
UNREPORTED = ".new"
MAX_CHANGED = 3

ACTIONS = ("install", "leave", "remove")

# Outcomes. The interface has words for each (webui_app/static/setup.js).
INSTALLED = "installed"  # copied just now, for the first time
UPDATED = "updated"  # copied just now, over an earlier copy
CURRENT = "current"  # already there
ELSEWHERE = "elsewhere"  # a copy this program did not make; left alone
LEFT = "left"  # the operator looks after it
REMOVED = "removed"  # taken away, or never there
FAILED = "failed"  # see `reason`


class Outcome(TypedDict):
    """What came of a start, as the bridge reads it."""

    outcome: str
    version: str
    reason: str
    changed: list[str]  # where the copies are that somebody had changed and nobody was told of


class Refused(Exception):
    """The integration cannot be put there. The text is a code for `reason`."""


def _say(text: str) -> None:
    print(f"integration: {text}", file=sys.stderr, flush=True)


def _digests(folder: Path) -> dict[str, str]:
    """Every file below ``folder`` with its SHA-256; not this program's own note.

    Python's caches are left out: Home Assistant writes them beside the code.
    Anything that is not a plain file or folder makes the two sides differ.
    """
    found: dict[str, str] = {}
    for at, folders, files in os.walk(folder):
        folders[:] = [name for name in folders if name != "__pycache__"]
        for name in sorted((*folders, *files)):
            path = Path(at, name)
            relative = path.relative_to(folder).as_posix()
            if path.is_symlink():
                found[relative] = "link"
            elif path.is_file():
                if relative != NOTE:
                    with path.open("rb") as file:
                        found[relative] = hashlib.file_digest(file, "sha256").hexdigest()
            elif not path.is_dir():
                found[relative] = "special"
    return found


def _read_json(path: Path) -> dict:
    """A JSON object from ``path``; empty when there is none that can be read."""
    try:
        # Not blocking: opening a pipe would wait for whoever writes to it.
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return {}
            document = json.loads(file.read(MAX_JSON))
    except (OSError, ValueError, RecursionError):
        return {}
    return document if isinstance(document, dict) else {}


def _version(folder: Path) -> str:
    version = _read_json(folder / "manifest.json").get("version")
    return version if isinstance(version, str) and _VERSION.fullmatch(version) else ""


def _sync(path: Path) -> None:
    """Have the kernel write out a file or folder; some file systems cannot."""
    handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    except OSError as err:
        if err.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    finally:
        os.close(handle)


def _is_folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _was_changed(copy: Path) -> bool:
    """Whether a copy is no longer what this program wrote, going by its note."""
    found = _digests(copy)
    return bool(found) and found != _read_json(copy / NOTE).get("files")


class Installer:
    """The three actions on one Home Assistant configuration folder."""

    def __init__(self, source: Path = SOURCE, components: Path = COMPONENTS):
        self.source = source
        self.components = components
        self.target = components / DOMAIN
        # Beside custom_components, not in it: Home Assistant takes every
        # folder in there with a manifest for an integration. On the same file
        # system, so that moving a folder between the two is one rename.
        self.own = components.parent / f".{DOMAIN}"
        self.work = self.own / "work"
        self.version = _version(source)

    def run(self, action: str) -> Outcome:
        if action == "leave":
            return self._outcome(LEFT)
        try:
            self._tidy()
            return self._remove() if action == "remove" else self._install()
        except Refused as err:
            return self._outcome(FAILED, reason=str(err))
        except OSError as err:
            _say(f"{type(err).__name__}: {err.strerror} ({err.filename})")
            reasons = {
                errno.ENOENT: "no_access",
                errno.EACCES: "no_access",
                errno.EPERM: "no_access",
                errno.EROFS: "no_access",
                errno.ENOSPC: "no_space",
                errno.EDQUOT: "no_space",
            }
            return self._outcome(FAILED, reason=reasons.get(err.errno or 0, "write_failed"))

    def _outcome(self, outcome: str, *, version: str = "", reason: str = "") -> Outcome:
        return {
            "outcome": outcome,
            "version": version,
            "reason": reason,
            "changed": [] if outcome == LEFT else self._to_report(),
        }

    def _to_report(self) -> list[str]:
        numbers = self._kept(UNREPORTED)[-MAX_CHANGED:]
        return [f"{self.own.name}/changed-{number}" for number in numbers]

    def _tidy(self) -> None:
        """Finish or undo what a start that was cut short left behind."""
        if self.own.is_symlink():
            raise Refused("unusual_folder")
        before = self.work / "before"
        if _is_folder(before) and not os.path.lexists(self.target):
            before.rename(self.target)
        self._clear()

    def _clear(self) -> None:
        """Delete the work folder, and keep a copy in it that somebody has changed."""
        for name in ("before", "removed"):
            old = self.work / name
            if _is_folder(old):
                if _was_changed(old):
                    self._keep(old)
                else:
                    # By another name first: half deleted, it would pass for changed.
                    old.rename(self.work / "done")
        if os.path.lexists(self.work):
            shutil.rmtree(self.work)
        with contextlib.suppress(OSError):  # not there, or there is something in it
            self.own.rmdir()

    def _keep(self, copy: Path) -> None:
        """Put a changed copy where it stays, under a number that nothing there has."""
        names = [_CHANGED.fullmatch(path.name) for path in self.own.iterdir()]
        number = max((int(name[1]) for name in names if name), default=0) + 1
        copy.rename(self.own / f"changed-{number}{UNREPORTED}")

    def _kept(self, ending: str = "") -> list[int]:
        """The numbers of the kept copies, those to report or those that have been."""
        if not _is_folder(self.own):
            return []
        with contextlib.suppress(OSError):
            names = {path.name for path in self.own.iterdir() if _is_folder(path)}
            numbers = {int(name[1]) for name in map(_CHANGED.fullmatch, names) if name}
            # Only what this program named: not changed-01, and nothing but a folder.
            return sorted(n for n in numbers if n and f"changed-{n}{ending}" in names)
        return []

    def reported(self) -> None:
        """The outcome has been written down: those copies are known, and the oldest go."""
        for number in self._kept(UNREPORTED):
            name = self.own / f"changed-{number}"
            name.with_name(name.name + UNREPORTED).rename(name)
        for number in self._kept()[:-MAX_CHANGED]:
            shutil.rmtree(self.own / f"changed-{number}")

    def _start_work(self) -> None:
        self.own.mkdir(mode=0o755, exist_ok=True)
        self.work.mkdir(mode=0o700)

    def _install(self) -> Outcome:
        if not self.version:
            raise Refused("incomplete")
        if self.components.is_symlink():
            # Writing would follow it to a place nobody named.
            raise Refused("unusual_folder")
        replaces = os.path.lexists(self.target)
        if replaces and not self._is_ours() and not self._is_empty():
            if self._is_no_integration():
                raise Refused("not_an_integration")
            return self._outcome(ELSEWHERE, version=_version(self.target))
        wanted = _digests(self.source)
        if replaces and _digests(self.target) == wanted:
            return self._outcome(CURRENT, version=self.version)
        self._copy(wanted)
        self._put_in_place(replaces)
        return self._outcome(UPDATED if replaces else INSTALLED, version=self.version)

    def _is_ours(self) -> bool:
        note = self.target / NOTE
        return _is_folder(self.target) and not note.is_symlink() and note.is_file()

    def _is_empty(self) -> bool:
        """Whether there is only a folder left, with Python's caches at most."""
        return _is_folder(self.target) and not _digests(self.target)

    def _is_no_integration(self) -> bool:
        """Whether Home Assistant would load nothing from there.

        It loads no integration without a version in its manifest. A link is not
        judged: where it leads may be closed to this program and not to Home
        Assistant.
        """
        return not self.target.is_symlink() and not _version(self.target)

    def _copy(self, wanted: dict[str, str]) -> None:
        """Write the new folder beside the old one, and check it."""
        new = self.work / "new"
        self._start_work()
        new.mkdir(mode=0o755)
        for relative in wanted:
            path = new / relative
            path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            shutil.copyfile(self.source / relative, path, follow_symlinks=False)
            path.chmod(0o644)
            _sync(path)
        if _digests(new) != wanted:
            raise Refused("write_failed")
        note = new / NOTE
        note.write_text(
            json.dumps(
                {
                    "by": "The Cookie Jar app. It replaces this folder when it is updated.",
                    "version": self.version,
                    "files": wanted,
                },
                indent=1,
            ),
            encoding="utf-8",
        )
        note.chmod(0o644)
        _sync(note)
        _sync(new)

    def _put_in_place(self, replaces: bool) -> None:
        new, before = self.work / "new", self.work / "before"
        self.components.mkdir(mode=0o755, exist_ok=True)
        if replaces:
            self.target.rename(before)
        try:
            new.rename(self.target)
        except OSError:
            if replaces:
                before.rename(self.target)
            raise
        _sync(self.components)
        self._clear_or_later()

    def _remove(self) -> Outcome:
        if not os.path.lexists(self.target):
            return self._outcome(REMOVED)
        if not self._is_ours():
            if self._is_no_integration():
                return self._outcome(REMOVED)
            return self._outcome(ELSEWHERE, version=_version(self.target))
        self._start_work()
        # Out of Home Assistant's sight in one step, then deleted.
        self.target.rename(self.work / "removed")
        self._clear_or_later()
        return self._outcome(REMOVED)

    def _clear_or_later(self) -> None:
        """What was asked for is done. The next start tries again to clear up."""
        with contextlib.suppress(OSError):
            self._clear()


WORDS = {
    INSTALLED: "installed version {version} in Home Assistant; restart Home Assistant to load it",
    UPDATED: "updated the copy in Home Assistant to {version}; restart Home Assistant to load it",
    CURRENT: "version {version} is in place",
    ELSEWHERE: "Home Assistant has a copy this app did not put there (version {version}); "
    "left alone",
    LEFT: "left to you (option integration: leave)",
    REMOVED: "not in Home Assistant (option integration: remove)",
    FAILED: "not installed: {reason}",
}


def confined() -> bool:
    """Whether the kernel holds this program to its AppArmor profile."""
    for path in ("/proc/self/attr/apparmor/current", "/proc/self/attr/current"):
        with contextlib.suppress(OSError):
            label = Path(path).read_text(encoding="ascii", errors="replace").strip("\0\n ")
            return label.endswith("//integration (enforce)")
    return False


def _record(status: Path, outcome: dict[str, object]) -> None:
    """Write the outcome down, to that file and to no other.

    This program may write where the app's other processes may not. A link that
    one of them had left here would lead it there, so none is followed: not in
    place of the folder, and not in place of the file.
    """
    status.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    folder = os.open(status.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        new = f"{status.name}.new"
        with contextlib.suppress(FileNotFoundError):
            os.unlink(new, dir_fd=folder)
        created = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with open(os.open(new, created, 0o600, dir_fd=folder), "w", encoding="utf-8") as file:
            json.dump(outcome, file)
        os.replace(new, status.name, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        os.close(folder)


def _report(outcome: Outcome) -> None:
    said = WORDS[outcome["outcome"]]
    _say(said.format(version=outcome["version"] or "unknown", reason=outcome["reason"]))
    if outcome["changed"]:
        _say(
            "the copy that was there had been changed since the app put it there; it is kept in "
            f"Home Assistant's configuration folder, under {' and '.join(outcome['changed'])}. To "
            "look after the integration yourself, set the option integration to leave"
        )


def main(argv: list[str], installer: Installer | None = None, status: Path = STATUS) -> int:
    if len(argv) != 1 or argv[0] not in ACTIONS:
        _say(f"usage: install-integration {'|'.join(ACTIONS)}")
        return 2
    os.umask(0o022)
    installer = installer or Installer()
    outcome = installer.run(argv[0])
    _report(outcome)
    try:
        # Whether the kernel holds the app to its profile as well: the bridge
        # says so, as the set-up finding HOST-01, where it does not.
        _record(status, {**outcome, "confined": confined()})
    except OSError as err:
        _say(f"the outcome could not be recorded: {err.strerror}")
        return 0
    if outcome["changed"]:
        try:
            installer.reported()
        except OSError as err:
            _say(f"earlier changed copies could not be cleared up: {err.strerror}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
