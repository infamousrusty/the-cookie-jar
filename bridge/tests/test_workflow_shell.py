"""Guard: every workflow ``run:`` block parses, and the checker fails closed.

``scripts/check_workflow_shell.py`` is a CI gate (the *GitHub Actions
validation* job). These tests pin its behaviour: it must find the defect class
it exists for, must not trip on ``${{ }}`` expressions, and must refuse to pass
when it had nothing to check.
"""

import importlib.util
import pathlib
import sys
import textwrap
import types

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check_workflow_shell.py"


def _load() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("check_workflow_shell", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load()


def _repo(tmp_path: pathlib.Path, name: str, body: str) -> pathlib.Path:
    """Write one workflow (or action) file under a throwaway repository root."""
    target = tmp_path / ".github" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(textwrap.dedent(body), encoding="utf-8")
    return tmp_path


def test_repository_workflows_parse() -> None:
    assert checker.run(REPO) == 0


def test_stray_esac_is_reported_at_its_line(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(
        tmp_path,
        "workflows/bad.yml",
        """\
        on: push
        jobs:
          build:
            runs-on: ubuntu-latest
            steps:
              - name: classify
                run: |
                  case "${REF}" in
                    main) echo release ;;
                  esac
                  esac
        """,
    )
    assert checker.run(root) == 1
    out = capsys.readouterr().out
    # `run: |` is line 7, so the second `esac` (script line 4) is file line 11.
    assert ".github/workflows/bad.yml:11: job 'build', step 'classify'" in out
    assert "esac" in out


def test_unterminated_quote_in_single_line_run(tmp_path: pathlib.Path) -> None:
    root = _repo(
        tmp_path,
        "workflows/bad.yml",
        """\
        on: push
        jobs:
          build:
            runs-on: ubuntu-latest
            steps:
              - run: echo "unterminated
        """,
    )
    assert checker.run(root) == 1


def test_expressions_are_neutralised_before_parsing(tmp_path: pathlib.Path) -> None:
    # Unsubstituted, the quotes inside the expressions would not balance.
    root = _repo(
        tmp_path,
        "workflows/ok.yml",
        """\
        on: push
        jobs:
          build:
            runs-on: ubuntu-latest
            steps:
              - run: |
                  if [ "${{ github.event_name }}" = 'push' ]; then
                    echo ${{ format('it''s "{0}"', github.ref) }}
                  fi
                  echo "${{ toJSON(
                    github.event.inputs) }}"
        """,
    )
    assert checker.run(root) == 0


def test_shell_resolution_and_non_shell_steps(tmp_path: pathlib.Path) -> None:
    root = _repo(
        tmp_path,
        "workflows/mixed.yml",
        """\
        on: push
        defaults:
          run:
            shell: bash -e {0}
        jobs:
          py:
            runs-on: ubuntu-latest
            defaults:
              run:
                shell: python
            steps:
              - run: |
                  print("not shell: ) esac fi")
              - shell: bash
                run: echo checked
          inherit:
            runs-on: windows-latest
            steps:
              - run: echo "the workflow default beats the runner default"
        """,
    )
    _repo(
        tmp_path,
        "workflows/windows.yml",
        """\
        on: push
        jobs:
          win:
            runs-on: windows-latest
            steps:
              - run: Write-Output "pwsh by default ) esac"
        """,
    )
    workflows = root / ".github" / "workflows"
    mixed = list(checker.iter_run_blocks(workflows / "mixed.yml"))
    assert [checker.shell_family(b.interpreter) for b in mixed] == ["python", "bash", "bash"]
    windows = list(checker.iter_run_blocks(workflows / "windows.yml"))
    assert [checker.shell_family(b.interpreter) for b in windows] == ["pwsh"]
    # The python and pwsh blocks are skipped, not parsed as bash.
    assert checker.run(root) == 0


def test_composite_action_steps_are_checked(tmp_path: pathlib.Path) -> None:
    root = _repo(
        tmp_path,
        "actions/thing/action.yml",
        """\
        name: thing
        runs:
          using: composite
          steps:
            - shell: bash
              run: |
                if true; then
                  echo never closed
        """,
    )
    assert checker.run(root) == 1


def test_fails_closed_when_there_is_nothing_to_check(tmp_path: pathlib.Path) -> None:
    assert checker.run(tmp_path) == 2  # no workflow files at all
    root = _repo(
        tmp_path,
        "workflows/uses-only.yml",
        """\
        on: push
        jobs:
          build:
            runs-on: ubuntu-latest
            steps:
              - uses: actions/checkout@v4
        """,
    )
    assert checker.run(root) == 2  # files, but no shell block reached the parser


def test_unreadable_workflow_is_an_error_not_a_pass(tmp_path: pathlib.Path) -> None:
    root = _repo(tmp_path, "workflows/broken.yml", "jobs: [unclosed\n")
    assert checker.run(root) == 2
