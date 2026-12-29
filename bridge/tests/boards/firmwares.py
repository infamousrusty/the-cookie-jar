"""The three firmwares, as far as the adapters speak to them."""

from __future__ import annotations

import json

from .board import Board


class GhostEsp(Board):
    """GhostESP 2.2.2's console: it echoes, colours and prompts, and has ``wdstream``."""

    PROMPT = "\x1b[1;32mghost\x1b[0m:/ $ "

    def __init__(self, *, version: str = "v2.2.2", streams: bool = True) -> None:
        super().__init__()
        self.version = version
        self.streams = streams
        self.running: str | None = None

    def restart(self) -> None:
        super().restart()
        self.running = None

    def command(self, line: str) -> None:
        self.print(line)  # the echo
        if line == "version":
            self.print(f"GhostESP {self.version} (esp32c5)\nBuild: Dec 1 2026 10:00:00")
        elif not self.streams:
            self.print(f"Unknown command: {line}")
        elif line == "wdstream status":
            self.print(
                f"WD:STATUS running={int(self.running is not None)} type={self.running or 'wifi'}"
                " interval=2000 channel=auto aps=0 bles=0 scans=0 ch=0 uptime=0m00s"
            )
        elif line == "wdstream stop":
            if self.running is None:
                self.print("WD:STATUS running=0 aps=0 bles=0")
            else:
                self.print("WD:END reason=stop")
            self.running = None
        elif line == "stop":
            if self.running == "clients":
                self.print("Station Scan Stopped. Found 0 stations.\nNo stations found.")
            elif self.running is not None:
                self.print("WD:END reason=stop")
            self.running = None
        elif line == "scansta":
            self.running = "clients"
            self.print("Using previously scanned AP list (1 APs).")
            self.print("Started Station Scan (Channel Hopping Enabled)...")
        elif line.startswith("wdstream start"):
            if self.running is not None:
                self.print("WD:ERROR error=already_running")
            else:
                self.running = "ble" if "-ble" in line else "wifi"
                self.print(f"WD:BEGIN type={self.running} interval=2000 channel=auto")
        self.print(self.PROMPT, end="")

    def hears_network(self, bssid: str, ssid: bytes, rssi: int, channel: int) -> None:
        self.print(
            f"WD:AP ts=12345 bssid={bssid} ssid_hex={ssid.hex()} rssi={rssi} ch={channel}"
            f" auth=WPA2_WPA3 hidden={int(not ssid)}"
        )

    def hears_client(self, address: str, bssid: str, ssid: str) -> None:
        self.print(
            f"New Station:\nStation: {address},\n     STA Vendor: Unknown,\n"
            f"     Associated AP: {ssid},\n     AP BSSID: {bssid},\n     AP Vendor: Unknown"
        )

    def hears_bluetooth(self, address: str, name: bytes, rssi: int) -> None:
        backwards = ":".join(reversed(address.split(":")))
        self.print(
            f"WD:BLE ts=12345 mac={backwards} name_hex={name.hex()} rssi={rssi} type=adv mfg=004C"
        )


class Listener(Board):
    """This project's own listener. It hears all the time and tells it when it is asked."""

    def __init__(self, *, chip: str = "esp32c6") -> None:
        super().__init__()
        self.chip = chip
        self.tells = False

    def restart(self) -> None:
        super().restart()
        self.tells = False

    def command(self, line: str) -> None:
        if line == "version":
            self.print(
                '{"schema":"cookiejar.lines","v":1,"t":"hello","fw":"cookiejar-listener",'
                f'"ver":"1.0.0","board":"{self.chip}","ms":7965,"session":"33b6f8732623f119"}}'
            )
        elif line in ("lines on", "lines off"):
            self.tells = line == "lines on"
            self.print("ok")
        elif line:
            self.print("error: unknown command, try help")

    def hears(self, line: str) -> None:
        if self.tells:
            self.print(line)


