"""The app's installer for the Home Assistant integration (ADR-0034).

``addon/install_integration.py`` runs at every start of the app, as root, with
Home Assistant's configuration folder in reach. Subjects: that it installs and
updates its own copy and takes it away again; that it never touches a copy it
did not make, nor anything else in the folder; that it keeps what somebody has
changed in its own copy and says where; that Home Assistant never finds
half a copy, however a start was cut short; and that a failure is reported in
one word and never stops the app.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "addon" / "install_integration.py"
INTEGRATION = REPO / "custom_components" / "the_cookie_jar"

_spec = importlib.util.spec_from_file_location("install_integration", SCRIPT)
assert _spec and _spec.loader
module = importlib.util.module_from_spec(_spec)
sys.modules["install_integration"] = module
_spec.loader.exec_module(module)


class HomeAssistant:
    """A configuration folder with somebody's secrets and another integration."""

    def __init__(self, root: Path):
        self.source = root / "image" / "the_cookie_jar"
        self.source.mkdir(parents=True)
        self.config = root / "homeassistant"
        self.components = self.config / "custom_components"
        self.target = self.components / "the_cookie_jar"
        (self.config / ".storage").mkdir(parents=True)
        (self.config / ".storage" / "auth").write_text("tokens")
        (self.config / "secrets.yaml").write_text("password: x")
        self.told: list[str] = []  # the changed copies that the bridge heard of
        self.release("1.0.0")

    def release(self, version: str, **files: str) -> None:
        """What the image carries: one version, a sub-folder, and ``files``."""
        shutil.rmtree(self.source)
        (self.source / "core").mkdir(parents=True)
        (self.source / "core" / "parser.py").write_text(f"# {version}")
        manifest = {"domain": "the_cookie_jar", "version": version}
        (self.source / "manifest.json").write_text(json.dumps(manifest))
        for name, text in files.items():
            (self.source / f"{name}.py").write_text(text)
        self.installer = module.Installer(self.source, self.components)

    def tree(self) -> dict[str, str]:
        return {
            path.relative_to(self.config).as_posix(): path.read_text()
            for path in sorted(self.config.rglob("*"))
            if path.is_file()
        }

    def version(self) -> str:
        return json.loads((self.target / "manifest.json").read_text())["version"]

    def kept(self) -> dict[str, str]:
        """The changed copies that were kept: each one's name with its parser.py."""
        own = self.config / ".the_cookie_jar"
        found = sorted(own.iterdir()) if own.exists() else []
        return {path.name: (path / "core" / "parser.py").read_text() for path in found}

    def run(self, action: str = "install", *, recorded: bool = True) -> dict[str, Any]:
        """One start of the app; ``recorded``: the outcome got to where the bridge reads it."""
        self.installer = module.Installer(self.source, self.components)
        outcome = self.installer.run(action)
        if recorded and outcome["changed"]:
            self.told += outcome["changed"]
            self.installer.reported()
        return outcome


@pytest.fixture
def ha(tmp_path):
    return HomeAssistant(tmp_path)


# -- installing and updating ------------------------------------------------------


def test_a_first_start_installs_it_and_touches_nothing_else(ha):
    before = ha.tree()
    assert ha.run() == {"outcome": "installed", "version": "1.0.0", "reason": "", "changed": []}
    after = ha.tree()
    mine = {name for name in after if name.startswith("custom_components/the_cookie_jar/")}
    assert {name: after[name] for name in after.keys() - mine} == before
    assert {name.rsplit("the_cookie_jar/")[1] for name in mine} == {
        "manifest.json",
        "core/parser.py",
        module.NOTE,
    }
    assert ha.target.stat().st_mode & 0o777 == 0o755
    assert (ha.target / "manifest.json").stat().st_mode & 0o777 == 0o644


def test_the_next_start_leaves_it_as_it_is(ha):
    ha.run()
    written = (ha.target / "manifest.json").stat().st_ino
    assert ha.run()["outcome"] == "current"
    assert (ha.target / "manifest.json").stat().st_ino == written


