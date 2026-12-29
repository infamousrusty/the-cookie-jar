"""What the Compose file, the images and the files for the host promise, read from the
files. ``test_images.py`` starts them."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from cookie_jar_sdr import __version__
from cookie_jar_sdr.hardware.rtl2832u import USB_IDS
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.link.sockets import Service

SDR = Path(__file__).resolve().parents[1]
COMPOSE = yaml.safe_load((SDR / "compose.yaml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
#: The machine near the antenna.
NODE = yaml.safe_load((SDR / "compose.node.yaml").read_text(encoding="utf-8"))
DECODERS = [name for name in SERVICES if name.startswith("decoder-")]
#: What a broker needs besides.
BROKER = yaml.safe_load((SDR / "compose.mqtt.yaml").read_text(encoding="utf-8"))
OURS = {
    **SERVICES,
    "uplink": NODE["services"]["uplink"],
    "mqtt": BROKER["services"]["mqtt"],
}
#: What other machines need to get in.
HTTPS = yaml.safe_load((SDR / "compose.https.yaml").read_text(encoding="utf-8"))
DOCKERFILE = (SDR / "docker" / "Dockerfile").read_text(encoding="utf-8")
DOCKER_SOCKET = "docker.sock"


def number(name: str) -> int:
    return int(Service[name.removeprefix("decoder-").upper().replace("-", "_")])


@pytest.mark.parametrize("name", OURS)
def test_every_service_has_only_what_it_needs(name):
    service = OURS[name]
    assert service["user"] == f"{number(name)}:{number(name)}"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["mem_limit"]
    assert service["pids_limit"]
    # Every program is asked now and then whether it still answers.
    assert service["environment"]["SDR_HEALTH"] == "on"
    assert service["healthcheck"]["interval"] == "60s"
    questions = {
        "controller": [*("CMD", "sdrctl", "status")],
        "web": ["CMD", "/usr/bin/caddy", "health", "http://127.0.0.1:8460/api/v1/health"],
    }
    alive = ["CMD", "python", "-m", "cookie_jar_sdr.alive"]
    assert service["healthcheck"]["test"] == questions.get(name, alive)
    assert service["restart"] == "unless-stopped"
    assert service["environment"]["SDR_LOG_FORMAT"] == "${SDR_LOG_FORMAT:-json}"
    assert service["logging"]["options"] == {"max-size": "10m", "max-file": "3"}
    for never in ("privileged", "cap_add", "pid", "ipc", "devices", "userns_mode"):
        assert never not in service
    assert DOCKER_SOCKET not in str(service)


def test_only_the_agent_gets_devices():
    asks = ("device_cgroup_rules", "group_add")
    assert {n for n, s in SERVICES.items() if any(ask in s for ask in asks)} == {"agent"}
    agent = SERVICES["agent"]
    # USB devices, to read and to write, and none may be made.
    assert agent["device_cgroup_rules"] == ["c 189:* rw"]
    folders = [v for v in agent["volumes"] if isinstance(v, dict)]
    assert [(v["source"], v["read_only"]) for v in folders] == [("/dev/bus/usb", True)]
    # Many a machine, such as one in a cloud, has no USB. The others start there as well.
    assert folders[0]["bind"] == {"create_host_path": True}
    # Nothing else of the machine is in any container.
    named = [v for s in SERVICES.values() for v in s["volumes"] if isinstance(v, str)]
    assert {v.split(":")[0] for v in named} == set(COMPOSE["volumes"])


def test_a_board_at_a_serial_port_gets_that_port_and_nothing_else_changes():
    added = yaml.safe_load((SDR / "compose.serial.yaml").read_text(encoding="utf-8"))
    assert list(added) == ["services"]
    assert list(added["services"]) == ["agent"]
    agent = added["services"]["agent"]
    assert set(agent) == {"devices", "group_add", "environment"}
    [port] = agent["devices"]
    # Without a port Compose says so, and starts nothing.
    assert port.startswith("${SDR_SERIAL_DEVICE:?")
    assert port.endswith("}:/dev/ttySDR0:rw")
    assert agent["environment"]["SDR_SERIAL"] == "/dev/ttySDR0"
    # Everything that the agent can do without it, it still can.
    [before] = re.findall(r":-(.*)}", SERVICES["agent"]["environment"]["SDR_DRIVERS"])
    [now] = re.findall(r":-(.*)}", agent["environment"]["SDR_DRIVERS"])
    assert now == f"{before},espsdr"


def test_only_two_services_have_a_network_and_only_this_machine_reaches_one():
    networks = {n: s.get("networks") for n, s in SERVICES.items() if "network_mode" not in s}
    assert networks == {"web": ["web"], "agent-net": ["radios"]}
    assert {s["network_mode"] for s in SERVICES.values() if "network_mode" in s} == {"none"}
    assert {n: s["ports"] for n, s in SERVICES.items() if "ports" in s} == {
        "web": ["127.0.0.1:${SDR_PORT:-8460}:8460"]
    }


def test_a_folder_of_sockets_belongs_to_who_listens_there_and_to_who_calls():
    mounted = {
        (volume.split(":")[0], name)
        for name, service in SERVICES.items()
        for volume in service["volumes"]
        if isinstance(volume, str)
    }
    for volume, listens, calls in (
        ("run-controller", "controller", "api"),
        ("run-node", "controller", "dsp"),
        ("run-scanner", "controller", "scanner"),
        ("run-api", "api", "web"),
        ("run-agent", "agent", "dsp"),
        ("run-agent-net", "agent-net", "dsp"),
        *((f"run-{name}", "dsp", name) for name in DECODERS),
    ):
        options = COMPOSE["volumes"][volume]["driver_opts"]
        assert options["type"] == options["device"] == "tmpfs"
        assert options["o"].split(",")[1:] == [
            f"uid={number(listens)}",
            f"gid={number(calls)}",
            "mode=2750",
        ]
        assert {name for v, name in mounted if v == volume} == {listens, calls}
    # The database is for the controller alone.
    assert {name for v, name in mounted if v == "state"} == {"controller"}


def test_every_decoder_that_may_be_used_is_there_and_reaches_nothing_else():
    kinds = [name.removeprefix("decoder-") for name in DECODERS]
    assert kinds == [name for name, kind in KINDS.items() if kind.published.locked is None]
    assert SERVICES["dsp"]["environment"]["SDR_DECODERS"] == ",".join(kinds)
    for name, kind in zip(DECODERS, kinds, strict=True):
        service = SERVICES[name]
        assert service["environment"]["SDR_DECODER"] == kind
        assert service["network_mode"] == "none"
        assert service["volumes"] == [f"run-{name}:/run/sdr/{name}"]


def test_a_machine_elsewhere_has_the_radios_and_one_way_out():
    services = dict(NODE["services"])
    uplink = services.pop("uplink")
    # They are the same services, to the letter.
    assert services == {
        name: {"extends": {"file": "compose.yaml", "service": name}}
        for name in ("agent", "agent-net", "dsp", *DECODERS)
    }
    # The key is for one service, which has no port and none of the radios' sockets.
    assert "ports" not in uplink
    assert uplink["networks"] == ["platform"]
    assert "platform" not in str(SERVICES)
    assert uplink["volumes"] == ["key:/var/lib/sdr-node", "run-node:/run/sdr/node"]
    assert uplink["environment"]["SDR_NODE_FILE"] == "/var/lib/sdr-node/node.json"
    assert uplink["environment"]["SDR_STATE_DIR"] == "/var/lib/sdr-node"
    owner = f"-o {number('uplink')} -g {number('uplink')} -m 0700 /var/lib/sdr-node"
    assert owner in DOCKERFILE
    # In place of the controller it listens for the signal processing.
    folders = NODE["volumes"]
    assert folders.pop("key") is None
    way = f"size=1m,uid={number('uplink')},gid={number('dsp')},mode=2750"
    assert folders.pop("run-node")["driver_opts"]["o"] == way
    given = ("run-agent", "run-agent-net", *(f"run-{name}" for name in DECODERS))
    assert folders == {name: COMPOSE["volumes"][name] for name in given}


def test_a_broker_is_reached_by_one_service_that_is_only_there_if_somebody_wants_it():
    assert "mqtt" not in str(COMPOSE).lower()
    services = dict(BROKER["services"])
    mqtt = services.pop("mqtt")
    # The controller opens a socket for it, and nothing else of the platform changes.
    assert services == {
        "controller": {
            "environment": {"SDR_MQTT": "on"},
            "volumes": ["run-mqtt:/run/sdr/mqtt"],
        }
    }
    way = f"size=1m,uid={number('controller')},gid={number('mqtt')},mode=2750"
    assert BROKER["volumes"]["run-mqtt"]["driver_opts"]["o"] == way
    assert "ports" not in mqtt
    assert mqtt["networks"] == list(BROKER["networks"]) == ["broker"]
    assert "broker" not in COMPOSE["networks"]
    way_in, files = mqtt["volumes"]
    assert way_in == "run-mqtt:/run/sdr/mqtt"
    assert (files["target"], files["read_only"]) == ("/etc/sdr-mqtt", True)
    # A folder that is not there is a mistake, and Docker would make one for root.
    assert files["bind"] == {"create_host_path": False}
    # Whoever says nothing gets encryption, and a password is never a setting.
    assert mqtt["environment"]["SDR_MQTT_TLS"] == "${SDR_MQTT_TLS:-on}"
    assert not [name for name in mqtt["environment"] if "PASSWORD" in name]


def test_other_machines_get_in_with_encryption_alone():
    assert set(HTTPS) == {"services"}
    web, controller = HTTPS["services"].pop("web"), HTTPS["services"].pop("controller")
    assert HTTPS["services"] == {}
    assert set(web) == {"command", "ports", "environment", "volumes"}
    # The port without encryption stays with this machine: this one comes besides it.
    assert web["ports"] == ["${SDR_HTTPS_ADDRESS:-0.0.0.0}:${SDR_HTTPS_PORT:-443}:8461"]
    # The key goes to the web server, and the controller gets what is public.
    [files] = web["volumes"]
    [authority] = controller["volumes"]
    assert authority["source"] == files["source"] + "/authority"
    for one in (files, authority):
        assert (one["read_only"], one["bind"]) == (True, {"create_host_path": False})
    config = (SDR / "docker" / "https.caddy").read_text(encoding="utf-8")
    assert "protocols tls1.3" in config
    # It would count for Home Assistant at the same machine too.
    assert "\n\theader" not in config
    assert re.findall(r"^https?://\S+ \{\n(?:.*\n)*?\}", config, flags=re.M)[-1].count("abort") == 1


def test_every_image_can_be_built_here_or_fetched():
    names = {
        "service": "cookie-jar-sdr",
        **{name: f"cookie-jar-sdr-{name}" for name in ("agent", "decoders", "mqtt", "web")},
    }
    seen = set()
    for service in OURS.values():
        target = service["build"]["target"]
        seen.add(target)
        assert service["image"] == f"${{SDR_IMAGES:-}}{names[target]}:${{SDR_VERSION:-local}}"
        assert service["pull_policy"] == "${SDR_PULL:-build}"
    assert seen == set(names)
    # The release builds the same ones.
    bake = (SDR / "docker" / "bake.hcl").read_text(encoding="utf-8")
    assert re.findall(r"= (\[.*\]) }?$", bake, flags=re.M)[0] == json.dumps([*names])
    action = (SDR.parent / ".github" / "actions" / "sdr-images" / "action.yml").read_text("utf-8")
    scanned = re.findall(r"image-ref: (\S+):under-test$", action, flags=re.M)
    assert sorted(scanned) == sorted(names.values())


def test_every_image_says_where_its_sources_are():
    """Whoever passes on a program under the GPL has to."""
    assert DOCKERFILE.count("> /opt/sdr/share/sources/debian.txt") == 1
    # And the web server, from the modules that it is made of.
    assert DOCKERFILE.count("./shares.sh /out/usr/bin/caddy /out/opt/sdr/share") == 1
    last = {
        name: base
        for base, name in re.findall(r"^FROM (\S+) AS (\S+)$", DOCKERFILE, flags=re.M)
        if name in ("agent", "decoders", "mqtt", "service")
    }
    assert last == dict.fromkeys(("agent", "decoders", "mqtt", "service"), "base")


def test_the_platform_has_the_version_of_the_repository():
    released = json.loads((SDR.parent / ".release-please-manifest.json").read_text("utf-8"))
    assert __version__ == released["."]


def test_the_images_are_fixed_and_know_the_users():
    bases = re.findall(r"^FROM (\S+)", DOCKERFILE, flags=re.M)
    stages = set(re.findall(r"^FROM \S+ AS (\S+)$", DOCKERFILE, flags=re.M))
    for base in bases:
        # "scratch" is Docker's word for no image at all.
        assert (
            base in stages
            or base == "scratch"
            or re.fullmatch(r"\S+:[^@]+@sha256:[0-9a-f]{64}", base)
        ), base
    # Both images with Python have the same one, so the locks are right for both.
    assert len({base for base in bases if base.startswith("python:") and "-slim-" in base}) == 1
    versions = {v for base in bases for v in re.findall(r"^python:([\d.]+)", base)}
    assert len(versions) == 1
    assert re.findall(r"^USER (\d+):\1$", DOCKERFILE, flags=re.M) == [
        str(number(name)) for name in ("agent", "decoder-rtl433", "mqtt", "controller", "web")
    ]


@pytest.mark.parametrize("name", ["agent", "service", "mqtt", "build"])
def test_every_package_of_an_image_has_its_hashes(name):
    lock = (SDR / "docker" / f"{name}.txt").read_text(encoding="utf-8")
    packages = re.split(r"\n(?=\S)", re.sub(r"^\s*#.*\n", "", lock, flags=re.M).strip())
    assert packages
    for package in packages:
        assert re.match(r"[A-Za-z0-9_.-]+==\S+ \\\n", package), package
        assert "--hash=sha256:" in package
    asked = (SDR / "requirements.txt").read_text(encoding="utf-8")
    ranges = dict(re.findall(r"^([a-z]+)>=([\d.]+)", asked, flags=re.M))
    pins = dict(re.findall(r"^([a-z]+)==([\d.]+)", lock, flags=re.M))
    for package in ranges.keys() & pins.keys():
        floor, pin = (tuple(map(int, v.split("."))) for v in (ranges[package], pins[package]))
        assert pin >= floor


def test_the_host_gives_exactly_the_sticks_that_the_driver_knows():
    rules = (SDR / "host" / "70-cookie-jar-sdr.rules").read_text(encoding="utf-8")
    given = re.findall(
        r'^ATTR\{idVendor\}=="(\w{4})", ATTR\{idProduct\}=="([\w|]+)", '
        r'GROUP="sdr-usb", MODE="0660"$',
        rules,
        flags=re.M,
    )
    assert {f"{maker}:{p}" for maker, products in given for p in products.split("|")} == {
        *USB_IDS,
        # The streaming firmware of the ESP32-S31, and no other board of its maker.
        "303a:4531",
    }
    assert rules.count("ATTR{idVendor}") == len(given)
