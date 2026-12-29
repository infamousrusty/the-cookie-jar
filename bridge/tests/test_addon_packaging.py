"""The add-on's packaging contract: image definition, manifest and launcher.

The image itself is built and exercised in CI (``scripts/addon_smoke.sh``).
These tests pin the parts that can be checked without Docker, so a regression
is caught by the ordinary test job and on a developer's machine:

- the Dockerfile names a digest-pinned base (the Supervisor no longer injects
  one) and carries the labels the Supervisor reads;
- the manifest starts under the image's own s6 init and never ships a secret;
- ``addon/run.sh`` turns ``options.json`` into a configuration the real loader
  accepts, keeps secrets out of it, and cannot be steered by an option value;
- the upload receiver is a second s6 service that is off by default, serves
  HTTPS only, and is restarted after a crash but not after a refusal;
- the integration's installer is started before the bridge with the operator's
  choice and none of the app's secrets (its work: ``test_addon_integration``).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from biscuit_bridge.access import INGRESS_GATEWAY, peer_allowed
from biscuit_bridge.config import load
from biscuit_bridge.identity import MacMode

REPO = Path(__file__).resolve().parents[2]
ADDON = REPO / "addon"
RUN_SH = ADDON / "run.sh"
RECEIVER_SH = ADDON / "receiver.sh"
START_RECEIVER = ADDON / "start_receiver.py"
S6 = ADDON / "s6-overlay"
SERVICE = S6 / "s6-rc.d" / "receiver"

# The receiver's own loader, to check what receiver.sh renders. It is a
# separate package.
sys.path.insert(0, str(REPO / "receiver"))
from wardrive_receiver.service import certificate as receiver_certificate  # noqa: E402
from wardrive_receiver.service import server as receiver_server  # noqa: E402
from wardrive_receiver.service import settings as receiver_settings  # noqa: E402

MANIFEST = yaml.safe_load((ADDON / "config.yaml").read_text(encoding="utf-8"))
DOCKERFILE = (ADDON / "Dockerfile").read_text(encoding="utf-8")

SECRET_OPTIONS = ("mqtt_password", "mac_hash_key")
PUBLISHED_IMAGE = "ghcr.io/infamousrusty/the-cookie-jar-addon"


# -- image definition ---------------------------------------------------------


def test_base_image_is_named_and_pinned_by_digest():
    # The stage that compiles the radio's libraries has the same one, on the machine that builds.
    froms = re.findall(r"^FROM (?:--platform=\S+ )?(\S+)", DOCKERFILE, flags=re.MULTILINE)
    assert len(froms) == 2 and len(set(froms)) == 1
    assert re.fullmatch(
        r"ghcr\.io/home-assistant/base-python:[\w.\-]+@sha256:[0-9a-f]{64}", froms[0]
    ), froms[0]


def test_dockerfile_does_not_depend_on_an_injected_base():
    # Supervisor 2026.04.0 stopped passing BUILD_FROM and reading build.yaml.
    instructions = [
        line for line in DOCKERFILE.splitlines() if line.strip() and not line.startswith("#")
    ]
    assert not any("BUILD_FROM" in line for line in instructions)
    assert not (ADDON / "build.yaml").exists()
    assert not (ADDON / "build.json").exists()


def test_supervisor_labels_match_the_manifest():
    assert 'io.hass.version="${BUILD_VERSION}"' in DOCKERFILE
    assert 'io.hass.type="app"' in DOCKERFILE
    label = re.search(r'io\.hass\.arch="([^"]+)"', DOCKERFILE)
    assert label is not None
    assert sorted(label.group(1).split("|")) == sorted(MANIFEST["arch"])


def test_dependencies_install_from_wheels_only_and_pip_is_removed():
    assert "--only-binary=:all:" in DOCKERFILE
    assert "pip uninstall --yes --root-user-action=ignore pip" in DOCKERFILE


# -- the dependency lock ---------------------------------------------------------

LOCK = ADDON / "requirements.txt"
RANGE_FILES = tuple(REPO / part / "requirements.txt" for part in ("bridge", "receiver", "sdr"))


def _logical_lines(text: str) -> list[str]:
    """Requirement lines with continuations joined and comments removed."""
    lines = []
    for line in text.replace("\\\n", " ").splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if line:
            lines.append(line)
    return lines


def _locked() -> dict[str, tuple[Version, list[str]]]:
    """Every pin in the lock: canonical name -> (version, its hashes)."""
    pins: dict[str, tuple[Version, list[str]]] = {}
    for line in _logical_lines(LOCK.read_text(encoding="utf-8")):
        requirement, *options = line.split()
        name, separator, version = requirement.partition("==")
        assert separator, f"not an exact pin: {line}"
        assert all(option.startswith("--hash=") for option in options), line
        key = canonicalize_name(name)
        assert key not in pins, f"{name} is pinned twice"
        pins[key] = (Version(version), [option.removeprefix("--hash=") for option in options])
    return pins


def _ranges() -> list[Requirement]:
    return [
        Requirement(line)
        for path in RANGE_FILES
        for line in _logical_lines(path.read_text(encoding="utf-8"))
    ]


def test_the_image_installs_the_lock_and_nothing_else():
    # One pip run, from one file: all programs share one interpreter, and a
    # second run could leave one program's floor unmet. What compiles the radio's
    # libraries is another stage, of which only their folder is taken over.
    _, app = DOCKERFILE.split("\nFROM ghcr.io/")
    assert re.findall(r"COPY --from=radio (\S+)", app) == [
        "/out/lib/",
        "/out/bin/",
        "/out/sources/",
    ]
    installs = re.findall(r"pip3 install[^&]*", app)
    assert len(installs) == 1
    install = " ".join(installs[0].replace("\\", " ").split())
    assert re.findall(r"-r (\S+)", install) == ["requirements.txt"]
    assert "COPY requirements.txt ./" in DOCKERFILE
    assert "rootfs/requirements" not in DOCKERFILE
    # A file whose digest is not in the lock, or a package the lock does not
    # name, stops the build.
    assert "--require-hashes" in install
    # PyPI and no other index: the base image points pip at a second one
    # through its environment, which --isolated makes pip ignore.
    assert "--isolated" in install
    assert "--index-url https://pypi.org/simple" in install
    # Nothing in the instructions (comments aside) widens where pip may look.
    instructions = "\n".join(
        line for line in DOCKERFILE.splitlines() if not line.lstrip().startswith("#")
    )
    for widening in ("--extra-index-url", "--find-links", "--trusted-host", "--pre", "PIP_"):
        assert widening not in instructions, widening


def test_every_locked_package_is_an_exact_version_with_a_sha256_for_each_file():
    pins = _locked()
    assert pins, "the lock is empty"
    for name, (version, hashes) in pins.items():
        assert not version.is_prerelease, f"{name} {version} is a pre-release"
        assert hashes, f"{name} has no hash"
        for digest in hashes:
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest), f"{name}: {digest}"
        assert len(set(hashes)) == len(hashes), f"{name} repeats a hash"


def test_the_lock_names_no_index_no_path_and_no_url():
    """Where packages come from is the Dockerfile's decision, in one place."""
    for line in _logical_lines(LOCK.read_text(encoding="utf-8")):
        assert not line.startswith("-"), line
        assert "://" not in line and " @ " not in line, line


def test_the_lock_satisfies_every_programs_version_ranges():
    """A range raised in either requirements file must be followed by the lock.

    This is what fails when a floor moves (for instance the receiver's aiohttp
    floor, which is a security requirement) and the lock was not regenerated.
    """
    pins = _locked()
    ranges = _ranges()
    assert {canonicalize_name(r.name) for r in ranges} >= {
        "aiohttp",
        "bleak",
        "msgspec",
        "numpy",
        "paho-mqtt",
    }
    for requirement in ranges:
        key = canonicalize_name(requirement.name)
        assert key in pins, f"{requirement.name} is required but not locked"
        version = pins[key][0]
        assert requirement.specifier.contains(version), (
            f"the lock has {requirement.name} {version}, outside {requirement.specifier}: "
            "run scripts/lock_addon.sh"
        )
    # All floors for the one package that the programs share are met at once.
    shared = [r for r in ranges if canonicalize_name(r.name) == "aiohttp"]
    assert len(shared) == 3 and all(r.specifier.contains(pins["aiohttp"][0]) for r in shared)


def test_the_lock_was_compiled_for_the_images_python():
    """Which packages are needed depends on the interpreter version."""
    base = re.search(r"^FROM ghcr\.io/home-assistant/base-python:(\d+\.\d+)-", DOCKERFILE, re.M)
    header = re.search(
        r"autogenerated by pip-compile with Python (\d+\.\d+)", LOCK.read_text(encoding="utf-8")
    )
    assert base is not None and header is not None
    assert header.group(1) == base.group(1), "recompile the lock: scripts/lock_addon.sh"