class Sniffer802154(Board):
    """Nordic's sample, or this project's firmware when it has an ``own`` version."""

    def __init__(self, *, own: str = "", old_scale: bool = False) -> None:
        super().__init__()
        self.own = own
        self.old_scale = old_scale
        self.channel = 11
        self.receiving = False
        self.visited: list[int] = []

    def restart(self) -> None:
        super().restart()
        self.channel, self.receiving = 11, False

    def command(self, line: str) -> None:
        word, _, value = line.partition(" ")
        if word == "sleep":
            self.receiving = False
        elif word == "receive":
            self.receiving = True
            self.visited.append(self.channel)
        elif word == "channel" and value:
            self.channel = int(value)
        elif word == "channel":
            self.print(str(self.channel))
        elif word == "version":
            self.print(self.own or "version: command not found")

    def hears(self, frame: bytes, dbm: int, quality: int = 200) -> None:
        if self.receiving:
            printed = dbm
            if self.old_scale:
                printed = int.from_bytes(bytes([dbm + 174]), signed=True)
            # Zephyr's shell clears the line before it prints one.
            said = f"received: {frame.hex()}0000 power: {printed} lqi: {quality} time: 15822687"
            self.print(f"\x1b[J\r{said}")


class EvilM5(Board):
    """Evil-M5 2.0's console: the scan of its menu, and one answer for each network."""

    def __init__(self, networks: list[tuple[str, str, int, int]] | None = None) -> None:
        super().__init__()
        self.networks = networks or []
        self.json = False
        self.module: str | None = None
        self.polls = 0
        self.stuck = False

    def restart(self) -> None:
        super().restart()
        self.json, self.module = False, None

    def command(self, line: str) -> None:
        word, _, value = line.partition(" ")
        if word == "json":
            self.json = value == "on"
            self.print(f"JSON {value}")
        elif word == "version":
            self.print(
                '{"fw":"V2 (V1-mirror)","year":2026}'
                if self.json
                else "Evil-Cardputer V2 (V1-mirror) 2026"
            )
        elif word == "state":
            if self.module == "Scan WiFi" and not self.stuck:
                self.polls += 1
                if self.polls > 1:
                    self.module = None
                    self.print("-------------------\nNear Wifi Network : ")
                    for i, (_, ssid, _, _) in enumerate(self.networks):
                        self.print(f"{i}: {ssid}")
                    self.print("-------------------\nWiFi Scan Completed \n-------------------")
            state = {"inMenu": self.module is None, "op": self.module is not None}
            self.print(json.dumps(state) if self.json else f"inMenu={int(self.module is None)}")
        elif word == "scan_wifi":
            self.module, self.polls = "Scan WiFi", 0
            self.print("[RUN] Scan WiFi")
        elif word == "home":
            self.module = None
            self.print("home")
        elif word == "detail_ssid":
            self._detail(int(value))

    def _detail(self, i: int) -> None:
        if i >= len(self.networks):
            self.print("detail_ssid: index out of range (run scan_wifi first)")
            return
        bssid, ssid, rssi, channel = self.networks[i]
        self.print(
            f"------Wifi-Info----\nSSID: {ssid or 'N/A'}\nChannel: {channel}\nSecurity: WPA/WPA2\n"
            f"Signal: {rssi} dBm\nMAC: {bssid}\n-------------------"
        )


class Marauder(Board):
    """ESP32 Marauder, as far as it is asked who it is. Repeats each line with a ``#``."""

    def __init__(self, *, version: str = "v1.22.0", answers: bool = True) -> None:
        super().__init__()
        self.version = version
        self.answers = answers  # False: before v1.17.0

    def restart(self) -> None:
        super().restart()
        self.print("\n\n--------------------------------\n")
        self.print("         ESP32 Marauder      \n")
        self.print(f"            {self.version}\n")
        self.print("       By: justcallmekoko\n")
        self.print("--------------------------------\n\n")
        self.print("> ", end="")

    def command(self, line: str) -> None:
        self.print("#" + line)
        word, *rest = line.split()
        if word == "protocolinfo" and self.answers and rest[:1] == ["--machine"]:
            self.print(
                f'@MARAUDER:{{"protocol":1,"tx":"{rest[1]}","command":"protocolinfo",'
                f'"status":"success","code":"OK","firmware":"{self.version}","capabilities":[]}}'
            )
        self.print("> ", end="")


class Bruce(Board):
    """Bruce 1.17: one command that says who it is, and an error for what it does not know."""

    def command(self, line: str) -> None:
        if line == "info":
            self.print("Bruce v1.17\n0a1b2c3\nSDK: v5.5.1\nMAC addr: 02:00:00:00:00:01")
            self.print("Wifi: not connected\nDevice: M5Stack Cardputer")
        else:
            self.print(f"ERROR: Command not found: {line}")