def test_the_copies_python_makes_beside_the_code_are_no_change(ha):
    ha.run()
    (ha.target / "core" / "__pycache__").mkdir()
    (ha.target / "core" / "__pycache__" / "parser.cpython-314.pyc").write_bytes(b"x")
    assert ha.run()["outcome"] == "current"


def test_a_new_release_replaces_the_whole_folder(ha):
    ha.release("1.0.0", gone="old")
    ha.run()
    ha.release("1.1.0", new="new")
    assert ha.run() == {"outcome": "updated", "version": "1.1.0", "reason": "", "changed": []}
    assert ha.version() == "1.1.0"
    # Nothing of the copy before is left, nor of the work.
    assert not (ha.config / ".the_cookie_jar").exists()
    assert (ha.target / "new.py").exists() and not (ha.target / "gone.py").exists()


@pytest.mark.parametrize("damage", ["changed", "missing", "extra", "link", "no digests"])
def test_its_own_copy_is_put_right_and_the_changed_one_is_kept(ha, damage):
    ha.run()
    parser = ha.target / "core" / "parser.py"
    if damage == "changed":
        parser.write_text("# something else")
    elif damage == "missing":
        parser.unlink()
    elif damage == "extra":
        (ha.target / "more.py").write_text("")
    elif damage == "link":
        parser.unlink()
        parser.symlink_to(ha.config / "secrets.yaml")
    else:  # whether it was changed cannot be told: kept as well
        (ha.target / module.NOTE).write_text("{}")
        ha.release("1.1.0")
        (ha.source / "core" / "parser.py").write_text("# 1.0.0")
    outcome = ha.run()
    assert (outcome["outcome"], outcome["changed"]) == ("updated", [".the_cookie_jar/changed-1"])
    kept = ha.config / outcome["changed"][0]
    assert {
        "changed": lambda: (kept / "core/parser.py").read_text() == "# something else",
        "missing": lambda: not (kept / "core/parser.py").exists(),
        "extra": lambda: (kept / "more.py").exists(),
        "link": lambda: (kept / "core/parser.py").is_symlink(),
        "no digests": lambda: (kept / "manifest.json").exists(),
    }[damage]()
    assert parser.read_text() == "# 1.0.0" and not parser.is_symlink()
    assert not (ha.target / "more.py").exists()
    assert (ha.config / "secrets.yaml").read_text() == "password: x"


def test_a_changed_copy_is_kept_through_an_update_and_a_removal(ha):
    ha.run()
    (ha.target / "core" / "parser.py").write_text("# mine")
    ha.release("1.1.0")
    assert ha.run()["changed"] == [".the_cookie_jar/changed-1"]
    assert (ha.version(), ha.kept()) == ("1.1.0", {"changed-1": "# mine"})
    # It is said once, by the start that did it.
    assert ha.run() == {"outcome": "current", "version": "1.1.0", "reason": "", "changed": []}
    (ha.target / "core" / "parser.py").write_text("# mine again")
    ha.release("1.1.0")
    outcome = ha.run("remove")
    assert (outcome["outcome"], outcome["changed"]) == ("removed", [".the_cookie_jar/changed-2"])
    assert not ha.target.exists()
    assert ha.kept() == {"changed-1": "# mine", "changed-2": "# mine again"}


def test_the_last_three_changed_copies_are_kept(ha):
    ha.run()
    for number in range(1, 12):  # past 9: they are numbers, not text
        (ha.target / "core" / "parser.py").write_text(f"# {number}")
        ha.release("1.0.0")
        assert ha.run()["changed"] == [f".the_cookie_jar/changed-{number}"]
    assert ha.kept() == {"changed-9": "# 9", "changed-10": "# 10", "changed-11": "# 11"}


