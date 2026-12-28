"""The two settings files: what is true of the project, and how this copy runs.

Both are checked field by field; an unknown key is an error, so that a typing
mistake in a security setting cannot pass as its default.
"""

from __future__ import annotations

import ipaddress
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

REPOSITORY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT_FILE = PACKAGE_DIR.parent / "project.toml"


class SettingsError(ValueError):
    """A settings file that cannot be used. The text is for whoever wrote the file."""


@dataclass(frozen=True)
class Service:
    name: str
    usage: str
    file: str
    line: str
    runtime: bool
    single_point: str = ""


@dataclass(frozen=True)
class Lifecycle:
    product: str
    cycle: str
    ends: str
    source: str


@dataclass(frozen=True)
class ExpectedFailure:
    """A job that ends red by design, so that nobody is sent to repair it."""

    workflow: str
    step: str
    reason: str
    source: str


@dataclass(frozen=True)
class Override:
    task: str
    reason: str
    owner: str = ""
    priority: str = ""


@dataclass(frozen=True)
class Thresholds:
    stale_pull_days: int = 14
    stale_branch_days: int = 10
    recent_days: int = 14
    stale_data_hours: int = 24
    quiet_release_months: int = 24
    recurring_failures: int = 3


@dataclass(frozen=True)
class Project:
    repository: str
    trunk: str
    release_branch: str
    promotion: tuple[str, ...]
    human: str
    claude_branch_prefix: str = "claude/"
    order_issue: int = 0
    roadmap: str = ""
    backlog: str = ""
    risks: str = ""
    hardware: str = ""
    thresholds: Thresholds = field(default_factory=Thresholds)
    services: tuple[Service, ...] = ()
    lifecycles: tuple[Lifecycle, ...] = ()
    overrides: tuple[Override, ...] = ()
    expected: tuple[ExpectedFailure, ...] = ()

    @property
    def web(self) -> str:
        return f"https://github.com/{self.repository}"

    def file_url(self, path: str, line: int = 0) -> str:
        return f"{self.web}/blob/{self.trunk}/{path}" + (f"#L{line}" if line else "")


@dataclass(frozen=True)
class ServerSettings:
    host: str = "127.0.0.1"
    port: int = 8765
    refresh_minutes: int = 30
    password_file: str = ""
    behind_https_proxy: bool = False
    allowed_hosts: tuple[str, ...] = ()

    @property
    def loopback(self) -> bool:
        if self.host == "localhost":
            return True
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return False


@dataclass(frozen=True)
class GitHubSettings:
    token_file: str = ""
    app_id: int = 0
    installation_id: int = 0
    private_key_file: str = ""


@dataclass(frozen=True)
class Settings:
    state_dir: Path
    server: ServerSettings = field(default_factory=ServerSettings)
    github: GitHubSettings = field(default_factory=GitHubSettings)


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise SettingsError(f"{path}: cannot be read ({error.strerror})") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise SettingsError(f"{path}: not valid TOML ({error})") from error


def _make(kind: type[Any], table: Any, where: str) -> Any:
    """Build a dataclass from a TOML table: known keys only, each of its field's type."""
    if not isinstance(table, dict):
        raise SettingsError(f"{where}: must be a table")
    known = {f.name: f for f in fields(kind)}
    values: dict[str, Any] = {}
    for key, value in table.items():
        if key not in known:
            raise SettingsError(f"{where}.{key}: unknown setting")
        wanted = str(known[key].type)
        if wanted.startswith("tuple[str"):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise SettingsError(f"{where}.{key}: must be a list of texts")
            value = tuple(value)
        elif type(value).__name__ != wanted:
            raise SettingsError(f"{where}.{key}: must be of type {wanted}")
        values[key] = value
    try:
        return kind(**values)
    except TypeError as error:
        raise SettingsError(f"{where}: a required setting is missing ({error})") from error


def load_project(path: Path = DEFAULT_PROJECT_FILE) -> Project:
    data = _read(path)
    lists = {
        "service": Service,
        "lifecycle": Lifecycle,
        "override": Override,
        "expected_failure": ExpectedFailure,
    }
    for key in data:
        if key not in {"project", "thresholds", *lists}:
            raise SettingsError(f"{path.name}: unknown table [{key}]")
    built = {
        key: tuple(_make(kind, row, f"{key}[{i}]") for i, row in enumerate(data.get(key, [])))
        for key, kind in lists.items()
    }
    table = dict(data.get("project", {}))
    if {"thresholds", "services", "lifecycles", "overrides", "expected"} & set(table):
        raise SettingsError("project: that setting has a table of its own")
    project = _make(
        Project,
        table,
        "project",
    )
    if not REPOSITORY.match(project.repository):
        raise SettingsError("project.repository: must be owner/name")
    thresholds = _make(Thresholds, data.get("thresholds", {}), "thresholds")
    if any(getattr(thresholds, f.name) < 1 for f in fields(thresholds)):
        raise SettingsError("thresholds: every value must be at least 1")
    for override in built["override"]:
        if override.owner not in {"", "claude", "me"}:
            raise SettingsError(f"override {override.task}: owner must be claude or me")
        if override.priority not in {"", "critical", "high", "medium", "low"}:
            raise SettingsError(f"override {override.task}: unknown priority")
    return Project(
        **{
            **{f.name: getattr(project, f.name) for f in fields(Project)},
            "thresholds": thresholds,
            "services": built["service"],
            "lifecycles": built["lifecycle"],
            "overrides": built["override"],
            "expected": built["expected_failure"],
        }
    )


def load_settings(path: Path | None, default_state: Path) -> Settings:
    data = _read(path) if path else {}
    for key in data:
        if key not in {"state_dir", "server", "github"}:
            raise SettingsError(f"{key}: unknown setting")
    state = data.get("state_dir", str(default_state))
    if not isinstance(state, str) or not state:
        raise SettingsError("state_dir: must be a path")
    server = _make(ServerSettings, data.get("server", {}), "server")
    github = _make(GitHubSettings, data.get("github", {}), "github")
    if not 1 <= server.port <= 65535:
        raise SettingsError("server.port: must be 1 to 65535")
    if not 5 <= server.refresh_minutes <= 1440:
        raise SettingsError("server.refresh_minutes: must be 5 to 1440")
    if not server.loopback and not (server.password_file and server.behind_https_proxy):
        raise SettingsError(
            "server.host: an address other than loopback needs password_file, and "
            "behind_https_proxy = true once a reverse proxy in front of it speaks HTTPS"
        )
    if not server.loopback and not server.allowed_hosts:
        raise SettingsError("server.allowed_hosts: name the host the reverse proxy serves")
    app = (github.app_id, github.installation_id, github.private_key_file)
    if any(app) and not all(app):
        raise SettingsError(
            "github: a GitHub App needs app_id, installation_id and private_key_file"
        )
    if any(app) and github.token_file:
        raise SettingsError("github: use either the GitHub App or token_file, not both")
    return Settings(Path(state), server, github)


def read_secret(path: str, what: str) -> str:
    """A credential from its file. The error names the file and never its content."""
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"{what}: {path} cannot be read") from error
    if not value:
        raise SettingsError(f"{what}: {path} is empty")
    return value
