---
status: accepted
date: 2026-12-14
deciders: infamousrusty
---

# 0009. Promote by fast-forward from a single trunk

## Context and problem statement

The repository has three long-lived branches: `dev`, `staging` and `main`.
Squash is the only merge method allowed, commits must be signed, and
release-please derives versions and the changelog from Conventional Commits on
the branch it releases from. Moving a change from one branch to the next by
pull request would squash it into a new commit each time: a different SHA on
every branch, the per-change commit history collapsed into "promote" commits,
and branches that diverge from one another.

## Decision drivers

- A commit's CI results are keyed by its SHA. Promotion should move the tested
  commit, not create an untested copy of it.
- release-please must see the real Conventional Commits.
- `staging` and `main` must not be writable by an ordinary push.
- Every step must be recoverable by a solo maintainer.

## Considered options

- Promote with pull requests between the branches (squash-merged).
- Allow merge commits for promotion pull requests only.
- Make `dev` the trunk and move `staging` and `main` by fast-forward only,
  through a workflow.

## Decision outcome

Chosen option: `dev` is the trunk, and `staging` and `main` are fast-forward
mirrors of it. Feature pull requests squash into `dev`. The **Promote**
workflow fast-forwards `dev → staging` and `staging → main`, refusing anything
that is not a fast-forward and anything whose commit has not passed `dev`'s
required checks. It authenticates as a dedicated GitHub App that is the bypass
actor on the `staging` and `main` rulesets, with a token minted per run and
scoped to that direction. Promotion to `main` additionally needs Code Owner
approval of a promotion pull request, which exists to carry the approval and is
never merged.

The release pull request targets `dev` like any other change. The release is
cut when its merge commit reaches `main` by promotion.

### Consequences

- Good: the three branches hold the same commits with the same SHAs. A commit
  arrives on `main` with the check results it earned on `dev`.
- Good: no back-merge after a release, and nothing to forget to sync.
- Good: the changelog is built from the actual changes.
- Bad / trade-off: a fast-forward is a direct push, so an identity has to be
  able to bypass the branch rules. That identity is the App, and the workflow's
  own checks (fast-forward only, green commit, approval) are the gate.
- Bad / trade-off: pressing Merge on a promotion pull request squashes it,
  forks `main` from `dev` and deletes `staging` as the merged head branch. This
  happened on 2026-12-14. The promotion pull request is now opened as a draft
  marked "approve only", and the recovery is a runbook.
- Bad / trade-off: Promote runs from `main`, so a change to the promotion
  workflow takes effect only once it has itself been promoted.
- Security impact: the workflow definition that runs is the reviewed copy on
  `main`. Read-only queries use the default workflow token; only the
  fast-forward push and the promotion pull request use the App token.

## More information

- [Governance](../../security/governance.md) §1 (model), §1a (App setup), §1b
  (recovering a broken mirror), §4 (release)
- `.github/workflows/promote.yml`, `.github/workflows/release-please.yml`
