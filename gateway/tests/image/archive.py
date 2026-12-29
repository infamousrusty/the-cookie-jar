"""A signed Debian archive with one small package, to try the unattended updates."""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from email.utils import formatdate
from pathlib import Path
from typing import Final

from vm import run

NAME: Final = "cookie-jar-update-test"
BEHIND: Final = 60  # seconds


class Archive:
    def __init__(self, base: Path) -> None:
        self.folder = base / "www"
        self._work = base / "work"
        self._work.mkdir()
        self._published = 0
        self._homes = [base / "right", base / "wrong"]
        for home in self._homes:
            home.mkdir(mode=0o700)
            self._gpg(
                home, "--passphrase", "", "--quick-generate-key", "archive", "ed25519", "sign", "0"
            )
        self.certificate, self.certificate_key = base / "tls.crt", base / "tls.key"
        run(
            *("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"),
            *("-nodes", "-days", "2", "-subj", "/CN=only for this test"),
            *("-addext", "subjectAltName=DNS:deb.debian.org"),
            *("-keyout", self.certificate_key, "-out", self.certificate),
        )
        self.public_key = self._gpg(self._homes[0], "--armor", "--export")

    @staticmethod
    def _gpg(home: Path, *arguments: str | Path) -> str:
        """All in the past: the machine's clock may be a little behind the one here."""
        now = time.strftime("%Y%m%dT%H%M%S", time.gmtime(time.time() - BEHIND))
        early = ("--faked-system-time", now)
        return run("gpg", "--homedir", home, "--batch", "--yes", *early, *arguments)

    def publish(self, version: str, *, other_key: bool = False) -> None:
        """Replace the archive's only package and sign the lists again."""
        shutil.rmtree(self.folder, ignore_errors=True)
        lists = self.folder / "dists/trixie-security/main/binary-amd64"
        pool = self.folder / "pool"
        for folder in (lists, pool):
            folder.mkdir(parents=True)

        tree = self._work / version
        (tree / "DEBIAN").mkdir(parents=True, exist_ok=True)
        about = (
            f"Package: {NAME}\nVersion: {version}\nArchitecture: all\n"
            "Maintainer: nobody <nobody@example.org>\nDescription: only for this test\n"
        )
        (tree / "DEBIAN/control").write_text(about)
        package = pool / f"{NAME}_{version}_all.deb"
        run("dpkg-deb", "--root-owner-group", "--build", tree, package)
        content = package.read_bytes()
        (lists / "Packages").write_text(
            about + f"Filename: pool/{package.name}\nSize: {len(content)}\n"
            f"SHA256: {hashlib.sha256(content).hexdigest()}\n"
        )

        listed = (lists / "Packages").read_bytes()
        release = self._work / "Release"
        release.write_text(
            "Origin: Debian\nLabel: Debian-Security\nSuite: stable-security\n"
            "Codename: trixie-security\nArchitectures: all amd64\nComponents: main\n"
            f"Date: {formatdate(time.time() - BEHIND, usegmt=True)}\nSHA256:\n"
            f" {hashlib.sha256(listed).hexdigest()} {len(listed)} main/binary-amd64/Packages\n"
        )
        target = self.folder / "dists/trixie-security/InRelease"
        self._gpg(self._homes[other_key], "--clearsign", "--output", target, release)
        # HTTP counts in whole seconds: two versions of the same second look like one.
        self._published = max(int(time.time()) - BEHIND, self._published + 1)
        os.utime(target, (self._published, self._published))
