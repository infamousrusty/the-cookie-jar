"""Run the app's sender against a real receiver, over HTTPS with an authority of its own.

    python phone/tools/test_with_receiver.py [arguments for Gradle]

With `--phone` as the first of them also on the phone or emulator that is connected with adb, which
takes some minutes. Needs what the receiver needs, OpenSSL, Java and Android's SDK. Everything is in
a temporary directory.
"""

from __future__ import annotations

import base64
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

PHONE = Path(__file__).resolve().parents[1]
ROOT = PHONE.parent


CURVE = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
LEAF = "subjectAltName=DNS:localhost\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n"


def certificates(directory: Path) -> None:
    """An authority, and a certificate of it for ``localhost`` with its key."""
    (directory / "leaf.cnf").write_text(LEAF)
    for command in (
        "req -x509 CURVE -keyout ca.key -out ca.pem -days 2 -subj /CN=Test"
        " -addext keyUsage=critical,keyCertSign",
        "req CURVE -keyout leaf.key -out leaf.csr -subj /CN=localhost",
        "x509 -req -in leaf.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2"
        " -extfile leaf.cnf -out leaf.pem",
        # As addon/receiver.sh makes the receiver's own.
        "req -x509 CURVE -keyout own.key -out own.pem -days 2 -subj /CN=Own"
        " -addext basicConstraints=critical,CA:FALSE -addext extendedKeyUsage=serverAuth"
        " -addext subjectAltName=DNS:the-cookie-jar.internal",
    ):
        words = [
            part for word in command.split() for part in (CURVE if word == "CURVE" else (word,))
        ]
        subprocess.run(["openssl", *words], cwd=directory, check=True, capture_output=True)


def tests(address: str, own: str, token: str, directory: Path, more: list[str]) -> int:
    """Both parts of the app on this machine, or the app on a phone."""
    if more[:1] == ["--phone"]:
        more = more[1:]
        adb = Path(os.environ["ANDROID_HOME"]) / "platform-tools" / "adb"
        # So that "localhost" on the phone is this machine.
        for port in (address.rpartition(":")[2], own.rpartition(":")[2]):
            # nosemgrep - a list, no shell
            subprocess.run([str(adb), "reverse", f"tcp:{port}", f"tcp:{port}"], check=True)
        said = {
            "address": address,
            "own_address": own,
            "token": token,
            **{
                name: base64.urlsafe_b64encode((directory / f"{name}.pem").read_bytes()).decode()
                for name in ("ca", "own")
            },
        }
        runner = "-Pandroid.testInstrumentationRunnerArguments."
        tasks = [
            ":app:connectedDebugAndroidTest",
            *(f"{runner}{name}={value}" for name, value in said.items()),
        ]
    else:
        tasks = [
            *(":core:test", "--rerun", ":app:testDebugUnitTest", "--rerun"),
            f"-Dreceiver.address={address}",
            f"-Dreceiver.own_address={own}",
            f"-Dreceiver.token={token}",
            *(f"-Dreceiver.{name}={directory / name}.pem" for name in ("ca", "own", "leaf")),
        ]
    started = time.time()
    code = subprocess.run(
        [str(PHONE / "gradlew"), *tasks, "--console=plain", *more], cwd=PHONE, check=False
    ).returncode
    # Gradle says "successful" as well when the tests on a phone could not start, and when they
    # were skipped. So what it wrote down is looked at.
    ran = failed = skipped = 0
    for file in PHONE.glob("*/build/**/TEST-*.xml"):
        if file.stat().st_mtime < started - 1:
            continue
        for case in ElementTree.parse(file).iter("testcase"):  # nosemgrep - Gradle's own reports
            ran += 1
            failed += case.find("failure") is not None or case.find("error") is not None
            skipped += case.find("skipped") is not None
    print(f"{ran} tests ran, {failed} failed, {skipped} were skipped")
    return code or int(not ran or failed + skipped > 0)


def settings(directory: Path, name: str) -> tuple[Path, Path, int]:
    """The settings of a receiver with the certificate of this name, its socket and its port."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    config = directory / f"{name}.toml"
    admin = directory / f"{name}.sock"
    config.write_text(
        f'[ingest]\nhost = "127.0.0.1"\nport = {port}\n'
        f'tls_cert = "{directory / name}.pem"\ntls_key = "{directory / name}.key"\n'
        f'[storage]\ndata_dir = "{directory / "data" / name}"\nmin_free_mib = 0\n'
        f'[admin]\nsocket = "{admin}"\n'
    )
    return config, admin, port


def main() -> int:
    directory = Path(tempfile.mkdtemp(prefix="phone-"))
    certificates(directory)
    (directory / "data").mkdir()
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "receiver")}
    receiver = [sys.executable, "-m", "wardrive_receiver"]
    # One that an authority vouches for, and one that has a certificate of its own.
    both = [settings(directory, name) for name in ("leaf", "own")]
    serving = [
        subprocess.Popen([*receiver, "serve", "--config", str(config)], env=environment)
        for config, _, _ in both
    ]
    try:
        for _ in range(100):
            if all(admin.exists() for _, admin, _ in both):
                break
            time.sleep(0.1)
        added = subprocess.run(
            [*receiver, "add", "--socket", str(both[0][1]), "Test phone"],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        address = f"https://localhost:{both[0][2]}"
        own = f"https://127.0.0.1:{both[1][2]}"
        return tests(address, own, added.stdout.strip(), directory, sys.argv[1:])
    finally:
        for one in serving:
            one.terminate()
        for one in serving:
            one.wait(20)
        shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