def test_the_lock_is_compiled_from_the_range_files_and_nothing_else():
    source = _logical_lines((ADDON / "requirements.in").read_text(encoding="utf-8"))
    assert source == [f"-r ../{path.relative_to(REPO)}" for path in RANGE_FILES]


def test_the_lock_script_keeps_to_pypi_a_cooldown_and_the_pinned_tool():
    script = (REPO / "scripts" / "lock_addon.sh").read_text(encoding="utf-8")
    assert "--generate-hashes" in script
    assert "--index-url https://pypi.org/simple" in script
    assert "--uploaded-prior-to P7D" in script
    assert "-u PIP_EXTRA_INDEX_URL" in script
    assert "--allow-unsafe" not in script
    pinned = re.search(
        r"^pip-tools==(\S+)",
        (REPO / "requirements-lock-tool.txt").read_text(encoding="utf-8"),
        re.M,
    )
    assert pinned is not None, "pip-tools must be pinned in requirements-lock-tool.txt"
    assert "requirements-lock-tool.txt" in script
    # CI never regenerates the lock, so its toolchain does not carry the resolver.
    assert "pip-tools" not in (REPO / "requirements-dev.txt").read_text(encoding="utf-8")


def test_the_lock_script_refuses_another_python_version(tmp_path):
    """A lock compiled on the wrong interpreter can miss or add packages."""
    fake = tmp_path / "python3"
    fake.write_text('#!/bin/sh\necho "2.7"\n', encoding="utf-8")
    fake.chmod(0o755)
    before = LOCK.read_bytes()
    result = subprocess.run(
        ["bash", str(REPO / "scripts" / "lock_addon.sh")],
        env={**os.environ, "PYTHON": str(fake)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "the image runs Python" in result.stderr and "2.7" in result.stderr
    assert LOCK.read_bytes() == before


def test_the_bridge_stays_the_main_program_and_the_receiver_is_a_service():
    assert re.search(r'^CMD \["/run\.sh"\]$', DOCKERFILE, flags=re.MULTILINE)
    assert "ENTRYPOINT" not in DOCKERFILE  # the base image's s6 init
    assert "COPY rootfs/wardrive_receiver/ ./wardrive_receiver/" in DOCKERFILE
    assert "COPY run.sh receiver.sh radio.sh backup.sh this-copy.sh /" in DOCKERFILE
    assert "COPY start_receiver.py /usr/local/bin/wardrive-receiver\n" in DOCKERFILE
    assert "COPY s6-overlay/ /etc/s6-overlay/" in DOCKERFILE


# -- the receiver's s6 service ------------------------------------------------


def test_the_service_definition_is_complete():
    assert (SERVICE / "type").read_text(encoding="utf-8") == "longrun\n"
    assert (SERVICE / "dependencies.d" / "base").exists()
    for script in ("run", "finish"):
        assert os.access(SERVICE / script, os.X_OK), script
    assert os.access(RECEIVER_SH, os.X_OK)
    assert "exec /receiver.sh" in (SERVICE / "run").read_text(encoding="utf-8")
    # In the `user` bundle, where s6-overlay 3.2 wants it. Defining the bundle
    # under s6-rc.d still works but is deprecated and warns on every start.
    assert (S6 / "user-bundles.d" / "user" / "contents.d" / "receiver").exists()
    assert not (S6 / "s6-rc.d" / "user").exists()
    # The radio's services are test_addon_radio.py's.
    files = sorted(str(p.relative_to(S6)) for p in S6.rglob("*") if p.is_file())
    everything = [name for name in files if "/radio-" not in name]
    assert everything == [
        "s6-rc.d/receiver/dependencies.d/base",
        "s6-rc.d/receiver/finish",
        "s6-rc.d/receiver/run",
        "s6-rc.d/receiver/type",
        "user-bundles.d/user/contents.d/receiver",
    ]


def _finish(tmp_path, *arguments: str):
    """Run the finish script with a stand-in for s6-permafailon on the PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    record = tmp_path / "permafailon.args"
    record.unlink(missing_ok=True)
    stub = bin_dir / "s6-permafailon"
    stub.write_text(f'#!/bin/sh\necho "$*" > "{record}"\nexit 0\n', encoding="utf-8")
    stub.chmod(0o755)
    proc = subprocess.run(
        ["sh", str(SERVICE / "finish"), *arguments],
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return proc, record.read_text(encoding="utf-8") if record.exists() else None


@pytest.mark.parametrize("code", ["0", "2"])
def test_a_disabled_stopped_or_refused_receiver_is_not_restarted(tmp_path, code):
    # 125 from a finish script is s6's "permanent failure": no restart.
    proc, asked = _finish(tmp_path, code, "0")
    assert proc.returncode == 125
    assert asked is None


@pytest.mark.parametrize(("code", "signal"), [("1", "0"), ("3", "0"), ("255", "0"), ("256", "9")])
def test_a_crashed_receiver_is_restarted_until_it_is_a_crash_loop(tmp_path, code, signal):
    proc, asked = _finish(tmp_path, code, signal)
    assert proc.returncode == 0  # s6 restarts the service
    assert f"code {code}, signal {signal}" in proc.stderr
    # Five deaths in sixty seconds, by any exit code or a fatal signal.
    assert asked is not None and asked.startswith("60 5 1-255,")
    assert "SIGKILL" in asked and "SIGSEGV" in asked


# -- manifest -----------------------------------------------------------------


def test_manifest_identity_and_init():
    assert MANIFEST["slug"] == "the_cookie_jar"
    assert MANIFEST["name"] == "The Cookie Jar"
    # s6-overlay v3 must be PID 1; Docker's own init would take its place.
    assert MANIFEST["init"] is False


def test_the_store_shows_a_pre_release_as_experimental():
    """And a stable release not: the key goes with the first one.

    The pull request that ends the pre-releases changes the settings one release before the
    version follows. In between either is right (docs/security/governance.md, section 4a).
    """
    settings = json.loads((REPO / "release-please-config.json").read_text(encoding="utf-8"))
    now = Version(MANIFEST["version"]).is_prerelease
    if settings["packages"]["."]["prerelease"] is now:
        assert (MANIFEST.get("stage", "stable") == "experimental") is now


def test_breaking_versions_are_written_as_this_project_writes_versions():
    # The Supervisor reads the list of the installed release, so a typing mistake
    # would show only after the release that carries it.
    listed = MANIFEST["breaking_versions"]
    assert listed and len(set(listed)) == len(listed)
    for version in listed:
        assert re.fullmatch(r"\d+\.\d+\.\d+(-(alpha|beta|rc)\.\d+)?", version), version


def test_manifest_names_the_published_image():
    # The Supervisor pulls <image>:<version>. One multi-arch name, no
    # per-architecture placeholder, and no tag or digest: the tag is `version`.
    image = MANIFEST["image"]
    assert image == PUBLISHED_IMAGE
    assert "{arch}" not in image
    assert ":" not in image and "@" not in image
    assert image == image.lower()


def test_the_release_workflow_publishes_the_image_the_manifest_names():
    # The name is spelt in three places: the manifest, the pre-tag guard and
    # the job that pushes. A release must not publish under any other name.
    workflow = (REPO / ".github" / "workflows" / "release-please.yml").read_text(encoding="utf-8")
    registry, owner, name = PUBLISHED_IMAGE.split("/")
    spelt = "/".join((registry, "${OWNER,,}", name))
    assert workflow.count(f'expected="{spelt}"') == 1
    assert workflow.count(f'image="{spelt}"') == 1
    source = re.search(r'org\.opencontainers\.image\.source="([^"]+)"', DOCKERFILE)
    assert source is not None
    assert source.group(1).lower() == f"https://github.com/{owner}/the-cookie-jar"


def test_the_repository_can_be_added_to_the_app_store():
    # The Supervisor only treats a git repository as an app repository when
    # repository.yaml is at its root.
    listing = yaml.safe_load((REPO / "repository.yaml").read_text(encoding="utf-8"))
    assert listing["name"] == MANIFEST["name"]
    assert listing["url"] == "https://github.com/infamousrusty/the-cookie-jar"
    assert "@" not in listing.get("maintainer", "")  # no personal address in the listing


def test_the_app_page_reads_the_one_changelog():
    # The Supervisor shows CHANGELOG.md from the app's directory on the app's
    # page and in its update dialog. It is a relative link to the root file
    # that release-please writes, so there is one changelog to keep (ADR-0017).
    # The Supervisor follows a link that stays inside the repository and
    # refuses one that leaves it or enters .git.
    link = ADDON / "CHANGELOG.md"
    assert link.is_symlink()
    assert os.readlink(link) == "../CHANGELOG.md"
    assert link.resolve() == (REPO / "CHANGELOG.md").resolve()


def test_the_image_build_stages_the_changelog_for_the_ui():
    script = (REPO / "scripts" / "stage_addon.sh").read_text(encoding="utf-8")
    assert 'cp "${src}/CHANGELOG.md" "${dest}/biscuit_bridge/CHANGELOG.md"' in script
    # ...which the Dockerfile's copy of the package then carries to /app.
    assert "COPY rootfs/biscuit_bridge/ ./biscuit_bridge/" in DOCKERFILE


def test_manifest_requests_no_broad_privilege():
    for key in ("privileged", "full_access", "host_network", "host_pid", "docker_api"):
        assert key not in MANIFEST, key
    assert MANIFEST.get("apparmor", True) is True
    # The configuration folder is for the integration's installer alone, which
    # apparmor.txt sees to (test_addon_apparmor.py).
    # One form for all entries: the app linter refuses a list of mixed forms.
    assert MANIFEST["map"] == [
        {"type": "ssl", "read_only": True},
        {"type": "homeassistant_config", "read_only": False},
    ]


def _breaking_releases(changelog: str) -> set[str]:
    """The versions whose section of the changelog has breaking changes."""
    releases = re.split(r"^## \[?([0-9][^\]\s]*)", changelog, flags=re.MULTILINE)[1:]
    return {
        version
        for version, notes in zip(releases[::2], releases[1::2], strict=True)
        if re.search(r"^### .*BREAKING CHANGES", notes, flags=re.MULTILINE)
    }


def test_a_release_with_breaking_changes_is_not_installed_by_itself():
    # The Supervisor's automatic updates stop before a version that the installed
    # release lists, so the one before has to list it too, which is not seen here.
    # The release PR stamps the version, so this fails there if it is another one
    # than was expected (docs/security/governance.md, section 4c).
    listed = MANIFEST["breaking_versions"]
    assert _breaking_releases((REPO / "CHANGELOG.md").read_text(encoding="utf-8")) <= set(listed)
    # The integration's new name, put in place by the app.
    assert "1.0.0-alpha.10" in listed


def test_breaking_releases_are_found_as_release_please_writes_them():
    notes = (
        "# Changelog\n\n## [1.0.0-alpha.10](https://github.com/x/y) (2027-01-01)\n\n\n"
        "### \u26a0 BREAKING CHANGES\n\n* **app:** one name\n\n### Features\n\n* x\n\n"
        "## [1.0.0-alpha.9](https://github.com/x/y) (2026-12-27)\n\n### Features\n\n"
        "* no BREAKING CHANGES here\n\n## 0.9.0 (2026-01-01)\n\n### BREAKING CHANGES\n"
    )
    assert _breaking_releases(notes) == {"1.0.0-alpha.10", "0.9.0"}


def test_the_app_and_the_integration_ask_for_the_same_home_assistant():
    # The app installs the integration, so it must not go where that cannot run.
    hacs = json.loads((REPO / "hacs.json").read_text(encoding="utf-8"))
    assert MANIFEST["homeassistant"] == hacs["homeassistant"]


def test_the_image_carries_the_integration_and_its_installer():
    script = (REPO / "scripts" / "stage_addon.sh").read_text(encoding="utf-8")
    assert 'cp -R "${src}/custom_components/the_cookie_jar"' in script
    assert "COPY rootfs/integration/ /usr/share/the-cookie-jar/integration/" in DOCKERFILE
    assert "COPY install_integration.py /usr/local/bin/install-integration" in DOCKERFILE
    assert "/usr/local/bin/install-integration" in RUN_SH.read_text(encoding="utf-8")


def test_the_ports_are_for_uploads_and_radios_and_none_is_published():
    # The UI is ingress only. These two exist so that somebody can give them a
    # host port; until they do, nothing outside the host reaches them.
    assert MANIFEST["ports"] == {"8443/tcp": None, "8444/tcp": None}
    assert set(MANIFEST["ports_description"]) == set(MANIFEST["ports"])


def test_the_receiver_is_off_by_default_and_has_no_plain_http_option():
    assert MANIFEST["options"]["receiver_enabled"] is False
    assert MANIFEST["schema"]["receiver_enabled"] == "bool"
    # Nobody has to have a certificate: the app makes one.
    assert MANIFEST["schema"]["receiver_certificate"] == "list(auto|own|ssl)"
    assert MANIFEST["options"]["receiver_certificate"] == "auto"
    for name in ("receiver_tls_cert", "receiver_tls_key"):
        # Under the read-only /ssl share, like every other certificate.
        assert MANIFEST["schema"][name] == "match(^/ssl/.+$)"
        assert MANIFEST["options"][name].startswith("/ssl/")
    assert MANIFEST["schema"]["receiver_retention_days"] == "int(1,365)"
    assert MANIFEST["schema"]["receiver_remember_devices_days"] == "int(0,3650)"
    assert MANIFEST["options"]["receiver_remember_devices_days"] == 0
    assert MANIFEST["options"]["receiver_trusted_proxies"] == []
    receiver_options = {name for name in MANIFEST["schema"] if name.startswith("receiver_")}
    assert receiver_options == {
        "receiver_enabled",
        "receiver_certificate",
        "receiver_tls_cert",
        "receiver_tls_key",
        "receiver_retention_days",
        "receiver_remember_devices_days",
        "receiver_trusted_proxies",
        "receiver_first_seen_events",
        "receiver_home_assistant_details",
    }
    # Opt-in: once published, events sit in Home Assistant's recorder,
    # outside the receiver's retention (decided 2026-12-15).
    for option in ("receiver_first_seen_events", "receiver_home_assistant_details"):
        assert MANIFEST["options"][option] is False
        assert MANIFEST["schema"][option] == "bool"
    translated = yaml.safe_load((ADDON / "translations" / "en.yaml").read_text(encoding="utf-8"))
    assert set(MANIFEST["schema"]) <= set(translated["configuration"])


def test_every_default_option_is_validated_by_the_schema():
    assert set(MANIFEST["options"]) <= set(MANIFEST["schema"])
    required = {k for k, v in MANIFEST["schema"].items() if not str(v).endswith("?")}
    assert required == set(MANIFEST["options"])


def test_secrets_are_masked_optional_and_have_no_default():
    for name in SECRET_OPTIONS:
        assert MANIFEST["schema"][name] == "password?"
        assert name not in MANIFEST["options"]


# -- launcher -----------------------------------------------------------------


@pytest.fixture
def launch(tmp_path, monkeypatch):
    """Run addon/run.sh against a temporary /data with a stand-in for python3.

    The stand-in records the argv and environment the bridge would be started
    with. Returns ``run(options) -> (completed_process, started | None)``.
    """
    for tool in ("bash", "jq"):
        assert shutil.which(tool), f"{tool} is required to test addon/run.sh"

    data = tmp_path / "data"
    data.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "started.json"
    stub = bin_dir / "python3"
    stub.write_text(
        "#!/bin/sh\n"
        'jq -n --arg argv "$*" --arg key "${MAC_HASH_KEY-}" --arg pw "${MQTT_PASSWORD-}" \\\n'
        "  '{argv: $argv, MAC_HASH_KEY: $key, MQTT_PASSWORD: $pw}' > \"$RECORD\"\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    # A stand-in for the integration's installer: notes how it was called.
    installer = tmp_path / "install-integration"
    called = tmp_path / "installer-called"
    installer.write_text(f'#!/bin/sh\n{{ echo "$*"; env; }} >"{called}"\n', encoding="utf-8")
    installer.chmod(0o755)

    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "COOKIE_JAR_DATA_DIR": str(data),
        "COOKIE_JAR_INSTALLER": str(installer),
        "SUPERVISOR_TOKEN": "the-supervisors-token",
        "RECORD": str(record),
    }
    # The loader reads these from the environment too; keep the host's out.
    for name in ("MAC_HASH_KEY", "MQTT_PASSWORD", "TRANSPORT", "NODE_ID", "MQTT_HOST"):
        monkeypatch.delenv(name, raising=False)

    def run(options: dict | None):
        if options is not None:
            (data / "options.json").write_text(json.dumps(options), encoding="utf-8")
        record.unlink(missing_ok=True)
        proc = subprocess.run(
            ["bash", str(RUN_SH)], env=env, capture_output=True, text=True, timeout=30, check=False
        )
        started = json.loads(record.read_text(encoding="utf-8")) if record.exists() else None
        return proc, started

    run.data = data
    run.installer = installer
    run.called = called
    return run


def _options(**overrides) -> dict:
    return {**MANIFEST["options"], **overrides}


def _load(launch, started, monkeypatch):
    """Load the rendered file the way the bridge will: file + secret env."""
    for name in ("MAC_HASH_KEY", "MQTT_PASSWORD"):
        if started[name]:
            monkeypatch.setenv(name, started[name])
    return load(str(launch.data / "bridge.toml"))


def test_default_options_start_the_bridge_with_a_valid_configuration(launch, monkeypatch):
    proc, started = launch(_options())
    assert proc.returncode == 0, proc.stderr
    assert started["argv"] == f"-m biscuit_bridge --config {launch.data / 'bridge.toml'}"

    cfg = _load(launch, started, monkeypatch)
    assert cfg.node.node_id == "node-01"
    # No profile is chosen for the operator: a new install asks.
    assert cfg.mqtt.connection == "ask" and cfg.mqtt.service_provider is None
    assert cfg.mqtt.host == "core-mosquitto"
    assert cfg.mqtt.port == 8883
    assert cfg.mqtt.tls is True
    assert cfg.mqtt.ca_cert == "/ssl/mqtt-ca.crt"
    assert cfg.mqtt.client_cert is None and cfg.mqtt.client_key is None
    assert cfg.privacy.mac_mode is MacMode.HASHED
    assert cfg.attacks.enabled is False
    assert cfg.legal.region == "international"
    assert cfg.legal.require_acceptance is True
    # State must live on the persistent volume, not in the container layer.
    assert cfg.attacks.audit_log == str(launch.data / "biscuit-audit.log")
    assert cfg.legal.acceptance_log == str(launch.data / "biscuit-acceptance.jsonl")
    assert cfg.webui.port == MANIFEST.get("ingress_port", 8099)


def test_the_app_starts_with_the_host_and_offers_its_sidebar_entry_once(launch, monkeypatch):
    # "Install and go": nothing to switch on after an install or a reboot.
    # ``manual_only`` or ``manual`` would leave the app stopped after one. The
    # default is what is wanted, and the app linter wants a default left out.
    assert "boot" not in MANIFEST
    assert MANIFEST["ingress"] is True
    # The entry is for administrators, as every request behind it is.
    assert MANIFEST.get("panel_admin", True) is True
    proc, started = launch(_options())
    assert proc.returncode == 0, proc.stderr
    marker = _load(launch, started, monkeypatch).homeassistant.sidebar_marker
    # On the persistent volume: an update must not switch the entry on again.
    assert marker == str(launch.data / "sidebar-entry-added")
    assert not Path(marker).exists()  # the bridge makes it, not the launcher


def test_the_integration_is_looked_after_as_chosen_before_the_bridge_starts(launch, monkeypatch):
    assert MANIFEST["options"]["integration"] == "install"
    assert MANIFEST["schema"]["integration"] == "list(install|leave|remove)"
    saved_before_the_option = _options()
    del saved_before_the_option["integration"]
    for options, choice in (
        (_options(), "install"),
        (saved_before_the_option, "install"),
        (_options(integration="leave"), "leave"),
        (_options(integration="remove"), "remove"),
    ):
        proc, started = launch(options)
        assert proc.returncode == 0, proc.stderr
        assert launch.called.read_text().splitlines()[0] == choice
        homeassistant = _load(launch, started, monkeypatch).homeassistant
        assert homeassistant.integration_status == "/run/the-cookie-jar/integration.json"
        # On the persistent volume: what was reported once is not reported again.
        assert homeassistant.changed_marker == str(launch.data / "changed-copies-reported")


def test_the_installer_is_given_nothing_of_the_apps(launch):
    launch(_options(mqtt_password="hunter2-very-secret"))
    names = {
        line.split("=", 1)[0] for line in launch.called.read_text().splitlines()[1:] if "=" in line
    }
    # What a shell sets by itself, and HOME.
    assert names <= {"HOME", "PWD", "OLDPWD", "SHLVL", "_", "PATH"}
    assert "secret" not in launch.called.read_text()


def test_the_installer_is_not_waited_for_for_ever():
    # A disk that does not answer must not keep the app from starting.
    assert re.search(
        r'^ +timeout -k \d+ \d+ env -i HOME=/ "\$\{installer\}"', RUN_SH.read_text(), re.M
    )


@pytest.mark.parametrize("trouble", ["fails", "is missing"])
def test_the_app_starts_when_the_installer(launch, trouble):
    if trouble == "fails":
        launch.installer.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    else:
        launch.installer.unlink()
    proc, started = launch(_options())
    assert proc.returncode == 0 and started
    assert "the integration was not looked after" in proc.stderr


def test_capturing_is_off_unless_switched_on(launch, monkeypatch):
    assert MANIFEST["options"]["capture_enabled"] is False
    assert MANIFEST["schema"]["capture_enabled"] == "bool"
    saved_before_the_option = _options()
    del saved_before_the_option["capture_enabled"]
    for options, expected in (
        (_options(), False),
        (saved_before_the_option, False),
        (_options(capture_enabled="true"), False),
        (_options(capture_enabled=True), True),
    ):
        proc, started = launch(options)
        assert proc.returncode == 0, proc.stderr
        assert _load(launch, started, monkeypatch).capture.enabled is expected


def test_the_app_is_given_the_ports_of_the_boards_and_no_other(launch, monkeypatch):
    assert MANIFEST["options"]["board_ports"] == []
    assert MANIFEST["schema"]["board_ports"] == ["device(subsystem=tty)"]
    # Each of these would open every device of its kind.
    assert not {"uart", "usb", "devices", "full_access", "privileged"} & set(MANIFEST)
    before = _options()
    del before["board_ports"]
    port = "/dev/serial/by-id/usb-Example_0001-if00"
    for options, expected in ((before, ()), (_options(board_ports=[port]), (port,))):
        proc, started = launch(options)
        assert proc.returncode == 0, proc.stderr
        boards = _load(launch, started, monkeypatch).boards
        assert boards.ports == expected
        assert boards.registry == str(launch.data / "devices.json")
    for wrong in ("/dev/ttyACM0", [1], {"a": 1}):
        assert launch(_options(board_ports=wrong))[0].returncode != 0


def test_the_ui_accepts_the_ingress_gateway_and_nobody_else(launch, monkeypatch):
    # The container is on a network shared with every other app on the host,
    # and the UI has no login of its own: ingress is the only client.
    proc, started = launch(_options())
    assert proc.returncode == 0, proc.stderr
    cfg = _load(launch, started, monkeypatch)
    assert cfg.webui.enabled is True
    assert cfg.webui.host == "0.0.0.0"
    assert cfg.webui.allowed_peers == (ipaddress.ip_network(f"{INGRESS_GATEWAY}/32"),)
    assert INGRESS_GATEWAY == "172.30.32.2"
    assert peer_allowed(INGRESS_GATEWAY, cfg.webui.allowed_peers)
    for stranger in ("172.30.32.1", "172.30.32.3", "172.30.33.1", "127.0.0.1", "::1"):
        assert not peer_allowed(stranger, cfg.webui.allowed_peers), stranger


def test_no_option_widens_who_may_reach_the_ui():
    # The allow-list is a property of the platform, not a setting.
    assert not [name for name in MANIFEST["schema"] if "peer" in name or "webui" in name]


def test_a_hash_key_is_generated_once_and_kept_private(launch):
    _, first = launch(_options())
    key_file = launch.data / "mac_hash.key"
    assert re.fullmatch(r"[0-9a-f]{64}", first["MAC_HASH_KEY"])
    assert key_file.read_text(encoding="utf-8") == first["MAC_HASH_KEY"]
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert stat.S_IMODE((launch.data / "bridge.toml").stat().st_mode) == 0o600

    _, second = launch(_options())
    assert second["MAC_HASH_KEY"] == first["MAC_HASH_KEY"]


def test_an_operator_supplied_hash_key_wins_and_nothing_is_generated(launch):
    _, started = launch(_options(mac_hash_key="fleet-wide-shared-key-0123456789"))
    assert started["MAC_HASH_KEY"] == "fleet-wide-shared-key-0123456789"
    assert not (launch.data / "mac_hash.key").exists()


@pytest.mark.parametrize("mode", ["raw", "truncated"])
def test_no_hash_key_is_created_when_hashing_is_off(launch, mode):
    proc, started = launch(_options(mac_mode=mode))
    assert proc.returncode == 0, proc.stderr
    assert started["MAC_HASH_KEY"] == ""
    assert not (launch.data / "mac_hash.key").exists()


def test_secrets_reach_the_process_but_not_the_file_or_the_log(launch):
    proc, started = launch(_options(mqtt_password="correct horse battery staple"))
    assert started["MQTT_PASSWORD"] == "correct horse battery staple"
    rendered = (launch.data / "bridge.toml").read_text(encoding="utf-8")
    for secret in (started["MQTT_PASSWORD"], started["MAC_HASH_KEY"]):
        assert secret not in rendered
        assert secret not in proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("option", "region"), [("GB", "uk_eu"), ("en-US", "us"), ("zz", "international")]
)
def test_legal_region_option_selects_the_terms_variant(launch, monkeypatch, option, region):
    _, started = launch(_options(legal_region=option))
    assert _load(launch, started, monkeypatch).legal.region == region


def test_mutual_tls_paths_are_passed_through(launch, monkeypatch):
    _, started = launch(
        _options(mqtt_client_cert="/ssl/node-01.crt", mqtt_client_key="/ssl/node-01.key")
    )
    cfg = _load(launch, started, monkeypatch)
    assert cfg.mqtt.client_cert == "/ssl/node-01.crt"
    assert cfg.mqtt.client_key == "/ssl/node-01.key"


@pytest.mark.parametrize("profile", ["ask", "homeassistant", "tls"])
def test_the_connection_profile_is_passed_on_as_chosen(launch, monkeypatch, profile):
    _, started = launch(_options(mqtt_connection=profile))
    cfg = _load(launch, started, monkeypatch)
    assert cfg.mqtt.connection == profile
    # Whatever the profile, the rendered file never says "no TLS": plain MQTT
    # is derived by the bridge from the Supervisor's entry, never configured.
    assert cfg.mqtt.tls is True


def test_an_install_made_before_the_profile_option_existed_asks(launch, monkeypatch):
    # An upgrade leaves options.json without the new key. That must read as
    # "nothing chosen", never as a profile picked on the operator's behalf.
    options = _options()
    del options["mqtt_connection"]
    proc, started = launch(options)
    assert proc.returncode == 0, proc.stderr
    assert _load(launch, started, monkeypatch).mqtt.connection == "ask"


def test_another_broker_app_is_accepted_only_when_named(launch, monkeypatch):
    _, started = launch(_options(mqtt_service_provider="a0d7b954_emqx"))
    assert _load(launch, started, monkeypatch).mqtt.service_provider == "a0d7b954_emqx"
    _, started = launch(_options(mqtt_service_provider=""))
    assert _load(launch, started, monkeypatch).mqtt.service_provider is None


def test_a_profile_the_bridge_does_not_know_stops_at_its_loader(launch, monkeypatch):
    # The Supervisor's schema refuses this first. If it ever did not, the
    # bridge must not start on a profile it would have to guess at.
    _, started = launch(_options(mqtt_connection="plain"))
    with pytest.raises(ValueError, match=r"mqtt\.connection must be one of"):
        _load(launch, started, monkeypatch)


def test_plain_mqtt_is_off_unless_the_operator_switches_it_on(launch, monkeypatch):
    _, started = launch(_options())
    assert _load(launch, started, monkeypatch).mqtt.tls is True
    _, started = launch(_options(mqtt_plain_text=False))
    assert _load(launch, started, monkeypatch).mqtt.tls is True
    _, started = launch(_options(mqtt_connection="tls", mqtt_plain_text=True))
    cfg = _load(launch, started, monkeypatch)
    assert cfg.mqtt.tls is False and cfg.mqtt.connection == "tls"


def test_the_manifest_offers_three_profiles_and_one_hidden_plain_switch():
    assert MANIFEST["options"]["mqtt_connection"] == "ask"
    assert MANIFEST["schema"]["mqtt_connection"] == "list(ask|homeassistant|tls)"
    assert MANIFEST["schema"]["mqtt_service_provider"].endswith("?")  # optional, no default
    assert "mqtt_service_provider" not in MANIFEST["options"]
    # Reading the announced broker needs the service declared; "want" because
    # a node whose broker is elsewhere does not need this host to have one.
    assert MANIFEST["services"] == ["mqtt:want"]
    # No switch for verification. The one switch for TLS is the owner's
    # recorded opt-in (ADR-0014 decision 4): optional, with no default, so it
    # sits under "Show unused optional configuration options" and is off
    # unless an operator sets it.
    assert MANIFEST["schema"]["mqtt_plain_text"] == "bool?"
    assert "mqtt_plain_text" not in MANIFEST["options"]
    broker_options = {name for name in MANIFEST["schema"] if name.startswith("mqtt_")}
    assert broker_options == {
        "mqtt_connection",
        "mqtt_service_provider",
        "mqtt_plain_text",
        "mqtt_host",
        "mqtt_port",
        "mqtt_username",
        "mqtt_password",
        "mqtt_ca_cert",
        "mqtt_client_cert",
        "mqtt_client_key",
    }


def test_the_bridge_is_told_it_runs_as_the_app(launch, monkeypatch):
    # Set-up findings name the app's options (mqtt_ca_cert) and the /ssl
    # folder only when the bridge knows it was started by this launcher.
    _, started = launch(_options())
    assert _load(launch, started, monkeypatch).addon is True


@pytest.mark.parametrize(
    "overrides",
    [
        {},  # the default CA path, with nothing there: the first install
        {"mqtt_ca_cert": "/ssl"},
        {"mqtt_client_cert": "/ssl/node-01.crt"},
        {"mqtt_client_key": "/ssl/node-01.key"},
        {"mqtt_client_cert": "/ssl/not-there.crt", "mqtt_client_key": "/ssl/not-there.key"},
    ],
)
def test_the_launcher_leaves_the_broker_certificates_to_the_bridge(launch, monkeypatch, overrides):
    # None of these files exists here. A certificate the bridge cannot use stops
    # the broker connection and is reported as a set-up finding with the
    # interface up (tests/test_startup_errors.py); a launcher that exits
    # instead leaves the operator with a log line and no interface.
    proc, started = launch(_options(**overrides))
    assert proc.returncode == 0, proc.stderr
    assert started is not None, "the bridge must be started"
    assert "error" not in proc.stderr
    cfg = _load(launch, started, monkeypatch)
    assert cfg.mqtt.tls is True
    assert cfg.mqtt.ca_cert == overrides.get("mqtt_ca_cert", "/ssl/mqtt-ca.crt")
    assert cfg.mqtt.client_cert == overrides.get("mqtt_client_cert")
    assert cfg.mqtt.client_key == overrides.get("mqtt_client_key")


@pytest.mark.parametrize(
    "hostile",
    [
        'x"\n[attacks]\nenabled = true\n#',
        'x"""\n[mqtt]\ntls = false\n',
        "back\\slash \\u0041 and 'quotes'",
        "tab\tand\x00nul and\x7fdel",
    ],
)
def test_an_option_value_cannot_break_out_of_its_key(launch, monkeypatch, hostile):
    proc, started = launch(_options(name=hostile))
    assert proc.returncode == 0, proc.stderr
    cfg = _load(launch, started, monkeypatch)
    assert cfg.node.name == hostile
    assert cfg.attacks.enabled is False
    assert cfg.mqtt.tls is True


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("min_rssi", "-95; rm -rf /"),
        ("min_rssi", -95.5),
        ("mqtt_port", "8883"),
        ("attacks_enabled", "true"),
        ("drop_randomised", 1),
        ("node_id", 7),
        ("ble_discover_interval", None),
    ],
)
def test_a_value_of_the_wrong_type_stops_the_start(launch, option, value):
    proc, started = launch(_options(**{option: value}))
    assert proc.returncode != 0
    assert started is None, "the bridge must not be started on a bad option"
    assert not (launch.data / "bridge.toml").exists()
    assert list(launch.data.glob("bridge.toml.*")) == []  # no temp file left behind


