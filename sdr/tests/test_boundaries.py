"""What the code of the platform must not contain or import."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

from biscuit_bridge.platform import errors as app_errors
from biscuit_bridge.platform import ids as app_ids
from cookie_jar_sdr.contracts import IdKind, errors, new_id

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "sdr" / "cookie_jar_sdr"
SOURCES = sorted(PACKAGE.rglob("*.py"))

#: What each part may import of the others. A new part needs a row here, and with
#: it a decision about what it may know.
MAY_IMPORT: dict[str, set[str]] = {
    "contracts": set(),
    "hardware": {"contracts"},
    "interface": {"contracts"},
    "link": {"contracts", "interface"},
    "store": {"contracts", "interface"},
    # Band plans that come with the platform. They are data.
    "plans": {"contracts"},
    # And the decoders that there are, which are data too.
    "kinds": {"contracts"},
    "controller": {"contracts", "interface", "kinds", "link", "plans", "store", "runtime"},
    "api": {"contracts", "interface", "link", "runtime"},
    # It is the api with next to nothing on offer.
    "gate": {"api", "confine", "link", "runtime"},
    "uplink": {"contracts", "interface", "link", "runtime"},
    # It sees spectra, and never a radio or the database.
    "scanner": {"contracts", "interface", "link", "runtime"},
    # It has the network and the broker's password. What it may know is chosen elsewhere.
    "mqtt": {"contracts", "interface", "link", "runtime"},
    # They get samples, and give words. Neither a radio nor the database is within reach.
    "decoders": {"contracts", "link", "runtime"},
    # Our own programs for them. They know nothing at all of the platform.
    "detectors": set(),
    "drivers": {"contracts", "hardware"},
    "agent": {"contracts", "drivers", "link", "runtime"},
    "dsp": {"contracts", "link", "runtime"},
    "runtime": {"alive", "confine"},
    "confine": set(),
    # Docker starts it every minute in every container, so it loads nothing.
    "alive": set(),
    # The probe is a part of the agent, and is loaded only when it is asked for.
    "sdrctl": {"agent", "contracts", "interface", "link", "store", "runtime"},
}
#: Third-party libraries, by part.
LIBRARIES: dict[str, set[str]] = {
    "contracts": {"msgspec"},
    "hardware": set(),
    "interface": {"msgspec"},
    "link": {"aiohttp", "msgspec"},
    "store": {"msgspec"},
    "plans": set(),
    "kinds": set(),
    "controller": {"aiohttp", "msgspec"},
    "api": {"aiohttp", "msgspec"},
    "gate": {"aiohttp"},
    "uplink": {"aiohttp"},
    "scanner": {"aiohttp", "msgspec"},
    "mqtt": {"aiohttp", "paho"},
    "decoders": {"aiohttp", "msgspec"},
    "detectors": {"numpy"},
    # Each driver may need a library of its own, and only its image has it.
    "drivers": {"msgspec", "numpy"},
    "agent": {"aiohttp", "msgspec"},
    "dsp": {"aiohttp", "msgspec", "numpy"},
    "runtime": set(),
    "alive": set(),
    "confine": set(),
    "sdrctl": {"msgspec"},
}


def _part(path: Path) -> str:
    """The folder in the package, or the module that stands there alone."""
    inside = path.relative_to(PACKAGE).parts
    return inside[0].removesuffix(".py").replace("__init__", "")


def _imports(path: Path) -> tuple[set[str], set[str]]:
    """The parts of the platform and the top-level packages that a file imports."""
    package = ("cookie_jar_sdr", *path.relative_to(PACKAGE).parts[:-1])
    parts, outside = set(), set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*base, *([node.module] if node.module else [])])
            names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
        else:
            continue
        for name in names:
            top, _, rest = name.partition(".")
            if top != "cookie_jar_sdr":
                outside.add(top)
            elif rest:
                parts.add(rest.split(".")[0])
    return parts, outside


def _known_parts() -> set[str]:
    return {_part(path) for path in SOURCES} - {""}


def test_every_part_has_its_row():
    assert _known_parts() == set(MAY_IMPORT) == set(LIBRARIES)


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.relative_to(PACKAGE).as_posix())
def test_a_part_imports_only_what_it_may(path):
    part = _part(path)
    parts, outside = _imports(path)
    known = _known_parts()
    assert (parts & known) - {part} <= MAY_IMPORT.get(part, set())
    third_party = outside - sys.stdlib_module_names
    assert third_party <= LIBRARIES.get(part, set())


def test_the_import_reader_sees_a_forbidden_import(tmp_path, monkeypatch):
    """The test above is only worth something if it can fail."""
    monkeypatch.setitem(globals(), "PACKAGE", tmp_path)
    (tmp_path / "contracts").mkdir()
    probe = tmp_path / "contracts" / "probe.py"
    probe.write_text("from ..hardware import esp32\nfrom biscuit_bridge import x\n", "utf-8")
    parts, outside = _imports(probe)
    assert "hardware" in parts
    assert outside == {"biscuit_bridge"}


def test_a_library_of_a_driver_is_loaded_by_that_driver_alone():
    """An agent without the simulated radio needs no numpy, and a crash of a library
    must not take the agent along."""
    for path in SOURCES:
        parts, outside = _imports(path)
        if _part(path) in ("dsp", "detectors"):
            continue
        if path.parent.name == "drivers" and path.stem not in ("__init__", "base", "registry"):
            continue
        if path.parent.name == "espsdr":
            continue
        assert "numpy" not in outside, path
        assert _part(path) != "agent" or "drivers.simulated" not in path.read_text("utf-8"), parts


#: Words by which the known radio libraries transmit.
TRANSMIT = re.compile(
    r"SOAPY_SDR_TX|writeStream|activate_tx|start_tx|set_tx|hackrf_start_tx|transmit\(|bladerf_sync_tx",
    re.IGNORECASE,
)


def test_no_code_can_transmit():
    assert TRANSMIT.search("dev.writeStream(tx, samples)")
    found = [path.name for path in SOURCES if TRANSMIT.search(path.read_text(encoding="utf-8"))]
    assert found == []


def test_formats_shared_with_the_app_are_the_same():
    """The platform imports nothing from the app, so only this notices a change."""
    assert app_ids.DEVICE_ID_RE.fullmatch(new_id(IdKind.DEVICE))
    assert app_ids.ULID_RE.fullmatch(new_id(IdKind.EVENT).removeprefix(IdKind.EVENT.value))
    assert all(app_errors.is_error_code(code) for code in errors.ERROR_CODES)
