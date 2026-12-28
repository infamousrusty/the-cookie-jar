"""What the app's AppArmor profile must go on saying (ADR-0034).

The app is given Home Assistant's whole configuration folder, passwords and
sign-in tokens included, because the Supervisor maps it whole or not at all.
``addon/apparmor.txt`` closes it again to every process but the integration's
installer, and opens three paths to that one. The upload receiver, which reads
files from the network, has a profile of its own as well, and the radio's
processes have two (ADR-0060). These tests read the
rules, so that a change which widens them has to change a test too. That a
kernel holds the app to them is checked on the built image
(``scripts/addon_smoke.sh``).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ADDON = Path(__file__).resolve().parents[2] / "addon"
PROFILE = ADDON / "apparmor.txt"
TEXT = PROFILE.read_text(encoding="utf-8")
SLUG = yaml.safe_load((ADDON / "config.yaml").read_text(encoding="utf-8"))["slug"]


def _rules(text: str) -> list[str]:
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return [line.rstrip(",") for line in lines if line and not re.match(r"#(?!include)", line)]


_main, _, _children = TEXT.partition("  profile integration ")
_installer, _, _children = _children.partition("  profile receiver ")
_receiver, _, _children = _children.partition("  profile radio ")
_radio, _, _children = _children.partition("  profile radio_gate ")
_gate, _, _children = _children.partition("  profile radio_agent ")
_agent, _, _decoder = _children.partition("  profile radio_decoder ")
APP, INSTALLER, RECEIVER = _rules(_main), _rules(_installer), _rules(_receiver)
RADIO, GATE = _rules(_radio), _rules(_gate)
AGENT, DECODER = _rules(_agent), _rules(_decoder)
_PATH_RULE = re.compile(r"(deny )?(?:owner )?((?:/|@\{PROC\})\S*) ([rwaklmixCUPcup]+)(?: -> \S+)?$")


def _paths(rules: list[str]) -> list[tuple[bool, str, str]]:
    """The file rules: (whether it denies, path, permissions)."""
    found = [match.groups() for match in map(_PATH_RULE.match, rules) if match]
    return [(bool(deny), path, permissions) for deny, path, permissions in found]


def test_there_is_one_profile_with_the_apps_name():
    # The Supervisor puts the installed app's id in place of the name on the
    # one line that begins with "profile".
    top_level = re.findall(r"^profile (\S+)", TEXT, flags=re.MULTILINE)
    assert top_level == [SLUG]
    assert re.findall(r"^ +profile (\S+)", TEXT, flags=re.MULTILINE) == [
        "integration",
        "receiver",
        "radio",
        "radio_gate",
        "radio_agent",
        "radio_decoder",
    ]


def test_every_line_is_understood_here():
    # Otherwise the tests below would pass by not seeing a rule.
    other = re.compile(
        r"abi <abi/3\.0>$|#include|network$|network (?:inet6?|unix) (?:stream|dgram)$|"
        r"network netlink raw$|"
        r"unix(?: \([a-z, ]+\))?$|dbus \(|"
        r"capability \w+$|signal \(|ptrace \(read|deny mount$|"
        r"profile the_cookie_jar |flags=|\}$"
    )
    for rule in APP + INSTALLER + RECEIVER + RADIO + GATE + AGENT:
        assert _PATH_RULE.match(rule) or other.match(rule), rule


def test_the_installers_profile_is_this_and_no_more():
    """Rule by rule: one that is added, wider or twice has to be added here as well."""
    assert INSTALLER == [
        "flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        "signal (receive) peer=*the_cookie_jar",
        "ptrace (readby) peer=*the_cookie_jar",
        "capability dac_override",
        "/usr/local/bin/install-integration r",
        "/usr/local/bin/python3* rmix",
        "/{,usr/,usr/local/}lib/{,**} rm",
        "/etc/ld-musl-*.path r",
        "/usr/share/the-cookie-jar/integration/{,**} r",
        "@{PROC}/@{pid}/attr/{,apparmor/}current r",
        "@{PROC}/@{pid}/{mounts,stat,status} r",
        "/dev/{null,tty} rw",
        "deny /usr/**/__pycache__/{,**} w",
        "/run/the-cookie-jar/{,**} rw",
        "/homeassistant/custom_components/ rw",
        "/homeassistant/custom_components/the_cookie_jar/{,**} rw",
        "/homeassistant/.the_cookie_jar/{,**} rw",
        "}",
    ]


def test_the_receivers_profile_is_this_and_no_more():
    assert RECEIVER == [
        "flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
        "network inet stream",
        "network inet dgram",
        "network inet6 stream",
        "network inet6 dgram",
        "network unix stream",
        "unix (create, bind, listen, accept, connect, send, receive, getattr, setattr, getopt, "
        "setopt, shutdown)",
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        "signal (receive) peer=*the_cookie_jar",
        "ptrace (readby) peer=*the_cookie_jar",
        "capability dac_override",
        "/usr/local/bin/wardrive-receiver r",
        "/usr/local/bin/python3* rmix",
        "/{,usr/,usr/local/}lib/{,**} rm",
        "/etc/ld-musl-*.path r",
        "/etc/ssl/{,**} r",
        "/etc/{hosts,resolv.conf} r",
        "/app/ r",
        "/app/wardrive_receiver/{,**} r",
        "deny /{app,usr}/**/__pycache__/{,**} w",
        "/data/receiver.toml r",
        "/data/receiver/{,**} rwk",
        "/ssl/{,**} r",
        "/run/wardrive-receiver/{,**} rw",
        "}",
    ]


def test_the_radios_profile_is_this_and_no_more():
    assert RADIO == [
        "flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
        "network unix stream",
        "unix (create, bind, listen, accept, connect, send, receive, getattr, setattr, getopt, "
        "setopt, shutdown)",
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        "signal (receive) peer=*the_cookie_jar",
        "ptrace (readby) peer=*the_cookie_jar",
        "/usr/local/bin/radio-{controller,api,scanner,dsp,sdrctl} r",
        "/usr/local/bin/python3* rmix",
        "/{,usr/,usr/local/}lib/{,**} rm",
        "/etc/ld-musl-*.path r",
        "/etc/ssl/{,**} r",
        "/app/ r",
        "/app/cookie_jar_sdr/{,**} r",
        "deny /{app,usr}/**/__pycache__/{,**} w",
        "/srv/radio/run/{,**} rw",
        "owner /data/radio/{,**} rwk",
        "/data/radio-gate/certificate.pem r",
        "}",
    ]


def test_the_profile_of_the_radios_gate_is_this_and_no_more():
    assert GATE == [
        "flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
        "network inet stream",
        "network unix stream",
        "unix (create, bind, listen, accept, connect, send, receive, getattr, setattr, getopt, "
        "setopt, shutdown)",
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        "signal (receive) peer=*the_cookie_jar",
        "ptrace (readby) peer=*the_cookie_jar",
        "/usr/local/bin/radio-gate r",
        "/usr/local/bin/python3* rmix",
        "/{,usr/,usr/local/}lib/{,**} rm",
        "/etc/ld-musl-*.path r",
        "/etc/ssl/{,**} r",
        "/app/ r",
        "/app/cookie_jar_sdr/{,**} r",
        "deny /{app,usr}/**/__pycache__/{,**} w",
        "/data/radio-gate/{certificate,key}.pem r",
        "/srv/radio/run/gate/{,**} rw",
        "}",
    ]


def test_the_profile_of_the_radios_agent_is_this_and_no_more():
    assert AGENT == [
        "flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
        "network unix stream",
        "network netlink raw",
        "unix (create, bind, listen, accept, connect, send, receive, getattr, setattr, getopt, "
        "setopt, shutdown)",
        "signal (send, receive) peer=*the_cookie_jar//radio_agent",
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        "signal (receive) peer=*the_cookie_jar",
        "ptrace (readby) peer=*the_cookie_jar",
        "/usr/local/bin/radio-agent r",
        "/usr/local/bin/python3* rmix",
        "/{,usr/,usr/local/}lib/{,**} rm",
        "/etc/ld-musl-*.path r",
        "/etc/ssl/{,**} r",
        "/app/ r",
        "/app/cookie_jar_sdr/{,**} r",
        "@{PROC}/@{pid}/stat r",
        "@{PROC}/@{pid}/fd/ r",
        "deny /{app,usr}/**/__pycache__/{,**} w",
        "deny @{PROC}/@{pid}/mounts r",
        "/srv/radio/run/{agent,node}/{,**} rw",
        "/dev/bus/usb/{,**} rw",
        "/sys/bus/usb/devices/ r",
        "/sys/devices/**/usb[0-9]*/{,**} r",
        "}",
    ]


def test_the_profile_of_the_radios_decoders_is_this_and_no_more():
    assert DECODER == [
        "flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
        "network unix stream",
        "unix (create, bind, listen, accept, connect, send, receive, getattr, setattr, getopt, "
        "setopt, shutdown)",
        "signal (send, receive) peer=*the_cookie_jar//radio_decoder",
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        "signal (receive) peer=*the_cookie_jar",
        "ptrace (readby) peer=*the_cookie_jar",
        "/usr/local/bin/radio-decoder r",
        "/usr/local/bin/python3* rmix",
        "/usr/local/lib/radio/bin/{,*} rmix",
        "/{,usr/,usr/local/}lib/{,**} rm",
        "/etc/ld-musl-*.path r",
        "/etc/ssl/{,**} r",
        "/app/ r",
        "/app/cookie_jar_sdr/{,**} r",
        "deny /{app,usr}/**/__pycache__/{,**} w",
        "@{PROC}/@{pid}/fd/ r",
        "owner @{PROC}/@{pid}/oom_score_adj rw",
        "@{PROC}/ r",
        "@{PROC}/@{pid}/stat r",
        "/srv/radio/run/decoder-*/{,**} rw",
        "/dev/shm/ r",
        "owner /dev/shm/{,**} rwk",
        "}",
        "}",
    ]


def test_the_radio_has_no_network_and_nothing_of_the_apps():
    for rules in (RADIO, GATE, AGENT, DECODER):
        allowed = [path for deny, path, _ in _paths(rules) if not deny]
        assert not [path for path in allowed if path.startswith(("/run", "/ssl", "/home"))]
        assert not [path for path in allowed if "options" in path or path.startswith("/{,**}")]
        # One of them has a port, and nothing else of what the others do without.
        assert [
            rule for rule in rules if rule.startswith(("network inet", "dbus", "capability"))
        ] == (["network inet stream"] if rules is GATE else [])
        programs = ["/usr/local/lib/radio/bin/{,*}"] if rules is DECODER else []
        assert [path for deny, path, perms in _paths(rules) if "x" in perms and not deny] == [
            "/usr/local/bin/python3*",
            *programs,
        ]
    # Its settings are for the one that writes them, and USB for the one that opens the stick.
    assert [path for _, path, _ in _paths(AGENT) if path.startswith("/data")] == []
    assert not [path for _, path, _ in _paths(RADIO) if path.startswith(("/dev", "/sys"))]


def test_the_apps_own_profile_is_enforced_and_brings_in_nothing_else():
    # Without the first line the kernel does not enforce any network rule, and says
    # nothing about it: neither the receiver's few nor the installer's none.
    assert APP[:4] == [
        "abi <abi/3.0>",
        "#include <tunables/global>",
        "profile the_cookie_jar flags=(attach_disconnected,mediate_deleted) {",
        "#include <abstractions/base>",
    ]
    assert not [rule for rule in APP[4:] if rule.startswith(("#include", "abi"))]


def test_the_app_runs_programs_of_the_image_only():
    # Not from a folder that it can write to, but for /run, where s6 starts the
    # services from; what is run there stays in this profile (ix).
    run = [(path, perms) for deny, path, perms in _paths(APP) if not deny and "x" in perms]
    assert run == [
        ("/init", "mix"),
        ("/{run,receiver,radio,backup,this-copy}.sh", "ix"),
        ("/{app,bin,command,lib,package,sbin,usr}/**", "mix"),
        ("/etc/s6-overlay/**", "ix"),
        ("/run/{s6*,service}/**", "ix"),
        ("/usr/local/bin/install-integration", "Cx"),
        ("/usr/local/bin/wardrive-receiver", "Cx"),
        ("/usr/local/bin/radio-{controller,api,scanner,dsp,sdrctl}", "Cx"),
        ("/usr/local/bin/radio-agent", "Cx"),
        ("/usr/local/bin/radio-decoder", "Cx"),
        ("/usr/local/bin/radio-gate", "Cx"),
    ]


def test_the_app_signals_and_traces_only_itself():
    children = ("integration", "receiver", "radio", "radio_agent", "radio_gate", "radio_decoder")
    everything = f"*the_cookie_jar{{{''.join(f',//{child}' for child in children)}}}"
    assert [rule for rule in APP if rule.startswith(("signal", "ptrace"))] == [
        "signal (receive) peer=unconfined",
        "signal (receive) peer={runc,crun}",
        f"signal (send, receive) peer={everything}",
        f"ptrace (read, readby) peer={everything}",
    ]


def test_home_assistants_folder_is_closed_to_the_app():
    denied = [(path, permissions) for deny, path, permissions in _paths(APP) if deny]
    assert ("/{homeassistant,config}/{,**}", "rwklmx") in denied
    # A denial wins over every other rule of the same profile, so nothing here
    # can open it again. No rule may try to, either.
    assert not [path for deny, path, _ in _paths(APP) if not deny and "homeassistant" in path]


def test_the_installer_reaches_its_own_folder_and_nothing_else_there():
    opened = [path for _, path, _ in _paths(INSTALLER) if "homeassistant" in path]
    assert opened == [
        "/homeassistant/custom_components/",
        "/homeassistant/custom_components/the_cookie_jar/{,**}",
        "/homeassistant/.the_cookie_jar/{,**}",
    ]


def test_the_installer_reaches_nothing_of_the_apps():
    # The only program it may run is the interpreter it is written for.
    assert [path for deny, path, perms in _paths(INSTALLER) if "x" in perms and not deny] == [
        "/usr/local/bin/python3*"
    ]
    assert not [rule for rule in INSTALLER if rule.startswith(("network", "unix", "dbus"))]


def test_the_app_cannot_change_what_the_installer_installs():
    writable = {path for deny, path, perms in _paths(APP) if not deny and set(perms) & set("wal")}
    assert writable == {
        "/data/{,**}",
        "/run/{,**}",
        "/tmp/{,**}",
        "/var/tmp/{,**}",
        "/dev/{,**}",
        "@{PROC}/@{pid}/{fd,task}/**",
        "@{PROC}/@{pid}/oom_score_adj",
        "/srv/radio/run/api/web.sock",
        "/srv/radio/run/serial/bridge.sock",
    }


def test_only_the_installer_says_what_came_of_it():
    # And no link can be left there for it to follow.
    denied = {path: perms for deny, path, perms in _paths(APP) if deny}
    assert denied["/run/the-cookie-jar/{,**}"] == "wkl"
    opened = {path: perms for deny, path, perms in _paths(INSTALLER) if not deny}
    assert opened["/run/the-cookie-jar/{,**}"] == "rw"


def test_the_receiver_reaches_its_own_files_and_nothing_else_of_the_apps():
    allowed = {path: perms for deny, path, perms in _paths(RECEIVER) if not deny}
    assert {path: perms for path, perms in allowed.items() if set(perms) & set("wakl")} == {
        "/data/receiver/{,**}": "rwk",
        "/run/wardrive-receiver/{,**}": "rw",
    }
    # Not the options, which hold the broker's password, not the folder s6 keeps
    # the Supervisor's token in, and not another process's environment.
    assert [path for path in allowed if path.startswith(("/data", "/run", "@"))] == [
        "/data/receiver.toml",
        "/data/receiver/{,**}",
        "/run/wardrive-receiver/{,**}",
    ]
    assert not [path for path in allowed if "homeassistant" in path or path.startswith("/{,**}")]


def test_the_receiver_runs_no_program_and_reaches_no_bus():
    assert [path for deny, path, perms in _paths(RECEIVER) if "x" in perms and not deny] == [
        "/usr/local/bin/python3*"
    ]
    assert not [rule for rule in RECEIVER if rule.startswith("dbus")]
    # Internet addresses, UDP included for looking up a host's name, and no other
    # kind of socket: raw ones, for example, or those that manage the network.
    assert [rule for rule in RECEIVER if rule.startswith("network")] == [
        "network inet stream",
        "network inet dgram",
        "network inet6 stream",
        "network inet6 dgram",
        "network unix stream",
    ]
    # Signals and tracing are one-way: the app may stop it, not the reverse.
    outgoing = re.compile(r"(signal|ptrace) \([a-z, ]*(send|read)\b")
    assert not [rule for rule in RECEIVER if outgoing.match(rule)]


def test_only_a_programs_own_path_leads_to_its_profile():
    entries = [rule for rule in APP if "->" in rule]
    # A capital C: with an environment the caller has not prepared.
    assert entries == [
        "/usr/local/bin/install-integration Cx -> integration",
        "/usr/local/bin/wardrive-receiver Cx -> receiver",
        "/usr/local/bin/radio-{controller,api,scanner,dsp,sdrctl} Cx -> radio",
        "/usr/local/bin/radio-agent Cx -> radio_agent",
        "/usr/local/bin/radio-decoder Cx -> radio_decoder",
        "/usr/local/bin/radio-gate Cx -> radio_gate",
    ]
    assert not [
        rule
        for rule in APP + INSTALLER + RECEIVER + RADIO + GATE + AGENT + DECODER
        if "change_profile" in rule
    ]
    assert not [perms for deny, _, perms in _paths(APP) if not deny and set(perms) & set("uUpP")]


def test_of_the_system_bus_the_app_has_bluetooth_only():
    # Tried against a real bus with a stand-in for BlueZ: finding, connecting,
    # notifications and commands work, and any other service refuses. A rule
    # without a peer for "send" would open them all.
    assert [rule for rule in APP if rule.startswith("dbus")] == [
        "dbus (send) bus=system path=/org/freedesktop/DBus peer=(name=org.freedesktop.DBus)",
        "dbus (send) bus=system peer=(name=org.bluez)",
        "dbus (receive) bus=system path=/{,org/bluez/**} "
        "interface=org.freedesktop.DBus.{ObjectManager,Properties}",
    ]
    assert not [rule for rule in INSTALLER if rule.startswith("dbus")]


def test_the_app_has_no_capability_it_has_no_use_for():
    held = {rule.split()[1] for rule in APP if rule.startswith("capability")}
    assert held == {
        "chown",
        "dac_override",
        "fowner",
        "fsetid",
        "kill",
        "setgid",
        "setuid",
    }
    for child in (INSTALLER, RECEIVER):
        assert [rule for rule in child if rule.startswith("capability")] == [
            "capability dac_override"
        ]


@pytest.mark.skipif(
    shutil.which("apparmor_parser") is None or not Path("/etc/apparmor.d/tunables/global").exists(),
    reason="needs the apparmor package",
)
def test_the_profile_compiles():
    compiled = subprocess.run(
        ["apparmor_parser", "--skip-kernel-load", "--skip-cache", "--names", str(PROFILE)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    children = ("integration", "receiver", "radio", "radio_gate", "radio_agent", "radio_decoder")
    assert sorted(compiled.stdout.split()) == sorted(
        [SLUG, *(f"{SLUG}//{child}" for child in children)]
    )