def test_a_bad_option_does_not_replace_a_good_configuration(launch):
    launch(_options())
    good = (launch.data / "bridge.toml").read_bytes()
    proc, started = launch(_options(mqtt_port="not-a-port"))
    assert proc.returncode != 0 and started is None
    assert (launch.data / "bridge.toml").read_bytes() == good


def test_a_lost_link_is_restored_unless_that_is_switched_off(launch, monkeypatch):
    assert MANIFEST["options"]["ble_auto_reconnect"] is True
    saved_before_the_option = _options()
    del saved_before_the_option["ble_auto_reconnect"]
    for options, expected in (
        (saved_before_the_option, True),
        (_options(), True),
        (_options(ble_auto_reconnect=False), False),
    ):
        proc, started = launch(options)
        assert proc.returncode == 0, proc.stderr
        ble = _load(launch, started, monkeypatch).ble
        assert ble.auto_reconnect is expected
        assert ble.link_state == str(launch.data / "link.json")


def test_missing_options_file_is_an_error(launch):
    proc, started = launch(None)
    assert proc.returncode == 1
    assert started is None
    assert "options.json" in proc.stderr


def test_the_admin_ui_is_told_where_the_receiver_is_only_when_it_runs(launch, monkeypatch):
    proc, started = launch(_options())
    assert proc.returncode == 0, proc.stderr
    receiver = _load(launch, started, monkeypatch).receiver
    assert receiver.admin_socket is None
    # What it had announced to Home Assistant is taken back while it is off.
    assert receiver.announced.endswith("/senders-announced.json")

    proc, started = launch(_options(receiver_enabled=True))
    assert proc.returncode == 0, proc.stderr
    receiver = _load(launch, started, monkeypatch).receiver
    assert receiver.admin_socket == RECEIVER_SOCKET
    assert receiver.keeping.endswith("/keeping.json")
    assert receiver.announced.endswith("/senders-announced.json")


