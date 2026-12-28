"""Both settings files, and the credentials they lead to."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fakes import REPO, Network, project

from project_dashboard.collect.credentials import READ_ONLY, AppToken, authorise_with
from project_dashboard.collect.http import RawReply, SourceError
from project_dashboard.settings import (
    GitHubSettings,
    SettingsError,
    load_project,
    load_settings,
)


def write(folder: Path, text: str) -> Path:
    path = folder / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_without_a_file_it_listens_on_loopback_only(tmp_path: Path) -> None:
    settings = load_settings(None, tmp_path)
    assert settings.server.host == "127.0.0.1" and settings.server.loopback


def test_the_example_file_is_valid(tmp_path: Path) -> None:
    settings = load_settings(REPO / "dashboard" / "config.example.toml", tmp_path)
    assert settings.server.loopback


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ('[server]\nhost = "0.0.0.0"', "password_file"),
        ('[server]\nhost = "0.0.0.0"\npassword_file = "/x"', "behind_https_proxy"),
        (
            '[server]\nhost = "0.0.0.0"\npassword_file = "/x"\nbehind_https_proxy = true',
            "allowed_hosts",
        ),
        ('[server]\npasword_file = "/x"', "pasword_file"),
        ("[server]\nport = 70000", "port"),
        ('[server]\nport = "80"', "port"),
        ("[server]\nport = true", "port"),
        ("[server]\nrefresh_minutes = 1", "refresh_minutes"),
        ("[github]\napp_id = 5", "installation_id"),
        (
            '[github]\napp_id = 5\ninstallation_id = 6\nprivate_key_file = "/k"\ntoken_file = "/t"',
            "not both",
        ),
        ('token = "x"', "token"),
        ("not toml", "TOML"),
    ],
)
def test_a_setting_that_cannot_hold_is_refused_by_name(
    text: str, names: str, tmp_path: Path
) -> None:
    with pytest.raises(SettingsError, match=names):
        load_settings(write(tmp_path, text), tmp_path)


def test_the_project_file_fits_the_repository() -> None:
    """Each line that a service is recognised by is in its file, and each document exists."""
    facts = load_project()
    for service in facts.services:
        text = (REPO / service.file).read_text(encoding="utf-8")
        assert service.line in text, f"{service.name}: not in {service.file} any more"
    for path in (facts.roadmap, facts.backlog, facts.risks, facts.hardware):
        assert (REPO / path).is_file(), path
    workflows = "".join(
        p.read_text(encoding="utf-8") for p in (REPO / ".github" / "workflows").glob("*.yml")
    )
    for expected in facts.expected:
        assert expected.step in workflows and (REPO / expected.source).is_file()


@pytest.mark.parametrize(
    "text",
    [
        '[project]\nrepository = "x"\ntrunk = "dev"\nrelease_branch = "m"\n'
        'promotion = ["dev"]\nhuman = "h"',
        '[project]\nrepository = "a/b"',
        "[surprise]\nx = 1",
    ],
)
def test_a_wrong_project_file_is_refused(text: str, tmp_path: Path) -> None:
    with pytest.raises(SettingsError):
        load_project(write(tmp_path, text))


# --- Credentials ----------------------------------------------------------------------


def test_a_token_file_is_read_and_its_content_is_in_no_error(tmp_path: Path) -> None:
    file = tmp_path / "token"
    file.write_text("github_pat_made_up\n")
    authorise = authorise_with(GitHubSettings(token_file=str(file)), "a/b", Network())
    assert asyncio.run(authorise()) == "github_pat_made_up"
    with pytest.raises(SettingsError, match="missing"):
        authorise_with(GitHubSettings(token_file=str(tmp_path / "missing")), "a/b", Network())


def test_without_a_credential_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("DASHBOARD_GITHUB_TOKEN", raising=False)
    assert asyncio.run(authorise_with(GitHubSettings(), "a/b", Network())()) == ""


@pytest.fixture(scope="module")
def key(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    file = tmp_path_factory.mktemp("key") / "app.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out",
         str(file)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return file


TOKENS = "api.github.com/app/installations/6/access_tokens"


def test_an_app_asks_for_reading_one_repository_and_nothing_else(key: Path) -> None:
    granted = RawReply(
        201, {}, json.dumps({"token": "ghs_x", "expires_at": "2099-01-01T00:00:00Z"}).encode()
    )
    # The first request names permissions that the App was not given.
    network = Network({TOKENS: [RawReply(422, {}, b"{}"), granted]})
    settings = GitHubSettings(app_id=5, installation_id=6, private_key_file=str(key))
    token = AppToken(settings, project().repository, network)
    assert asyncio.run(token()) == "ghs_x"
    assert asyncio.run(token()) == "ghs_x"
    assert len(network.asked) == 2, "the token is kept until it is about to end"
    for _, _, _, body in network.asked:
        asked = json.loads(body or b"")
        assert asked["repositories"] == ["the-cookie-jar"]
        assert set(asked["permissions"].values()) == {"read"}
    assert json.loads(network.asked[1][3] or b"")["permissions"] == READ_ONLY
    claims = network.asked[0][2]["Authorization"].split(".")[1]
    told = json.loads(base64.urlsafe_b64decode(claims + "=="))
    assert told["iss"] == "5" and told["exp"] - told["iat"] <= 600


def test_refused_app_credentials_are_a_source_error(key: Path) -> None:
    network = Network({TOKENS: RawReply(401, {}, b'{"message": "words"}')})
    settings = GitHubSettings(app_id=5, installation_id=6, private_key_file=str(key))
    with pytest.raises(SourceError) as caught:
        asyncio.run(AppToken(settings, "a/b", network)())
    assert "words" not in caught.value.detail


def test_a_file_that_is_no_key_is_named(tmp_path: Path) -> None:
    file = tmp_path / "no.pem"
    file.write_text("nothing")
    settings = GitHubSettings(app_id=5, installation_id=6, private_key_file=str(file))
    with pytest.raises(SettingsError, match="private_key_file"):
        asyncio.run(AppToken(settings, "a/b", Network())())
