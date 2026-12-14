#!/usr/bin/env python3
"""Syntax-check every shell ``run:`` block in the GitHub Actions workflows.

A workflow whose script does not parse fails only when it runs. For a release
or promotion workflow that is the worst moment to find out: it is rarely run,
and it runs with the widest permissions in the repository. This gate hands each
``run:`` block to the shell's own parser (``bash -n``) so that a
stray ``esac``, an unclosed quote or an unterminated ``if`` fails the pull
request instead.

It is deliberately independent of actionlint's shellcheck integration, which is
the other control for this class of defect: actionlint lints ``run:`` blocks
only when it finds a shellcheck binary and is silent when it does not.

``${{ ... }}`` expressions are substituted by the runner before the shell sees
the script, so each one is replaced with an inert word before parsing.

Exit status: 0 = every block parses; 1 = at least one syntax error;
2 = the check could not run (no shell, unreadable workflow, nothing to check).
A gate that checked nothing must not pass, hence the last case.

Usage: ``python scripts/check_workflow_shell.py [ROOT]`` (default: the
repository root).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

_EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)
_PLACEHOLDER = "GHA_EXPR"
_SHELL_LINE = re.compile(r"line (\d+)")
_LINE_KEY = "__run_line__"
_BLOCK_KEY = "__run_block__"
# Shells whose scripts this gate parses. Both go through ``bash -n``: bash
# accepts a superset of POSIX sh, so a bashism in an ``sh`` block is not caught
# here (shellcheck's job), but a script that does not parse is.
_CHECKABLE = frozenset({"bash", "sh"})
_PARSE_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class RunBlock:
    """One ``run:`` script and where it came from."""

    path: Path
    where: str
    interpreter: str
    script: str
    line: int
    block_scalar: bool


@dataclass(frozen=True)
class Failure:
    """A ``run:`` block the shell refused to parse."""

    block: RunBlock
    line: int
    message: str


class _LineLoader(yaml.SafeLoader):
    """SafeLoader that records where each mapping's ``run`` value starts."""