def test_the_radio_is_offered_and_answers_only_when_it_is_on(launch, monkeypatch):
    stick = "/sys/devices/pci0000:00/0000:00:14.0/usb1/1-1/1-1.4"
    before = {k: v for k, v in _options().items() if not k.startswith("radio_")}
    for options, socket, chosen in (
        (before, "", ""),
        (_options(), "", ""),
        (_options(radio_stick=stick), "", stick),
        (_options(radio_enabled=True), "/srv/radio/run/api/web.sock", ""),
        (_options(radio_enabled=True, radio_stick=stick), "/srv/radio/run/api/web.sock", stick),
        (_options(radio_enabled="true"), "", ""),
    ):
        proc, started = launch(options)
        assert proc.returncode == 0, proc.stderr
        radio = _load(launch, started, monkeypatch).radio
        assert radio.offered is True
        assert (radio.socket, radio.stick) == (socket, chosen)
        assert radio.pages == "/app/radio_console"
        assert radio.remembered == str(launch.data / "radio-stick")


def test_the_bridge_waits_for_gateways_only_when_the_radio_lets_machines_in(launch, monkeypatch):
    for radio, machines, socket in (
        (None, None, ""),
        (False, True, ""),
        (True, False, ""),
        (True, "true", ""),
        (True, True, "/srv/radio/run/serial/bridge.sock"),
    ):
        options = _options(radio_enabled=radio, radio_machines=machines)
        proc, started = launch(options)
        assert proc.returncode == 0, proc.stderr
        assert _load(launch, started, monkeypatch).boards.gateways == socket


