#!/usr/bin/python3 -P
"""Join this gateway to The Cookie Jar, or part them again.

The app makes a text that works once. It holds the address of the app, its certificate and a
code. This program opens the firewall for the way there and for nothing else, and joins.
Then an administrator has to let the gateway in, in the app.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import subprocess  # nosec B404
import sys
import termios
import time
from pathlib import Path
from typing import Final

USER: Final = "cookie-jar-link"
SERVICE: Final = "cookie-jar-link.service"
LIBRARY: Final = Path(__file__).resolve().parent
STATE: Final = Path("/var/lib/cookie-jar-link")
KEY: Final = STATE / "node.json"
RULE: Final = Path("/etc/cookie-jar-gateway/link.nft")
#: What the other program says when the app was not there, or had no time.
LATER: Final = os.EX_TEMPFAIL
TRIES: Final = 5
WAIT_S: Final = 3.0

_NAME: Final = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?")


class Refused(Exception):
    """Why it was not done, in words for whoever asked."""


def rule(host: str, port: str) -> str:
    """What the firewall lets this one user do."""
    if not re.fullmatch(r"[1-9]\d{0,4}", port) or int(port) > 65535:
        raise Refused("the text names no usable port")
    if "%" in host:  # Python takes any text at all after it
        raise Refused("the text names no usable address")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _NAME.fullmatch(host):
            raise Refused("the text names no usable address") from None
        # A name can move to another address. The certificate says whether it is the app.
        to = ""
    else:
        to = f"{'ip' if address.version == 4 else 'ip6'} daddr {address} "
    return (
        '# Written by "cookie-jar-link join". Do not edit.\n'
        f'add rule inet cookie_jar services_out meta skuid "{USER}" {to}tcp dport {port} accept\n'
    )


def sdrctl(*arguments: str, text: str) -> subprocess.CompletedProcess[str]:
    """The radio platform's own program, as the user whose key it is and never as root."""
    return subprocess.run(  # nosec B603
        ["/usr/bin/python3", "-P", "-m", "cookie_jar_sdr.sdrctl", *arguments],
        input=f"{text}\n",
        capture_output=True,
        text=True,
        timeout=60,
        user=USER,
        group=USER,
        extra_groups=[],
        umask=0o077,
        cwd="/",
        env={
            "PATH": "/usr/bin",
            "PYTHONPATH": str(LIBRARY),
            "PYTHONDONTWRITEBYTECODE": "1",
            "SDR_STATE_DIR": str(STATE),
        },
    )


def why(done: subprocess.CompletedProcess[str]) -> str:
    said = done.stderr.strip().splitlines()
    return said[-1].removeprefix("sdrctl: ") if said else f"it ended with {done.returncode}"


def systemctl(*arguments: str) -> None:
    subprocess.run(["/usr/bin/systemctl", *arguments], check=True, timeout=60)  # nosec B603


def open_way(text: str | None) -> None:
    """Put this rule in place of the one before, or take it away."""
    if text is None:
        RULE.unlink(missing_ok=True)
    else:
        temporary = RULE.with_name(".link.new")
        temporary.write_text(text, encoding="ascii")
        temporary.chmod(0o644)
        os.replace(temporary, RULE)
    systemctl("reload", "cookie-jar-gateway-firewall.service")


def join(text: str) -> str:
    if KEY.exists():
        raise Refused("this gateway has joined already. First: sudo cookie-jar-link leave")
    asked = sdrctl("invitation", text=text)
    if asked.returncode:
        raise Refused(why(asked))
    host, _, port = asked.stdout.strip().partition(" ")
    open_way(rule(host, port))
    try:
        for left in reversed(range(TRIES)):
            done = sdrctl("join", text=text)
            if done.returncode != LATER or not left:
                break
            time.sleep(WAIT_S)
        if done.returncode:
            raise Refused(why(done))
    except BaseException:
        if not KEY.exists():
            open_way(None)
        raise
    systemctl("restart", SERVICE)
    return (
        f"Joined the app at {host}, port {port}.\n"
        "Now let this gateway in, in the app: Radio, Hardware, Machines."
    )


def leave() -> str:
    systemctl("stop", SERVICE)
    KEY.unlink(missing_ok=True)
    open_way(None)
    return "Parted. Remove this gateway in the app as well, so that its key opens nothing."


def status() -> str:
    if not KEY.exists():
        return "Not joined. See: sudo cookie-jar-link join"
    said = subprocess.run(  # nosec B603
        ["/usr/bin/journalctl", "--unit", SERVICE, "--lines", "1", "--output", "cat"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    last = re.sub(r"[^ -~]", "?", said.stdout.strip())[:200]
    return f"Joined. The last that was logged: {last or 'nothing'}"


def pasted() -> str:
    """The text, which is a secret and longer than a terminal passes on as a line."""
    if not sys.stdin.isatty():
        return sys.stdin.readline().strip()
    print("Paste the text from the app and press Enter. It is not shown:", flush=True)
    end = sys.stdin.fileno()
    before = termios.tcgetattr(end)
    quiet = termios.tcgetattr(end)
    quiet[3] &= ~(termios.ICANON | termios.ECHO)
    quiet[6][termios.VMIN], quiet[6][termios.VTIME] = 1, 0
    text = b""
    termios.tcsetattr(end, termios.TCSADRAIN, quiet)
    try:
        while not text.endswith((b"\n", b"\x04")) and (more := os.read(end, 4096)):
            text += more
    finally:
        termios.tcsetattr(end, termios.TCSADRAIN, before)
    return "".join(text.decode("ascii", "replace").rstrip("\x04").split())


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cookie-jar-link", description=__doc__.split("\n\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="whether this gateway has joined the app")
    actions.add_parser("join", help="join, with the text that the app makes")
    actions.add_parser("leave", help="forget the app, to join it or another one again")
    asked = parser.parse_args(arguments)
    if os.geteuid() != 0:
        print("This needs sudo.", file=sys.stderr)
        return 2
    try:
        if asked.action == "status":
            print(status())
        elif asked.action == "join":
            print(join(pasted()))
        else:
            print(leave())
    except Refused as reason:
        print(f"Refused: {reason}.", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("The app does not answer.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"{error.cmd[0]} failed with {error.returncode}.", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
