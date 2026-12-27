# Contributing

Thanks for contributing to `the-cookie-jar`. This project follows a
security-first engineering standard; the same checks that run in CI can and
should be run locally before you open a pull request.

## Development setup

```bash
python -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
# Docs tooling (optional, only for docs work):
pip install --require-hashes -r requirements-docs.txt
```

`requirements-dev.txt` is a lock compiled for Python 3.12, the version CI
runs. It holds the tools and the bridge's and the receiver's runtime
dependencies.

The bridge targets **Python 3.12**. The Home Assistant integration runs on
whatever Python the current Home Assistant release ships.

## Run the checks locally

```bash
ruff check addon bridge custom_components scripts receiver tests           # lint
ruff format --check addon bridge custom_components scripts receiver tests  # formatting
mypy                                         # type analysis (bridge, receiver, installer)
bandit -r addon/install_integration.py addon/start_receiver.py bridge/biscuit_bridge custom_components/the_cookie_jar -c pyproject.toml
pytest --cov                                 # unit tests + coverage gate (MQTT tests need mosquitto installed)
yamllint --strict .                          # YAML
npx --yes markdownlint-cli2 "**/*.md"        # Markdown (or use your editor plug-in)
```

The integration is also tested inside a real Home Assistant core. That suite
needs its own environment, made by `scripts/ha_test_env.sh`; see
[docs/testing.md](docs/testing.md#running-locally).

GitHub Actions and shell scripts are validated in CI by actionlint, zizmor,
ShellCheck and shfmt (`--indent 2 --case-indent`). Install those tools if you
change workflows or scripts. Every workflow `run:` block must also parse; check
that locally with `python scripts/check_workflow_shell.py` (it needs only
`bash` and PyYAML).

## The vendored core must stay in sync

The core that both halves share (the files that `scripts/sync_core.sh` names) has a
single source of truth in `bridge/biscuit_bridge/`. The Home Assistant integration
vendors **byte-identical** copies under `custom_components/the_cookie_jar/core/`. After
changing any core module:

```bash
bash scripts/sync_core.sh
```

CI (`ci.yml`) and `bridge/tests/test_core_sync.py` fail if the copies drift.

## Brand images

The app's `addon/icon.png` and `addon/logo.png`, and the integration's
`custom_components/the_cookie_jar/brand/*.png`, are drawn by
`scripts/render_brand.py`, which also writes the SVG masters in
`assets/brand/`. Change the artwork in the script, never in the generated
files:

```bash
pip install cairosvg pillow   # image tooling, not part of requirements-dev.txt
python scripts/render_brand.py
```

The wordmarks need the Inter font installed; the script stops if it is not.
`bridge/tests/test_brand_assets.py` checks the committed sizes and that the SVG
masters match the script. The artwork is original to this project: do not use
the Biscuit vendor's logo or Home Assistant branding in it.

## Pull requests

- Keep PRs focused; write a clear description of the change and its rationale.
- All required status checks must pass (CI, Quality, Security, Home Assistant).
- Resolve every review conversation before merge.
- Security-sensitive paths (see `.github/CODEOWNERS`) require owner review.
- A green build does not prove correctness — include tests and reasoning.

## GitHub Actions pinning rule

Pin every third-party Action to a **full-length commit SHA**, with the version
in a trailing comment, never a floating `@main`/`@master` tag. Dependabot
proposes SHA bumps weekly; review the upstream diff before merging.

`home-assistant/actions/hassfest` publishes no tagged releases, so it is pinned
to a reviewed `master` commit; re-pin it (and update the date comment) when you
bump it.

The app image's Python dependencies are pinned in `addon/requirements.txt`, a
lock with a SHA-256 for every file, compiled from the version ranges in
`bridge/requirements.txt` and `receiver/requirements.txt`. Never edit it by
hand. After changing a range, or to take newer versions, run
`scripts/lock_addon.sh` (`--upgrade` moves every pin) on the image's Python
version, after `pip install --require-hashes -r requirements-lock-tool.txt`,
and commit the result with the change; the packaging tests fail while the lock
and the ranges disagree. The script asks PyPI only and skips anything uploaded
in the last 7 days.

The tools CI installs are locked the same way. In each pair below, edit the
first file and never the second, which `scripts/lock_tools.sh` generates:

| You edit | Generated lock | Installed by |
| --- | --- | --- |
| `requirements-dev.in` | `requirements-dev.txt` | every CI job that runs a Python tool, and contributors |
| `requirements-docs.in` | `requirements-docs.txt` | the docs build |
| `requirements-lock-tool.in` | `requirements-lock-tool.txt` | whoever regenerates a lock |
| `bridge/requirements.txt` | `bridge/requirements-lock.txt` | `bridge/Dockerfile` |

To add or move a tool, change its line in the `.in` file, run
`scripts/lock_tools.sh` and commit both files. The script needs Python 3.12
and the app image's Python (3.13), each with the pinned pip-tools; set
`PYTHON_CI` and `PYTHON_IMAGE` if they are not `python3.12` and `python3.13`.
`bridge/tests/test_tool_locks.py` fails while a lock and its input disagree,
or when a workflow installs anything without `--require-hashes`. If that test
fails on a Dependabot pull request, run `scripts/lock_tools.sh` on its branch
and commit the locks: the bridge's lock, for one, is not a pair that Dependabot
is known to recompile. The Home
Assistant test environments (`scripts/ha_test_env.sh`) are not locked: Home
Assistant resolves its components against its own constraints file when they
are installed.

Container images are pinned by tag **and digest**. Dependabot proposes bumps
for the base images in `addon/Dockerfile` and `bridge/Dockerfile`. Three pins it
cannot see are bumped by hand, tag and digest together:

- the test broker in `scripts/addon_smoke.sh` (`broker_image`; the registries
  in `broker_mirrors` are tried by the same digest, so check that each still
  serves it when you bump);
- in `.github/actions/addon-image/action.yml`, which builds the image in CI and
  for a release:
  - the BuildKit image (`driver-opts`), which builds the image that ships;
  - the BuildKit Syft scanner (`sbom: generator=`), which writes the SBOM
    attached to a published image.

Read the new digest from the registry rather than from a web page, for example
`docker buildx imagetools inspect <image>:<tag>`, and let the `Add-on image`
jobs prove the bump.

## Architecture Decision Records (ADRs)

Significant architectural or security-relevant decisions are recorded as ADRs
under `docs/architecture/decisions/` using the MADR format. To propose one:

```bash
python scripts/adr.py new "Short decision title"   # creates the next NNNN-*.md
# edit the new file, fill in Context / Decision / Consequences
python scripts/adr.py index                         # regenerate the index
```

CI (`docs.yml`) runs `python scripts/adr.py check`, which fails if any ADR is
malformed or the index is stale. Regenerate and commit the index with your ADR.

## Fuzzing the parser

`parse_line` consumes untrusted device output, so it must never raise. Two
layers guard that:

```bash
# Property-based, runs in CI every PR:
python -m pytest bridge/tests/test_parser_fuzz.py -q

# Deeper, coverage-guided (local / isolated runner; needs a clang toolchain):
pip install atheris
python bridge/tests/fuzz/fuzz_parser.py -atheris_runs=1000000
```

Add any crash-inducing input Hypothesis or Atheris finds to
`bridge/tests/test_parser_fuzz.py` as a regression.

## Security

- **Never commit secrets.** Real keys, certs and `*.toml`/`secrets.yaml` are
  git-ignored; Gitleaks scans history in CI. A leaked credential must be
  rotated, not just deleted.
- The offensive-command surface is **gated**: master switch (default off),
  explicit per-invocation confirmation, and mandatory audit logging. Do not
  weaken these controls or enable attack commands by default. See
  `docs/security.md` and `docs/legal-compliance.md`.
- Report vulnerabilities privately — see `SECURITY.md`.