def _construct_mapping(loader: _LineLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapping = dict(yaml.SafeLoader.construct_mapping(loader, node, deep=True))
    for key_node, value_node in node.value:
        if isinstance(value_node, yaml.ScalarNode) and key_node.value == "run":
            mapping[_LINE_KEY] = value_node.start_mark.line + 1
            mapping[_BLOCK_KEY] = value_node.style in ("|", ">")
    return mapping


_LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _default_shell(mapping: object) -> str | None:
    """Return ``defaults.run.shell`` of a workflow or job mapping, if set."""
    if not isinstance(mapping, dict):
        return None
    run = (mapping.get("defaults") or {}).get("run") or {}
    shell = run.get("shell") if isinstance(run, dict) else None
    return shell if isinstance(shell, str) else None


def _runs_on_windows(job: dict[Any, Any]) -> bool:
    return "windows" in str(job.get("runs-on", "")).lower()


def _steps(path: Path, where: str, steps: object, fallback: str) -> Iterator[RunBlock]:
    if not isinstance(steps, list):
        return
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or not isinstance(step.get("run"), str):
            continue
        declared = step.get("shell")
        name = step.get("name") or step.get("id") or f"#{index}"
        yield RunBlock(
            path=path,
            where=f"{where}, step '{name}'",
            interpreter=declared if isinstance(declared, str) else fallback,
            script=step["run"],
            line=int(step.get(_LINE_KEY, 1)),
            block_scalar=bool(step.get(_BLOCK_KEY, False)),
        )


def iter_run_blocks(path: Path) -> Iterator[RunBlock]:
    """Yield every ``run:`` block of a workflow or composite-action file."""
    # _LineLoader is a SafeLoader: only plain YAML types are constructed.
    loader = _LineLoader(path.read_text(encoding="utf-8"))
    try:
        document = loader.get_single_data()
    finally:
        loader.dispose()
    if not isinstance(document, dict):
        return
    jobs = document.get("jobs")
    if isinstance(jobs, dict):
        workflow_shell = _default_shell(document)
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            # GitHub's default: bash on Linux and macOS runners, pwsh on Windows.
            runner_default = "pwsh" if _runs_on_windows(job) else "bash"
            fallback = _default_shell(job) or workflow_shell or runner_default
            yield from _steps(path, f"job '{job_id}'", job.get("steps"), fallback)
    runs = document.get("runs")
    if isinstance(runs, dict) and runs.get("using") == "composite":
        # Composite actions must name a shell on every run step.
        yield from _steps(path, "composite action", runs.get("steps"), "bash")


def shell_family(shell: str) -> str:
    """Reduce a ``shell:`` value such as ``bash -e {0}`` to its program name."""
    parts = shell.split()
    return Path(parts[0]).name if parts else ""


def check(block: RunBlock, bash: str) -> Failure | None:
    """Parse one block with ``bash -n``; return the failure, if any."""
    script = _EXPRESSION.sub(_PLACEHOLDER, block.script)
    try:
        # Fixed argument vector and a resolved executable, no shell: the script
        # is data on stdin and ``-n`` reads it without executing anything.
        result = subprocess.run(
            ["bash", "-n"],
            executable=bash,
            input=script,
            capture_output=True,
            text=True,
            timeout=_PARSE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Failure(block, block.line, f"parser timed out after {_PARSE_TIMEOUT_SECONDS}s")
    if result.returncode == 0:
        return None
    message = " | ".join(line.strip() for line in result.stderr.splitlines() if line.strip())
    match = _SHELL_LINE.search(message)
    offset = int(match.group(1)) if match and block.block_scalar else 0
    return Failure(block, block.line + offset, message or f"exit status {result.returncode}")


def workflow_files(root: Path) -> list[Path]:
    """Workflow files plus any composite actions defined in the repository."""
    github = root / ".github"
    found = [
        *github.glob("workflows/*.yml"),
        *github.glob("workflows/*.yaml"),
        *github.glob("actions/**/action.yml"),
        *github.glob("actions/**/action.yaml"),
    ]
    return sorted(found)


def run(root: Path) -> int:
    """Check every ``run:`` block under ``root``; return the exit status."""
    files = workflow_files(root)
    if not files:
        print(f"error: no workflow files under {root / '.github'}", file=sys.stderr)
        return 2

    bash = shutil.which("bash")
    if bash is None:
        print("error: bash not found; cannot check workflow scripts", file=sys.stderr)
        return 2

    checked = 0
    skipped: list[RunBlock] = []
    failures: list[Failure] = []
    for path in files:
        try:
            blocks = list(iter_run_blocks(path))
        except (OSError, yaml.YAMLError) as exc:
            print(f"error: cannot read {path}: {exc}", file=sys.stderr)
            return 2
        for block in blocks:
            if shell_family(block.interpreter) not in _CHECKABLE:
                skipped.append(block)
                continue
            checked += 1
            failure = check(block, bash)
            if failure is not None:
                failures.append(failure)

    annotate = os.environ.get("GITHUB_ACTIONS") == "true"
    for failure in failures:
        relative = failure.block.path.relative_to(root)
        text = f"{failure.block.where}: {failure.message}"
        print(f"{relative}:{failure.line}: {text}")
        if annotate:
            print(f"::error file={relative},line={failure.line},title=Shell syntax::{text}")
    for block in skipped:
        print(f"note: not a POSIX shell, skipped: {block.path.relative_to(root)}: {block.where}")

    print(f"{checked} run block(s) checked in {len(files)} file(s); {len(failures)} failed.")
    if failures:
        return 1
    if checked == 0:
        print("error: no shell run blocks were found to check", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("root", nargs="?", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    return run(args.root.resolve())


if __name__ == "__main__":
    sys.exit(main())