@pytest.mark.parametrize("made_by", [Path.mkdir, Path.touch, lambda p: p.symlink_to("changed-1")])
def test_names_like_its_own_do_not_keep_the_old_copies_from_going(ha, made_by):
    ha.run()
    own = ha.config / ".the_cookie_jar"
    own.mkdir()
    made_by(own / "changed-02")
    (own / "changed-3").write_text("somebody's notes")
    for number in range(4, 9):  # none of theirs is written over
        (ha.target / "core" / "parser.py").write_text(f"# {number}")
        ha.release("1.0.0")
        assert ha.run()["changed"] == [f".the_cookie_jar/changed-{number}"]
    names = {path.name for path in own.iterdir()}
    assert names == {"changed-02", "changed-3", "changed-6", "changed-7", "changed-8"}


def test_a_copy_nobody_was_told_of_is_reported_by_the_next_start(ha, tmp_path, monkeypatch):
    """The power went, or the time was up, before the outcome was written down."""
    ha.run()
    (ha.target / "core" / "parser.py").write_text("# mine")
    ha.release("1.1.0")
    assert ha.run(recorded=False)["changed"] == [".the_cookie_jar/changed-1"]
    # Left alone from then on: it stays as it is, and is reported when that ends.
    assert ha.run("leave")["changed"] == []
    # A second one before that: both are named.
    (ha.target / "core" / "parser.py").write_text("# mine again")
    both = [".the_cookie_jar/changed-1", ".the_cookie_jar/changed-2"]
    status = tmp_path / "status.json"
    with monkeypatch.context() as patch:
        patch.setattr(module, "_record", _refuse)
        assert module.main(["install"], ha.installer, status) == 0
    assert module.main(["install"], ha.installer, status) == 0
    said = json.loads(status.read_text())
    assert (said["outcome"], said["changed"]) == ("current", both)
    assert ha.kept() == {"changed-1": "# mine", "changed-2": "# mine again"}
    assert ha.run()["changed"] == []


