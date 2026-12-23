# 13 — Branching and release management

## 1. Existing process (unchanged)

- Trunk `dev`; `staging` and `main` move by fast-forward Promote only
  (ADR-0009, `promote.yml`). Promotion PRs are approve-only, never merged.
- Squash merge into `dev`; strict up-to-date required checks.
- release-please on `dev` maintains the release PR; versions stay on the
  pre-release track `1.0.0-alpha.N`; merging the release PR and promoting cuts
  an immutable release, publishes a signed multi-arch GHCR image, SBOMs and
  provenance. Owner performs merges of release PRs and promotions.
- Feature branches: `claude/<topic>-<ts>` (agent) or any short-lived branch,
  one PR each.

## 2. Programme rules

| Rule | Detail |
| --- | --- |
| Target branch | `dev` for every programme PR |
| Branching | One short-lived branch per programme PR; stacked branches only for UI work that the owner has already allowed to stack |
| Merge strategy | Squash; Conventional Commit title (`feat(platform): …`, `feat(receiver): …`) for release-please |
| Review | Owner review; single-maintainer residual risk as recorded in the engineering standard |
| Required checks | As 12-testing §3 |
| Release grouping | Release after each "increment" (below); never cut a release with a half-landed increment that changes the manifest without its feature |
| User-visible | PR-04, PR-05, PR-06, PR-07, PR-08, PR-09, PR-10, PR-11, PR-12, PR-13 WPs |
| Coordinated release | Not needed: the integration is untouched. If a later change needs the integration, its HACS/Marketplace release must ship in the same version (version-sync test exists) |

## 3. Increments and versions

Current pre-release track continues (exact N depends on when #81 cuts
alpha.6).

| Increment | Contains | Release | User-visible outcome |
| --- | --- | --- | --- |
| I-0 Foundations | PR-01, PR-08 | alpha.N+1 | WiGLE/GeoJSON exports; internal contracts |
| I-1 Platform core | PR-02, PR-03, PR-04 | alpha.N+2 | Optional persistence of live Biscuit scans; no other behaviour change |
| I-2 Initial functional release | PR-05, PR-07, PR-10 | alpha.N+3 (tag "recon-1" in notes) | Marauder over USB, surveys, HA entities per device |
| I-3 Complete feature set | PR-09, PR-11, PR-06 (if ready) | alpha.N+4 | Full UI, HA location, GNSS, GhostESP |
| I-4 Production readiness | PR-12 + HIL records + DPIA sign-off + AppArmor | candidate for leaving alpha (existing roadmap trigger) | Stable 1.0.0 decision |
| I-5 Further firmwares (owner D6) | PR-13 WPs, each after its spike S4 | one per WP, any time after I-2 | Managed Bruce/Evil-M5/Piglet/M5PORKCHOP where an interface exists; import otherwise. Each WP's release notes carry the own-equipment attestation change (ADR-P15) |

Release notes for I-1 must instruct users to take a Supervisor backup first
(DB migration). Release notes for I-2 must explain the new serial access in
the manifest.

## 4. Feature flags

Only one runtime flag is introduced (`persist_live_observations`). Serial
devices are inert until bound, which is its own gate. No hidden flags.