def test_the_app_shows_the_biscuits_home_assistant_reaches(launch, monkeypatch):
    """ADR-0016: the launcher turns it on, the manifest grants the Core API."""
    proc, started = launch(_options())
    assert proc.returncode == 0, proc.stderr
    assert _load(launch, started, monkeypatch).homeassistant.devices is True
    manifest = yaml.safe_load((ADDON / "config.yaml").read_text(encoding="utf-8"))
    assert manifest["homeassistant_api"] is True
    # Neither way to the Supervisor and to Home Assistant is switched off. The app
    # linter allows no default to be repeated, so what is not there counts as on.
    assert manifest.get("supervisor_api_tcp", True) is True
    assert manifest.get("homeassistant_api_proxy", True) is True
    # Core API access only: no Supervisor API role is asked for.
    assert "hassio_api" not in manifest
    assert "hassio_role" not in manifest


def test_the_map_fetches_no_tiles_unless_a_server_is_named(launch, monkeypatch):
    proc, started = launch(_options())
    assert proc.returncode == 0, proc.stderr
    assert _load(launch, started, monkeypatch).webui.map.tiles is None
    assert "map_tile_url" not in MANIFEST["options"]

    proc, started = launch(
        _options(
            map_tile_url="https://tiles.example.org/{z}/{x}/{y}.png",
            map_tile_attribution="© Example contributors",
        )
    )
    assert proc.returncode == 0, proc.stderr
    tiles = _load(launch, started, monkeypatch).webui.map.tiles
    assert tiles is not None
    assert tiles.origin == "https://tiles.example.org"
    assert tiles.attribution == "© Example contributors"