def _refuse(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


def test_somebody_elses_files_beside_the_changed_copies_stay(ha):
    ha.run()
    (ha.config / ".the_cookie_jar" / "changed-mine").mkdir(parents=True)
    (ha.config / ".the_cookie_jar" / "notes.txt").write_text("")
    (ha.target / "core" / "parser.py").write_text("# mine")
    ha.release("1.1.0")
    assert ha.run()["changed"] == [".the_cookie_jar/changed-1"]
    names = {path.name for path in (ha.config / ".the_cookie_jar").iterdir()}
    assert names == {"changed-1", "changed-mine", "notes.txt"}


def test_the_real_integration_is_installed_byte_for_byte(tmp_path):
    ha = HomeAssistant(tmp_path)
    installer = module.Installer(INTEGRATION, ha.components)
    outcome = installer.run("install")
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    assert outcome == {
        "outcome": "installed",
        "version": manifest["version"],
        "reason": "",
        "changed": [],
    }
    assert module._digests(ha.target) == module._digests(INTEGRATION)


# -- a copy somebody else looks after -------------------------------------------------


@pytest.mark.parametrize("action", ["install", "remove"])
@pytest.mark.parametrize("how", ["folder", "link", "link to nowhere"])
def test_a_copy_it_did_not_make_is_left_alone(ha, tmp_path, action, how):
    ha.components.mkdir()
    if how == "folder":
        shutil.copytree(ha.source, ha.target)
        (ha.target / "manifest.json").write_text('{"version": "0.9.0"}')
    elif how == "link":
        checkout = tmp_path / "checkout"
        shutil.copytree(ha.source, checkout)
        (checkout / module.NOTE).write_text("{}")
        ha.target.symlink_to(checkout)
    else:
        ha.target.symlink_to(tmp_path / "closed")
    before = ha.tree()
    outcome = ha.run(action)
    assert outcome["outcome"] == "elsewhere"
    assert outcome["version"] == {"folder": "0.9.0", "link": "1.0.0"}.get(how, "")
    assert ha.tree() == before


NO_INTEGRATION = {"outcome": "failed", "version": "", "reason": "not_an_integration", "changed": []}


@pytest.mark.parametrize("how", ["file", "no manifest", "a pipe", "half a manifest"])
def test_what_home_assistant_could_not_load_either_is_left_alone_and_said(ha, how):
    """Otherwise the app would ask for a restart that changes nothing, for ever."""
    ha.components.mkdir()
    if how == "file":
        ha.target.write_text("not a folder")
    else:
        ha.target.mkdir()
        (ha.target / "mine.py").write_text("")
    if how == "a pipe":  # reading it would wait for ever
        os.mkfifo(ha.target / "manifest.json")
    elif how == "half a manifest":
        (ha.target / "manifest.json").write_text('{"domain": "the_cook')
    before = ha.tree()
    assert ha.run() == NO_INTEGRATION
    assert ha.run("remove")["outcome"] == "removed"
    assert ha.tree() == before


def test_a_version_somebody_else_wrote_is_only_used_if_it_looks_like_one(ha):
    ha.components.mkdir()
    shutil.copytree(ha.source, ha.target)
    for text in ('{"version": "<b>1</b>"}', '{"version": 3}', "[]", "{", "[" * 100_000):
        (ha.target / "manifest.json").write_text(text)
        assert ha.run() == NO_INTEGRATION


def test_a_folder_that_was_emptied_is_filled(ha):
    (ha.target / "__pycache__").mkdir(parents=True)
    (ha.target / "__pycache__" / "old.pyc").write_text("")
    (ha.target / "core").mkdir()
    assert ha.run()["outcome"] == "updated"
    assert ha.version() == "1.0.0"
    assert not (ha.target / "__pycache__").exists()


def test_leave_does_not_even_look(ha, monkeypatch):
    monkeypatch.setattr(module.os.path, "lexists", lambda path: pytest.fail("looked"))
    assert ha.run("leave")["outcome"] == "left"


# -- taking it away again ----------------------------------------------------------------


def test_remove_takes_its_own_copy_away(ha):
    before = ha.tree()
    ha.run()
    assert ha.run("remove") == {"outcome": "removed", "version": "", "reason": "", "changed": []}
    assert not ha.target.exists() and not ha.installer.work.exists()
    assert ha.tree() == before
    assert ha.run("remove")["outcome"] == "removed"


# -- never half a copy ---------------------------------------------------------------------


def _stop_at(monkeypatch, number: int):
    """Have the ``number``-th change to the disk not happen, as in a power cut."""

    class PowerCut(BaseException):
        pass

    done = 0

    def counted(real):
        def change(*args, **kwargs):
            nonlocal done
            done += 1
            if done == number:
                raise PowerCut
            return real(*args, **kwargs)

        return change

    for owner, name in (
        (Path, "mkdir"),
        (Path, "rename"),
        (Path, "write_text"),
        (module.shutil, "copyfile"),
        (module.shutil, "rmtree"),
    ):
        monkeypatch.setattr(owner, name, counted(getattr(owner, name)))
    return PowerCut


@pytest.mark.parametrize("before", ["none", "its own", "changed"])
@pytest.mark.parametrize("action", ["install", "remove"])
def test_a_start_cut_short_at_any_point_is_put_right_by_the_next(
    tmp_path, monkeypatch, action, before
):
    stops = 0
    for number in range(1, 40):
        ha = HomeAssistant(tmp_path / str(number))
        whole = []
        if before != "none":
            ha.run()
            if before == "changed":
                (ha.target / "core" / "parser.py").write_text("# mine")
            whole.append(module._digests(ha.target))
            ha.release("1.1.0")
        whole.append(module._digests(ha.source))
        with monkeypatch.context() as patch:
            power_cut = _stop_at(patch, number)
            try:
                ha.run(action)
            except power_cut:
                stops += 1
            else:
                break
        # What Home Assistant finds if it starts now: a whole copy, or none.
        if ha.target.exists():
            assert module._digests(ha.target) in whole
        assert not [p for p in ha.components.glob("*") if p != ha.target]
        if action == "remove":
            assert ha.run("remove")["outcome"] == "removed"
            assert not ha.target.exists()
        else:
            assert ha.run()["outcome"] in {"installed", "updated", "current"}
            assert module._digests(ha.target) == module._digests(ha.source)
        # What somebody had changed is there once, whole and reported, and nothing else is.
        assert ha.kept() == ({"changed-1": "# mine"} if before == "changed" else {})
        assert set(ha.told) == ({".the_cookie_jar/changed-1"} if before == "changed" else set())
        if before != "changed":
            assert not (ha.config / ".the_cookie_jar").exists()
    assert stops >= (0 if (action, before) == ("remove", "none") else 4)


def test_an_update_that_cannot_be_put_in_place_keeps_the_copy_before(ha, monkeypatch):
    ha.run()
    ha.release("1.1.0")
    real = Path.rename

    def rename(self, target):
        if self.name == "new":
            raise OSError(errno.EIO, "I/O error", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    assert ha.run() == {"outcome": "failed", "version": "", "reason": "write_failed", "changed": []}
    assert ha.version() == "1.0.0"


def test_a_copy_that_does_not_read_back_the_same_is_not_put_in_place(ha, monkeypatch):
    ha.run()
    ha.release("1.1.0")
    monkeypatch.setattr(
        module.shutil, "copyfile", lambda source, target, **_: Path(target).write_text("")
    )
    assert ha.run()["reason"] == "write_failed"
    assert ha.version() == "1.0.0"


# -- what can stand in the way ------------------------------------------------------------------


def test_a_folder_that_is_not_mapped_is_no_access(ha, tmp_path):
    installer = module.Installer(ha.source, tmp_path / "missing" / "custom_components")
    assert installer.run("install")["reason"] == "no_access"
    assert not (tmp_path / "missing").exists()
    assert installer.run("remove")["outcome"] == "removed"


@pytest.mark.parametrize(
    ("number", "reason"),
    [
        (errno.EACCES, "no_access"),
        (errno.EROFS, "no_access"),
        (errno.ENOSPC, "no_space"),
        (errno.EIO, "write_failed"),
    ],
)
def test_a_refusal_by_the_system_is_named(ha, monkeypatch, capsys, number, reason):
    def refuse(*_args, **_kwargs):
        raise OSError(number, "no", "/homeassistant/x")

    monkeypatch.setattr(module.shutil, "copyfile", refuse)
    assert ha.run() == {"outcome": "failed", "version": "", "reason": reason, "changed": []}
    assert "/homeassistant/x" in capsys.readouterr().err


def test_a_custom_components_folder_that_is_a_link_is_refused(ha, tmp_path):
    (tmp_path / "other").mkdir()
    ha.components.symlink_to(tmp_path / "other")
    assert ha.run()["reason"] == "unusual_folder"
    assert not any((tmp_path / "other").iterdir())


@pytest.mark.parametrize("action", ["install", "remove"])
def test_a_work_folder_that_leads_elsewhere_is_refused(ha, tmp_path, action):
    ha.run()
    (tmp_path / "other" / "work").mkdir(parents=True)
    (ha.config / ".the_cookie_jar").symlink_to(tmp_path / "other")
    ha.release("1.1.0")
    assert ha.run(action)["reason"] == "unusual_folder"
    assert (tmp_path / "other" / "work").exists()
    assert ha.version() == "1.0.0"


def test_a_changed_copy_that_cannot_be_kept_is_not_deleted(ha, monkeypatch):
    ha.run()
    (ha.target / "core" / "parser.py").write_text("# mine")
    ha.release("1.1.0")
    real = Path.rename

    def rename(self, target):
        if Path(target).name.startswith("changed-"):
            raise OSError(errno.EIO, "I/O error", str(self))
        return real(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", rename)
        assert ha.run()["outcome"] == "updated"
    # The next start finds it and tries again.
    outcome = ha.run()
    assert (outcome["outcome"], outcome["changed"]) == ("current", [".the_cookie_jar/changed-1"])
    assert ha.kept() == {"changed-1": "# mine"}


def test_an_image_without_the_integration_installs_nothing(ha):
    shutil.rmtree(ha.source)
    ha.source.mkdir()
    assert ha.run()["reason"] == "incomplete"
    assert not ha.components.exists()


# -- the program ---------------------------------------------------------------------------------


def test_the_outcome_is_recorded_for_the_bridge(ha, tmp_path, capsys, monkeypatch):
    status = tmp_path / "run" / "integration.json"
    monkeypatch.setattr(module, "confined", lambda: True)
    assert module.main(["install"], ha.installer, status) == 0
    assert json.loads(status.read_text()) == {
        "outcome": "installed",
        "version": "1.0.0",
        "reason": "",
        "changed": [],
        "confined": True,
    }
    assert status.stat().st_mode & 0o777 == 0o600  # for the app's own processes, nobody else
    assert "restart Home Assistant" in capsys.readouterr().err


@pytest.mark.parametrize("planted", ["the new file", "the file", "the folder"])
def test_a_planted_link_does_not_lead_it_elsewhere(ha, tmp_path, monkeypatch, capsys, planted):
    """The app's other processes run as root as well, and may not write there."""
    ha.components.mkdir()
    shutil.copytree(ha.source, ha.target)
    before = ha.tree()
    run = tmp_path / "run"
    status = run / "integration.json"
    note = ha.target / module.NOTE  # with it, the copy would pass for the app's own
    if planted == "the folder":
        run.symlink_to(ha.target)
    else:
        run.mkdir()
        (run / ("integration.json.new" if planted == "the new file" else status.name)).symlink_to(
            note
        )
    assert module.main(["install"], ha.installer, status) == 0
    assert ha.tree() == before
    if planted == "the folder":
        assert "could not be recorded" in capsys.readouterr().err
    else:
        assert not status.is_symlink()
        assert json.loads(status.read_text())["outcome"] == "elsewhere"


def test_a_changed_copy_is_named_in_the_log(ha, tmp_path, capsys):
    ha.run()
    (ha.target / "core" / "parser.py").write_text("# mine")
    ha.release("1.1.0")
    status = tmp_path / "s.json"
    assert module.main(["install"], ha.installer, status) == 0
    assert json.loads(status.read_text())["changed"] == [".the_cookie_jar/changed-1"]
    said = capsys.readouterr().err
    assert "under .the_cookie_jar/changed-1" in said and "integration to leave" in said
    assert module.main(["install"], module.Installer(ha.source, ha.components), status) == 0
    assert "had been changed" not in capsys.readouterr().err


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("action", module.ACTIONS)
def test_whether_the_profile_holds_is_written_down_for_the_bridge(
    ha, tmp_path, monkeypatch, action, held
):
    # The bridge says it where people look (ha_setup.host_findings).
    monkeypatch.setattr(module, "confined", lambda: held)
    status = tmp_path / "s.json"
    assert module.main([action], ha.installer, status) == 0
    assert json.loads(status.read_text())["confined"] is held


def test_a_status_that_cannot_be_written_does_not_stop_the_app(ha, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    assert module.main(["install"], ha.installer, tmp_path / "file" / "s.json") == 0


@pytest.mark.parametrize("argv", [[], ["everything"], ["install", "/etc"]])
def test_nothing_but_the_three_words_is_taken(ha, argv, capsys):
    assert module.main(argv, ha.installer) == 2
    assert "usage" in capsys.readouterr().err
    assert not ha.components.exists()


@pytest.mark.parametrize(
    ("label", "held"),
    [
        ("local_the_cookie_jar//integration (enforce)\n", True),
        ("local_the_cookie_jar//integration (complain)\n", False),
        ("docker-default (enforce)\n", False),
        ("unconfined\n", False),
        (None, False),
    ],
)
def test_it_knows_whether_its_profile_holds(monkeypatch, label, held):
    def read_text(self, **_):
        assert self.is_relative_to("/proc/self/attr")
        if label is None:
            raise OSError(errno.EINVAL, "Invalid argument")
        return label

    monkeypatch.setattr(Path, "read_text", read_text)
    assert module.confined() is held


def test_every_outcome_has_words():
    outcomes = {
        module.INSTALLED,
        module.UPDATED,
        module.CURRENT,
        module.ELSEWHERE,
        module.LEFT,
        module.REMOVED,
        module.FAILED,
    }
    assert set(module.WORDS) == outcomes
