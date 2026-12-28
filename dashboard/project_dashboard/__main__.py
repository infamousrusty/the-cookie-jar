"""Command line: collect, serve, export, sbom."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from . import build, export, sbom
from .settings import (
    DEFAULT_PROJECT_FILE,
    PACKAGE_DIR,
    Settings,
    SettingsError,
    load_project,
    load_settings,
)


def _default_state() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "cookie-jar-dashboard"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="project_dashboard", description=__doc__)
    parser.add_argument("--config", type=Path, help="this copy's settings (TOML)")
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT_FILE)
    parser.add_argument("--repo", type=Path, default=PACKAGE_DIR.parents[1], help="the clone")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collect", help="read every source once and keep the snapshot")
    commands.add_parser("serve", help="serve the dashboard and keep it fresh")
    page = commands.add_parser("export", help="write the last snapshot as one HTML file")
    page.add_argument("output", type=Path)
    page.add_argument(
        "--no-policy",
        action="store_true",
        help="leave the security policy out, for a host that sets its own",
    )
    bill = commands.add_parser("sbom", help="write the inventory as CycloneDX JSON")
    bill.add_argument("output", type=Path)
    return parser


def _run(arguments: argparse.Namespace, settings: Settings) -> int:
    project = load_project(arguments.project)
    if arguments.command == "serve":
        from . import server

        return server.run(arguments.repo, project, settings)
    if arguments.command == "collect":
        snapshot = asyncio.run(build.collect(arguments.repo, project, settings))
        build.save(snapshot, settings.state_dir)
        failed = [s for s in snapshot.sources if s.status != "ok"]
        for source in failed:
            print(f"{source.status:<12} {source.id}: {source.detail}")
        print(f"{len(snapshot.sources) - len(failed)} of {len(snapshot.sources)} sources read.")
        return 0
    if arguments.command == "sbom":
        snapshot = asyncio.run(build.collect(arguments.repo, project, settings))
        arguments.output.write_text(json.dumps(sbom.build(snapshot), indent=2) + "\n", "utf-8")
        return 0
    content = build.load(settings.state_dir)
    if content is None:
        print("There is no snapshot yet. Run “collect” first.", file=sys.stderr)
        return 1
    arguments.output.write_text(export.page(content, not arguments.no_policy), "utf-8")
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    arguments = _parser().parse_args()
    try:
        return _run(arguments, load_settings(arguments.config, _default_state()))
    except SettingsError as error:
        print(f"error: {error}", file=sys.stderr)
        return 78  # EX_CONFIG, as the bridge does


if __name__ == "__main__":
    raise SystemExit(main())