def test_a_refused_tile_server_does_not_stop_the_app(launch, monkeypatch):
    # The Supervisor's pattern lets this through (it is http://...); the bridge
    # refuses plain HTTP to a name and says why on the map, without stopping.
    proc, started = launch(_options(map_tile_url="http://tiles.example.org/{z}/{x}/{y}.png"))
    assert proc.returncode == 0, proc.stderr
    settings = _load(launch, started, monkeypatch).webui.map
    assert settings.tiles is None
    assert settings.refused == "tile_url_plain_http"


def test_a_tile_option_cannot_break_out_of_its_key(launch, monkeypatch):
    hostile = 'https://t.example/{z}/{x}/{y}"\n[attacks]\nenabled = true\n#'
    proc, started = launch(_options(map_tile_url=hostile, map_tile_attribution='a"\nb'))
    assert proc.returncode == 0, proc.stderr
    cfg = _load(launch, started, monkeypatch)
    assert cfg.attacks.enabled is False
    assert cfg.webui.map.tiles is None
    assert cfg.webui.map.refused is not None


# -- the receiver's launcher --------------------------------------------------

RECEIVER_SOCKET = "/run/wardrive-receiver/admin.sock"


@pytest.fixture
def receiver(tmp_path):
    """Run addon/receiver.sh against a temporary /data with a stand-in receiver.

    Returns ``run(options) -> (completed_process, started | None)``, where
    ``started`` holds the arguments, the working directory and the environment
    the receiver would get.
    ``run.cert`` and ``run.key`` are files that exist, for the TLS options.
    """
    for tool in ("bash", "jq", "openssl"):
        assert shutil.which(tool), f"{tool} is required to test addon/receiver.sh"

    data = tmp_path / "data"
    data.mkdir()
    record = tmp_path / "started.json"
    stub = tmp_path / "wardrive-receiver"
    stub.write_text(
        f"#!{sys.executable} -I\n"
        "import json, os, sys\n"
        "started = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'env': dict(os.environ)}\n"
        f"open({str(record)!r}, 'w', encoding='utf-8').write(json.dumps(started))\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    cert, key = tmp_path / "fullchain.pem", tmp_path / "privkey.pem"
    cert.write_text("certificate\n", encoding="utf-8")
    key.write_text("key\n", encoding="utf-8")
    env = {
        "PATH": os.environ["PATH"],
        "COOKIE_JAR_DATA_DIR": str(data),
        "COOKIE_JAR_RECEIVER": str(stub),
        "COOKIE_JAR_RECEIVER_STOPPED": str(tmp_path / "run" / "stopped"),
        "TZ": "Europe/London",
        # What the container has and the receiver must not get.
        "SUPERVISOR_TOKEN": "supervisor-token",
        "HASSIO_TOKEN": "supervisor-token",
        "PYTHONPATH": str(tmp_path),
    }

    def run(options: dict | None):
        if options is not None:
            (data / "options.json").write_text(json.dumps(options), encoding="utf-8")
        record.unlink(missing_ok=True)
        proc = subprocess.run(
            ["bash", str(RECEIVER_SH)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        started = json.loads(record.read_text(encoding="utf-8")) if record.exists() else None
        return proc, started

    run.data, run.cert, run.key = data, cert, key
    run.stopped = tmp_path / "run" / "stopped"
    return run


def _receiver_options(receiver, **overrides) -> dict:
    """The manifest's defaults, switched on, with certificate files that exist."""
    switched_on = {
        "receiver_enabled": True,
        "receiver_tls_cert": str(receiver.cert),
        "receiver_tls_key": str(receiver.key),
    }
    return _options(**{**switched_on, **overrides})


def test_the_receiver_does_not_start_by_default(receiver):
    proc, started = receiver(_options())
    assert proc.returncode == 0  # the finish script reads 0 as "do not restart"
    assert started is None
    assert not (receiver.data / "receiver.toml").exists()
    assert not (receiver.data / "receiver").exists()
    assert "receiver_enabled" in proc.stderr


@pytest.mark.parametrize("value", ["true", "yes", 1, None, [True]])
def test_only_a_real_true_turns_the_receiver_on(receiver, value):
    proc, started = receiver(_receiver_options(receiver, receiver_enabled=value))
    assert (proc.returncode, started) == (0, None)


def test_an_enabled_receiver_starts_with_a_configuration_its_loader_accepts(receiver):
    proc, started = receiver(
        _receiver_options(
            receiver,
            receiver_retention_days=30,
            receiver_remember_devices_days=400,
            receiver_trusted_proxies=["192.0.2.10", "10.0.0.0/8"],
        )
    )
    assert proc.returncode == 0, proc.stderr
    rendered = receiver.data / "receiver.toml"
    assert started["argv"] == ["serve", "--config", str(rendered)]
    # s6 starts a service in its own service directory.
    assert started["cwd"] == "/"
    assert stat.S_IMODE(rendered.stat().st_mode) == 0o600

    cfg = receiver_settings.load(rendered)
    assert str(cfg.ingest.host) == "0.0.0.0"
    assert f"{cfg.ingest.port}/tcp" == next(iter(MANIFEST["ports"]))
    assert (cfg.ingest.tls_cert, cfg.ingest.tls_key) == (receiver.cert, receiver.key)
    assert cfg.ingest.require_https is True
    assert [str(network) for network in cfg.ingest.trusted_proxies] == [
        "192.0.2.10/32",
        "10.0.0.0/8",
    ]
    # State on the persistent volume, in its own directory.
    assert cfg.storage.data_dir == receiver.data / "receiver"
    assert cfg.storage.retention_days == 30
    assert cfg.storage.remember_devices_days == 400
    # Where run.sh tells the admin UI to look.
    assert str(cfg.admin.socket) == RECEIVER_SOCKET


def test_the_receiver_is_given_no_environment_but_a_home_and_the_time_zone(receiver):
    # Above all not the Supervisor's token: it opens the app's and Home
    # Assistant's programming interfaces, and this is the part that reads files
    # from the network.
    proc, started = receiver(_receiver_options(receiver))
    assert proc.returncode == 0, proc.stderr
    given = {name: value for name, value in started["env"].items() if name != "LC_CTYPE"}
    assert given == {"HOME": "/", "TZ": "Europe/London"}


def test_the_receivers_program_is_the_package_and_nothing_the_caller_names(tmp_path):
    source = START_RECEIVER.read_text(encoding="utf-8")
    # By its path, for apparmor.txt, and isolated: no PYTHON* variable and no
    # module from the current directory.
    assert source.startswith("#!/usr/local/bin/python3 -I\n")
    assert 'sys.path.append("/app")' in source

    # Run against the repository's copy of the package.
    here = tmp_path / "wardrive-receiver"
    here.write_text(source.replace('"/app"', repr(str(REPO / "receiver"))), encoding="utf-8")
    missing = tmp_path / "missing.toml"
    asked = subprocess.run(
        [sys.executable, "-I", str(here), "serve", "--config", str(missing)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (asked.returncode, asked.stdout) == (2, "")
    assert asked.stderr == f"error: configuration file not found: {missing}\n"


#: The options that publish something of single things, and the settings that they become.
_EVENTS = {
    "first_seen_events": "first_seen",
    "home_assistant_details": "home_assistant_details",
}


@pytest.mark.parametrize(
    ("options", "expected"),
    [({}, set()), *(({f"receiver_{one}": True}, {one}) for one in _EVENTS)],
)
def test_events_are_rendered_off_unless_switched_on(receiver, options, expected):
    proc, started = receiver(_receiver_options(receiver, **options))
    assert proc.returncode == 0 and started is not None, proc.stderr
    cfg = receiver_settings.load(receiver.data / "receiver.toml")
    is_on = {one for one, name in _EVENTS.items() if getattr(cfg.events, name)}
    assert is_on == expected
    assert cfg.events.max_per_upload == 20


def test_an_options_file_from_before_the_events_renders_them_off(receiver):
    options = _receiver_options(receiver)
    for one in _EVENTS:
        del options[f"receiver_{one}"]
    proc, started = receiver(options)
    assert proc.returncode == 0 and started is not None, proc.stderr
    events = receiver_settings.load(receiver.data / "receiver.toml").events
    assert not any(getattr(events, name) for name in _EVENTS.values())


def test_the_two_launchers_agree_on_the_admin_socket():
    for script in (RUN_SH, RECEIVER_SH):
        assert f'"{RECEIVER_SOCKET}"' in script.read_text(encoding="utf-8"), script.name


def test_tls_cannot_be_turned_off_from_the_options(receiver):
    # Whatever is in options.json, the rendered file requires HTTPS and names a
    # certificate: there is no key an operator, or a hostile value, can set.
    options = _receiver_options(receiver, require_https=False, receiver_require_https=False)
    proc, _ = receiver(options)
    assert proc.returncode == 0, proc.stderr
    ingest = tomllib.loads((receiver.data / "receiver.toml").read_text(encoding="utf-8"))["ingest"]
    assert ingest["require_https"] is True
    assert ingest["tls_cert"] and ingest["tls_key"]


def _ingest(receiver) -> dict:
    return tomllib.loads((receiver.data / "receiver.toml").read_text(encoding="utf-8"))["ingest"]


NOT_THERE = {"receiver_tls_cert": "/ssl/not-there.pem", "receiver_tls_key": "/ssl/nor-this.pem"}


@pytest.mark.parametrize("missing", [["receiver_tls_cert"], ["receiver_tls_key"], list(NOT_THERE)])
def test_without_a_certificate_the_app_makes_its_own_and_keeps_it(receiver, missing):
    proc, started = receiver(_receiver_options(receiver, **{n: NOT_THERE[n] for n in missing}))
    assert proc.returncode == 0 and started is not None, proc.stderr
    own = receiver.data / "receiver" / "tls"
    ingest = _ingest(receiver)
    assert (ingest["tls_cert"], ingest["tls_key"]) == (
        str(own / "certificate.pem"),
        str(own / "key.pem"),
    )
    assert (ingest["certificate"], ingest["require_https"]) == ("own", True)
    assert stat.S_IMODE((own / "key.pem").stat().st_mode) == 0o400
    assert stat.S_IMODE(own.stat().st_mode) == 0o700
    assert not receiver.stopped.exists()
    # The receiver can load it, and what a sender is told is the same by openssl's reckoning.
    receiver_server.build_tls_context(own / "certificate.pem", own / "key.pem")
    shown = receiver_certificate.describe(own / "certificate.pem", "own")
    look = "openssl x509 -noout -fingerprint -sha256 -ext subjectAltName -in certificate.pem"
    text = subprocess.run(
        look.split(),
        cwd=own,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert shown["sha256"].upper() in text.replace(":", "")
    assert "DNS:the-cookie-jar.internal" in text and "DNS:homeassistant.local" in text

    # Senders know this one, so it stays, also when files appear under /ssl later on.
    before = (own / "certificate.pem").read_bytes()
    proc, _ = receiver(_receiver_options(receiver))
    assert proc.returncode == 0, proc.stderr
    assert (own / "certificate.pem").read_bytes() == before
    assert _ingest(receiver)["certificate"] == "own"


def test_a_certificate_that_is_there_at_the_first_start_is_the_one_from_then_on(receiver):
    options = _receiver_options(receiver)
    del options["receiver_certificate"]  # as an older release left them
    proc, _ = receiver(options)
    assert proc.returncode == 0, proc.stderr
    assert _ingest(receiver)["certificate"] == "ssl"
    assert not (receiver.data / "receiver" / "tls").exists()

    # It goes away: the app's pages stay, and the page can say which one is used meanwhile.
    receiver.key.unlink()
    proc, started = receiver(options)
    assert proc.returncode == 0 and started is not None
    assert _ingest(receiver)["certificate"] == "ssl_missing"
    assert "warning" in proc.stderr and str(receiver.key) in proc.stderr

    receiver.key.write_text("key\n", encoding="utf-8")
    proc, _ = receiver(options)
    ingest = _ingest(receiver)
    assert (ingest["certificate"], ingest["tls_cert"]) == ("ssl", str(receiver.cert))


def test_the_operators_choice_of_a_certificate_goes_before_what_was_settled(receiver):
    receiver(_receiver_options(receiver))
    proc, _ = receiver(_receiver_options(receiver, receiver_certificate="own"))
    assert proc.returncode == 0 and _ingest(receiver)["certificate"] == "own"
    proc, _ = receiver(_receiver_options(receiver, receiver_certificate="ssl"))
    assert proc.returncode == 0 and _ingest(receiver)["certificate"] == "ssl"


@pytest.mark.parametrize("missing", ["receiver_tls_cert", "receiver_tls_key"])
def test_who_insists_on_a_file_that_is_not_there_is_told_which(receiver, missing):
    proc, started = receiver(
        _receiver_options(receiver, receiver_certificate="ssl", **{missing: NOT_THERE[missing]})
    )
    assert proc.returncode == 2 and started is None  # the finish script does not restart
    assert NOT_THERE[missing] in proc.stderr
    code, text = receiver.stopped.read_text(encoding="utf-8").splitlines()
    assert code == "certificate_missing" and NOT_THERE[missing] in text
    # And it is no longer so once it is put right.
    proc, _ = receiver(_receiver_options(receiver))
    assert proc.returncode == 0 and not receiver.stopped.exists()


def test_a_certificate_that_was_made_by_half_is_made_again(receiver):
    options = _receiver_options(receiver, **NOT_THERE)
    receiver(options)
    own = receiver.data / "receiver" / "tls"
    (own / "certificate.pem").write_bytes(b"")
    proc, _ = receiver(options)
    assert proc.returncode == 0, proc.stderr
    receiver_server.build_tls_context(own / "certificate.pem", own / "key.pem")


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("receiver_retention_days", "14"),
        ("receiver_retention_days", 14.5),
        ("receiver_retention_days", None),
        ("receiver_remember_devices_days", "90"),
        ("receiver_trusted_proxies", "192.0.2.10"),
        ("receiver_trusted_proxies", [1]),
        ("receiver_tls_cert", 5),
        ("receiver_tls_cert", "relative/fullchain.pem"),
        ("receiver_tls_key", ""),
        ("receiver_first_seen_events", "true"),
        ("receiver_first_seen_events", 1),
        ("receiver_first_seen_events", None),
        ("receiver_home_assistant_details", "true"),
    ],
)
def test_a_receiver_option_of_the_wrong_type_stops_the_start(receiver, option, value):
    proc, started = receiver(_receiver_options(receiver))
    assert proc.returncode == 0, proc.stderr
    good = (receiver.data / "receiver.toml").read_bytes()

    proc, started = receiver(_receiver_options(receiver, **{option: value}))
    assert proc.returncode == 2
    assert started is None
    # A bad option never replaces a good configuration, and leaves no debris.
    assert (receiver.data / "receiver.toml").read_bytes() == good
    assert sorted(p.name for p in receiver.data.iterdir()) == [
        "options.json",
        "receiver",
        "receiver.toml",
    ]


@pytest.mark.parametrize(
    "hostile",
    [
        '/ssl/a"\nrequire_https = false\n#',
        "/ssl/a\x7f\\",
        '/ssl/"""\n[admin]\nsocket = "/tmp/x"\n',
    ],
)
def test_a_receiver_option_value_cannot_break_out_of_its_key(receiver, hostile):
    proc, started = receiver(
        _receiver_options(receiver, receiver_tls_cert=hostile, receiver_certificate="ssl")
    )
    # The file named does not exist, so the start is refused; what matters is
    # that the value stayed a value in what was rendered.
    assert proc.returncode == 2 and started is None, proc.stderr
    rendered = tomllib.loads((receiver.data / "receiver.toml").read_text(encoding="utf-8"))
    assert rendered["ingest"]["tls_cert"] == hostile
    assert rendered["ingest"]["require_https"] is True
    assert rendered["admin"]["socket"] == RECEIVER_SOCKET


def test_an_out_of_range_value_is_left_to_the_receiver_to_refuse(receiver):
    # The Supervisor's schema bounds it; if that is bypassed, the receiver's
    # own loader still does, and its refusal (exit 2) is not restarted either.
    proc, started = receiver(_receiver_options(receiver, receiver_retention_days=0))
    assert proc.returncode == 0 and started is not None
    with pytest.raises(receiver_settings.ConfigError, match="retention_days"):
        receiver_settings.load(receiver.data / "receiver.toml")


def test_the_receiver_without_an_options_file_is_refused(receiver):
    proc, started = receiver(None)
    assert (proc.returncode, started) == (2, None)
    assert "options.json" in proc.stderr


# -- build context ------------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git (not present in the image)")
def test_the_staged_build_context_is_never_committed():
    # addon/rootfs/ is generated by scripts/stage_addon.sh from bridge/. A
    # committed copy goes stale without anything failing: the image and the
    # release bundle are built from a fresh stage, so only someone reading the
    # tree, or copying addon/ by hand, would meet the old code. An ignore rule
    # does not help once the files are tracked, hence the check on the index.
    inside = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if inside.returncode != 0:
        pytest.skip("not a git checkout")
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--", "addon/rootfs"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.split()
    assert tracked == []
    ignored = subprocess.run(
        [
            "git",
            "-C",
            str(REPO),
            "check-ignore",
            "--no-index",
            "-q",
            "addon/rootfs/biscuit_bridge/__init__.py",
        ],
        timeout=30,
    )
    assert ignored.returncode == 0, "addon/rootfs/ must stay in .gitignore"


# -- release bundle -----------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git (not present in the image)")
def test_release_bundle_is_reproducible_and_self_contained(tmp_path):
    script = REPO / "scripts" / "stage_addon.sh"
    digests = []
    for name, umask in (("a", 0o022), ("b", 0o002)):
        out = tmp_path / name / "addon.tar.gz"
        subprocess.run(
            ["bash", str(script), "--bundle", str(out)],
            check=True,
            capture_output=True,
            timeout=60,
            umask=umask,
        )
        digests.append(hashlib.sha256(out.read_bytes()).hexdigest())
    assert digests[0] == digests[1]

    committed = subprocess.run(
        ["git", "-C", str(REPO), "show", "HEAD:addon/config.yaml"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    committed_manifest = yaml.safe_load(committed)
    slug = committed_manifest["slug"]
    with tarfile.open(tmp_path / "a" / "addon.tar.gz") as bundle:
        members = bundle.getmembers()
        bundled = bundle.extractfile(f"{slug}/config.yaml")
        assert bundled is not None
        bundled_text = bundled.read().decode("utf-8")
    # The bundle is the build-from-source install: no registry image, so the
    # Supervisor builds from the bundled Dockerfile. Nothing else changes.
    bundled_manifest = yaml.safe_load(bundled_text)
    assert "image" not in bundled_manifest
    assert "ghcr.io/infamousrusty/the-cookie-jar-addon" not in bundled_text
    assert bundled_manifest == {k: v for k, v in committed_manifest.items() if k != "image"}
    assert "x-release-please-version" in bundled_text
    names = {m.name for m in members}
    assert all(n == slug or n.startswith(f"{slug}/") for n in names)
    for needed in (
        "config.yaml",
        "Dockerfile",
        "run.sh",
        "requirements.txt",
        "icon.png",
        "logo.png",
        "rootfs/biscuit_bridge/__main__.py",
        "rootfs/biscuit_bridge/webui_app/static/index.html",
        "receiver.sh",
        "rootfs/wardrive_receiver/__main__.py",
        "rootfs/wardrive_receiver/service/server.py",
        "apparmor.txt",
        "install_integration.py",
        "rootfs/integration/the_cookie_jar/manifest.json",
        "s6-overlay/s6-rc.d/receiver/type",
        "s6-overlay/s6-rc.d/receiver/dependencies.d/base",
        "s6-overlay/user-bundles.d/user/contents.d/receiver",
        "radio.sh",
        "backup.sh",
        "this-copy.sh",
        "start_radio.py",
        "radio/build.sh",
        "radio/build-decoders.sh",
        "radio/compiler.txt",
        "rootfs/radio_decoders.txt",
        "rootfs/cookie_jar_sdr/controller/__main__.py",
        "rootfs/radio_console/desk.js",
        "s6-overlay/s6-rc.d/radio-agent/type",
        "s6-overlay/s6-rc.d/radio-agent/dependencies.d/base",
        "s6-overlay/user-bundles.d/user/contents.d/radio-agent",
    ):
        assert f"{slug}/{needed}" in names, needed
    # The changelog travels as a file, never as the repository's link: outside
    # the repository the link would point at nothing (ADR-0017).
    changelog = subprocess.run(
        ["git", "-C", str(REPO), "show", "HEAD:CHANGELOG.md"],
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    with tarfile.open(tmp_path / "a" / "addon.tar.gz") as bundle:
        for path in ("CHANGELOG.md", "rootfs/biscuit_bridge/CHANGELOG.md"):
            member = bundle.getmember(f"{slug}/{path}")
            assert member.isfile(), path
            shipped = bundle.extractfile(member)
            assert shipped is not None
            assert shipped.read() == changelog, path
    # Scripts keep their execute bit through the archive.
    modes = {m.name: m.mode for m in members}
    for script in (
        "receiver.sh",
        "s6-overlay/s6-rc.d/receiver/run",
        "s6-overlay/s6-rc.d/receiver/finish",
        "radio.sh",
        "backup.sh",
        "this-copy.sh",
        "radio/build.sh",
        "radio/build-decoders.sh",
        "s6-overlay/s6-rc.d/radio-agent/run",
        "s6-overlay/s6-rc.d/radio-agent/finish",
    ):
        assert modes[f"{slug}/{script}"] & 0o111, script
    assert not any("__pycache__" in n or n.endswith((".pyc", ".pyo")) for n in names)
    assert all(m.uid == 0 and m.gid == 0 for m in members)
    assert not any(m.issym() or m.islnk() for m in members)
