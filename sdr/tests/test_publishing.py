"""What ``sdr-images.yml`` does with the images, with stand-ins for Skopeo and Docker, whose
registry is a folder. What the real ones do was tried by hand with a registry; signing runs on
GitHub alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "sdr-images.yml"
PUBLISH = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["publish"]
(SCRIPT,) = (step["run"] for step in PUBLISH["steps"] if step.get("id") == "index")
IMAGE = "ghcr.io/somebody/cookie-jar-sdr-agent"

#: Both programs in one. "REGISTRY" has a file for each name, and "FAILING" names one that
#: cannot be read the first time.
STAND_IN = """\
import hashlib, json, os, sys
from pathlib import Path
registry, words = Path(os.environ["REGISTRY"]), sys.argv[1:]
def place(name):
    return registry / name.replace("/", "_")
def read(name):
    failed = registry / "failed"
    if name == os.environ.get("FAILING") and not failed.exists():
        failed.touch()
        sys.exit("ERROR: unexpected status 503")
    if not place(name).exists():
        sys.exit(f"ERROR: {name}: not found")
    return place(name).read_bytes()
def note(*what):
    with open(registry / "log", "a") as log: print(*what, file=log)
if words[:2] == ["inspect", "--raw"]:
    sys.stdout.buffer.write(Path(words[2].removeprefix("oci-archive:")).read_bytes())
elif words[0] == "copy":
    source, target = words[-2].removeprefix("oci-archive:"), words[-1].removeprefix("docker://")
    place(target).write_bytes(Path(source).read_bytes())
    note("pushed", target)
elif words[:3] == ["buildx", "imagetools", "inspect"]:
    raw = read(words[3])
    print(json.dumps({"digest": "sha256:" + hashlib.sha256(raw).hexdigest(), **json.loads(raw)}))
elif words[:3] == ["buildx", "imagetools", "create"]:
    name = words[words.index("--tag") + 1]
    sources = words[words.index("--tag") + 2 :]
    entries = [entry for one in sources for entry in json.loads(read(one))["manifests"]]
    place(name).write_text(json.dumps({"manifests": entries}))
    note("tagged", name)
else:
    sys.exit(f"unknown: {words}")
"""


class Registry:
    def __init__(self, folder: Path) -> None:
        self.folder, self.place = folder, folder / "registry"
        self.place.mkdir()
        (folder / "bin").mkdir()
        (folder / "program.py").write_text(STAND_IN)
        for name in ("skopeo", "docker"):
            program = folder / "bin" / name
            program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{folder}/program.py" "$@"\n')
            program.chmod(0o755)

    def build(self, arch: str, content: str = "") -> str:
        """What the machine of this kind hands on: an archive, and its digest."""
        layer = hashlib.sha256((arch + content).encode()).hexdigest()
        archive = self.archive(arch)
        archive.parent.mkdir(exist_ok=True)
        archive.write_text(json.dumps({"manifests": [{"digest": f"sha256:{layer}"}]}))
        return f"sha256:{hashlib.sha256(archive.read_bytes()).hexdigest()}"

    def archive(self, arch: str) -> Path:
        return self.folder / f"sdr-images-{arch}" / "agent.tar"

    def publish(self, amd64: str, arm64: str, *, version: str = "1.2.3", failing: str = ""):
        """The exit code, what it said, and what it hands on to be signed."""
        output = self.folder / "output"
        output.write_text("")
        done = subprocess.run(
            ["bash", "-e", "-c", SCRIPT],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{self.folder}/bin:{os.environ['PATH']}",
                "REGISTRY": str(self.place),
                "FAILING": failing,
                "BUILDS": str(self.folder),
                "AMD64": json.dumps({"agent": amd64, "web": "sha256:0"}),
                "ARM64": json.dumps({"agent": arm64, "web": "sha256:0"}),
                "TARGET": "agent",
                "OWNER": "Somebody",
                "VERSION": version,
                "REVISION": "0" * 40,
                "RUNNER_TEMP": str(self.folder),
                "GITHUB_OUTPUT": str(output),
                "GITHUB_REPOSITORY": "somebody/repository",
            },
        )
        return done.returncode, done.stdout + done.stderr, output.read_text()

    @property
    def log(self) -> list[str]:
        log = self.place / "log"
        return [line.split()[0] for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def registry(tmp_path):
    return Registry(tmp_path)


def test_nothing_of_the_repository_runs_where_images_are_published():
    used = [step["uses"] for step in PUBLISH["steps"] if "uses" in step]
    assert used
    assert not [name for name in used if name.startswith("./") or "checkout" in name]
    assert "build" not in "".join(name for name in used if name.startswith("docker/"))


def test_one_name_for_both_builds_and_a_second_run_changes_nothing(registry):
    builds = registry.build("amd64"), registry.build("arm64")
    code, said, first = registry.publish(*builds)
    assert code == 0, said
    image, digest = first.splitlines()
    assert image == f"image={IMAGE}"
    assert digest.startswith("digest=sha256:")
    assert registry.log == ["pushed", "pushed", "tagged"]
    code, _, again = registry.publish(*builds)
    assert (code, again) == (0, first)
    assert registry.log.count("tagged") == 1


def test_a_name_that_has_something_else_stays_and_is_not_signed(registry):
    amd64 = registry.build("amd64")
    assert registry.publish(amd64, registry.build("arm64"))[0] == 0
    code, said, handed_on = registry.publish(amd64, registry.build("arm64", "another"))
    assert (code, handed_on) == (1, "")
    assert "is not what this run has built" in said
    assert registry.log.count("tagged") == 1


def test_an_archive_that_was_changed_after_the_build_is_not_pushed(registry):
    builds = registry.build("amd64"), registry.build("arm64")
    registry.archive("arm64").write_text("{}")
    code, said, handed_on = registry.publish(*builds)
    assert (code, handed_on) == (1, "")
    assert "is not the image that was tested" in said
    assert registry.log == []


@pytest.mark.parametrize("digest", ["", "null", "sha256:0", "latest"])
def test_a_build_without_a_digest_is_not_pushed(registry, digest):
    amd64, _ = registry.build("amd64"), registry.build("arm64")
    code, said, handed_on = registry.publish(amd64, digest)
    assert (code, handed_on) == (1, "")
    assert "Not a digest" in said
    assert registry.log == []


@pytest.mark.parametrize("broken", [0, 1, None])
def test_without_an_answer_of_the_registry_nothing_gets_a_name(registry, broken):
    builds = registry.build("amd64"), registry.build("arm64")
    name = f"{IMAGE}:1.2.3" if broken is None else f"{IMAGE}@{builds[broken]}"
    code, _, handed_on = registry.publish(*builds, failing=name)
    assert (code, handed_on) == (1, "")
    assert "tagged" not in registry.log
    assert registry.publish(*builds)[0] == 0


@pytest.mark.parametrize("version", ["latest", "v1.2.3", "1.2", "1.2.3 x", ""])
def test_a_name_is_a_version(registry, version):
    builds = registry.build("amd64"), registry.build("arm64")
    assert registry.publish(*builds, version=version)[0] == 1
    assert registry.log == []
