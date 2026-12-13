# Quality gates and vulnerability thresholds

Measurable acceptance criteria for changes and releases (§10 of the engineering
standard). These are the policy; the CI workflows are the enforcement.

## Finding → action

| Finding | Default action |
| --- | --- |
| Critical vulnerability | **Block** merge/release |
| High vulnerability | **Block** unless formally risk-accepted (see exceptions) |
| Medium vulnerability | Remediate, or document an approved, expiring exception |
| Low vulnerability | Track and remediate according to risk |
| Exposed secret | **Block immediately**; revoke and rotate |
| Failed unit test | **Block** |
| Failed required build / validation | **Block** |
| Formatting / lint failure | **Block** |
| Required static-analysis failure (Ruff, mypy, Bandit) | **Block** |
| Workflow security finding (actionlint, zizmor) | **Block** |
| Distribution-validation failure (hassfest/HACS/add-on) | **Block** |
| Unapproved licence (dependency) | **Block** release |
| Missing required provenance | **Block** release (once release automation lands) |

## Coverage

- Measured on the hardware-independent core; see
  [testing](../testing.md#coverage-policy).
- Track overall line coverage, branch coverage, new/changed-code coverage,
  critical-component coverage and regression coverage.
- Coverage must not rise by adding meaningless assertions.

## Security exceptions

An exception to any **block** above must be recorded (an issue labelled
`security-exception`) with:

- finding identifier and affected component;
- risk assessment and justification;
- compensating controls;
- responsible owner;
- **expiry date** and remediation plan.

Exceptions are time-limited and must never silently become permanent
exclusions. The scheduled scans surface exceptions approaching expiry.

## Current status against the standard

| Control | State |
| --- | --- |
| Secret scanning (Gitleaks) | ✅ active |
| Python SAST (Bandit) | ✅ active |
| Lint/format/type (Ruff, mypy) | ✅ active |
| Workflow security (actionlint, zizmor) | ✅ active |
| Dependency update automation (Dependabot) | ✅ active |
| Unit tests + coverage gate | ✅ active |
| HA distribution validation | ✅ active |
| Semgrep SAST | ✅ active |
| OSV-Scanner / Trivy dependency, config & secret audit | ✅ active |
| Parser fuzzing (Hypothesis, in CI) | ✅ active |
| Deeper fuzzing (Atheris harness) | ✅ scaffolded (run locally / isolated runner) |
| SBOM + build provenance + signing | ✅ in release pipeline |
| CodeQL / code-scanning SARIF | ⏳ gated — activates when public / GHAS on |
| Dependency Review Action | ⏳ gated — activates when public / GHAS on |

See `SECURITY.md` for the owner-action hardening checklist.
