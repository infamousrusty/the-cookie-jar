# Add-on image publishing

How the Home Assistant app (add-on) image is published, which credentials that
takes, how to verify a published image, and what to do when something goes
wrong. The decisions and their trade-offs are recorded in
[ADR-0012](../architecture/decisions/0012-publish-signed-add-on-images-to-ghcr-from-the-release-workflow.md)
(publishing) and
[ADR-0013](../architecture/decisions/0013-install-the-add-on-from-the-published-image.md)
(installing from the image).

Publishing is controlled by the repository variable `PUBLISH_ADDON_IMAGE`,
which must be `true`. The add-on's manifest names the published image, so the
release workflow **will not publish a release** while the variable is anything
else: see [How a host gets the image](#how-a-host-gets-the-image).

**Decisions (2026-12-14):** publish to GHCR with each release, no Docker Hub
mirror. The repository became public the same day; the GHCR package is public
and the Supervisor pulls the image.

## What is published

| Item | Value |
| --- | --- |
| Image | `ghcr.io/infamousrusty/the-cookie-jar-addon:<version>` |
| Content | One multi-arch index: `linux/amd64` and `linux/arm64` (Home Assistant `amd64` and `aarch64`) |
| Tag | Exactly `version` from `addon/config.yaml` (for example `1.0.0-alpha.2`). No `latest`. |
| Signature | Cosign keyless, over the index digest |
| In the index | Per platform: SLSA provenance (`mode=max`) and an SPDX SBOM, as BuildKit attestations |
| GitHub attestation | Build provenance, stored with the image and in the repository's attestations |
| Optional mirror | `docker.io/<namespace>/the-cookie-jar-addon:<version>`, the same digest |

## How a host gets the image

`repository.yaml` at the repository root makes this repository an app
repository, and `addon/config.yaml` declares
`image: ghcr.io/infamousrusty/the-cookie-jar-addon`. The Supervisor reads the
manifest from `main` and pulls `<image>:<version>` without credentials, so the
package has to be **public**.

Three things follow from that.

- **The release is held unless the image will be pushed.** Before the release
  is tagged, the `artefacts` job checks that the manifest's image is the name
  the workflow publishes and that `PUBLISH_ADDON_IMAGE` is `true`. If either
  fails, the release stays a draft with no tag. Set the variable (or fix the
  name by pull request) and release again.
- **There is a gap after each release.** The manifest on `main` names the new
  version as soon as the release is promoted; the image is pushed once the
  release job has finished and both architectures have been built, tested and
  scanned, which takes tens of minutes. An install or update in that gap fails
  on the pull and works when retried.
- **A failed image job leaves a release without its image** until **Re-run
  failed jobs** completes. Check the release run to the end.

The release bundle is the other install path. Its manifest has no `image:` key
(`scripts/stage_addon.sh --bundle` removes it), so the Supervisor builds the
image on the host from the bundled Dockerfile.

## How it runs

The jobs are in `.github/workflows/release-please.yml` and run only after the
`artefacts` job has tagged and published the release. That job carries the
release's one approval (`production` environment); the image jobs run in the
`release-image` environment, which is limited to `main` and asks nobody. A
failure here cannot block or change a release; **Re-run failed jobs** resumes
it, and until it has the release's image is missing.

1. **`addon-image`** (one per architecture). Checks out the released commit and
   runs `.github/actions/addon-image`, the same action CI runs on every pull
   request: build, start against a real broker, run the bridge tests on the
   image's interpreter, scan with Trivy. Only then is that build pushed to GHCR
   **by digest**, with provenance and SBOM. No tag exists yet.
2. **`addon-image-index`**. Assembles the multi-arch index from the two digests
   (never from tags), checks that the index references exactly the manifests
   this run built, tags it with the version, signs the index digest, and
   verifies the signature with the identity a consumer would use.
3. **`addon-image-dockerhub`** (optional). Verifies the GHCR signature, copies
   the index to Docker Hub by digest, checks the digest is unchanged, and signs
   the copy.

A version tag is written once. If a re-run finds the tag already present it
leaves it alone, and it signs only if the tag holds this run's build.

## Credentials

| Operation | Identity | Stored |
| --- | --- | --- |
| Push to GHCR | The workflow token, `packages: write` on the image jobs only | No |
| Sign | The job's OIDC token, exchanged for a short-lived Sigstore certificate | No |
| GitHub attestation | The same OIDC token, `attestations: write` | No |
| Push to Docker Hub | A Docker OIDC connection (organisations on Team or Business), or a personal access token | Only the token |

No personal access token is used for GHCR. The Docker Hub credential is the only
secret that can exist, and only if the mirror is enabled with a token.

## Owner set-up

None of this can be done from a pull request.

### Create the image environment

**Settings → Environments → New environment**: `release-image`, with
**Deployment branches and tags → Selected** → `main` only. No reviewers, no
wait timer, no secrets. Create it before the first release that uses it: a
missing environment is created on first use with no restriction at all.

### Switch publishing on

**Settings → Secrets and variables → Actions → Variables → New repository
variable**: `PUBLISH_ADDON_IMAGE` = `true` (letter case is ignored). With any
other value, or no variable, no image is pushed and a release whose manifest
declares the image is held as a draft.

Two things to know:

- A package that a workflow creates with the workflow token takes the
  **visibility and permissions of the repository the workflow runs in**. This
  repository is public, so the package was public from its first push
  (`1.0.0-alpha.2`, 2026-12-15), with no owner step, and a public package
  cannot be made private again. A package first pushed with a personal token
  is created private instead, which is one more reason never to push this one
  by hand.
- Keyless signing records the repository name, the workflow path, the ref, the
  commit SHA and the run URL in Sigstore's **public** transparency log. The
  entry is permanent. No source code is recorded.

### After the first publish (GHCR)

On the package's settings page (profile → **Packages** → the package →
**Package settings**):

1. The linked repository is `infamousrusty/the-cookie-jar`.
2. **Manage Actions access** lists only `the-cookie-jar`. Lower its role from
   Admin to **Write** if the selector offers it: Admin also allows deleting
   versions.
3. **Inherit access from source repository** stays on.
4. Visibility reads **Public**. Nothing sets it by hand: it came from the
   repository when the workflow created the package. Confirm with a pull that
   is not signed in, and verify the image
   ([Verifying an image](#verifying-an-image)).
5. Never run a "delete untagged versions" clean-up on this package. The
   platform images, attestations and signatures are untagged or carry digest
   tags; deleting them breaks the release tag.

Do not push this package by hand before the workflow has: the workflow token
cannot write to a package that exists but is not connected to the repository.

### Docker Hub mirror (optional)

A Docker **personal** access token cannot be limited to one repository: it has
one permission level across every repository the account can reach. Only a
Docker organisation (Team or Business plan, or the Docker-Sponsored Open Source
programme) can scope access to one repository, with an organisation access
token or, better, an OIDC connection that needs no stored secret.

1. Turn on two-factor authentication for the Docker account.
2. Create the repository by hand, choose its visibility deliberately (a public
   repository publishes the bridge source), and set **Settings → General → Tag
   mutability settings** to **All tags are immutable**.
3. Create the credential:
   - **OIDC connection** (organisation): subject claim
     `repo:infamousrusty/the-cookie-jar:environment:dockerhub` (a job that
     uses an environment presents the environment, not the branch, as its
     subject; the environment's own rule limits it to `main`). Note the
     connection ID.
   - **Personal access token**: expiry **90 days** (the default is never),
     permission **Repo Read & Write** (not Delete), Cloud Sandboxes access off.
4. In this repository create the environment **`dockerhub`** with
   **Deployment branches and tags → Selected** → `main` only. Add to it:
   - variable `DOCKERHUB_USERNAME` (the Docker ID or organisation namespace);
   - for a token: secret `DOCKERHUB_TOKEN`;
   - for OIDC: variable `DOCKERHUB_OIDC_CONNECTION_ID`, and no secret.
5. Add the **repository** variable `DOCKERHUB_IMAGE` =
   `docker.io/<namespace>/the-cookie-jar-addon`. Its presence switches the
   mirror on.

The credential is in its own environment, not in `production`, so that it is
readable only by the mirror job, which builds nothing and runs no project code.

## Verifying an image

Needs `cosign` 3.x, `docker buildx` and `jq`. The package is public, so no
login is needed.

```sh
IMAGE=ghcr.io/infamousrusty/the-cookie-jar-addon
VERSION=1.0.0-alpha.6   # the release to check

# 1. Resolve the tag to a digest once; use the digest from here on.
DIGEST="$(docker buildx imagetools inspect "${IMAGE}:${VERSION}" \
  --format '{{json .Manifest}}' | jq -r '.digest')"

# 2. The signature: this repository's release workflow, on main.
cosign verify \
  --certificate-identity "https://github.com/infamousrusty/the-cookie-jar/.github/workflows/release-please.yml@refs/heads/main" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  "${IMAGE}@${DIGEST}"

# 3. The source commit the index names must be the release tag's commit.
docker buildx imagetools inspect "${IMAGE}@${DIGEST}" --raw |
  jq -r '.annotations["org.opencontainers.image.revision"]'
git rev-parse "v${VERSION}^{commit}"

# 4. Provenance and SBOM carried by the signed index.
docker buildx imagetools inspect "${IMAGE}@${DIGEST}" --format '{{json .Provenance}}'
docker buildx imagetools inspect "${IMAGE}@${DIGEST}" --format '{{json .SBOM}}'

# 5. The GitHub build provenance attestation, pinned to the same identity as
#    step 2, on a GitHub-hosted runner.
gh attestation verify "oci://${IMAGE}@${DIGEST}" \
  --repo infamousrusty/the-cookie-jar \
  --cert-identity "https://github.com/infamousrusty/the-cookie-jar/.github/workflows/release-please.yml@refs/heads/main" \
  --cert-oidc-issuer "https://token.actions.githubusercontent.com" \
  --source-ref refs/heads/main --deny-self-hosted-runners
```

Steps 2 and 5 must name the identity exactly: the release workflow
(`.github/workflows/release-please.yml`) of this repository, running on
`refs/heads/main`, with the GitHub Actions OIDC issuer. This is the
`SIGNER_IDENTITY` the release workflow itself verifies against before it
finishes, and the subject of the certificate in every published attestation
(checked on `1.0.0-alpha.6`). `-R` alone is not enough: it accepts an
attestation from any workflow or branch of the repository. A signature made by any other workflow,
repository or ref does not verify. The signature covers the index digest, and
the index pins every platform image, provenance statement and SBOM by digest,
so steps 3 and 4 read data the signature protects.

The Docker Hub copy has the same digest and its own signature: run step 2 with
the `docker.io/...` name and the same `DIGEST`.

The release assets carry the same build-provenance attestation and a GitHub
release attestation; the commands are in
`SECURITY.md`, section "Verifying a release".

The Supervisor does not verify signatures. Verification is for the maintainer
after each release and for anyone deciding whether to trust an image.

## Images of the radio platform

The [platform for radio receivers](../sdr/README.md) has five images of its own:
`ghcr.io/infamousrusty/cookie-jar-sdr` and the same name with `-agent`, `-decoders`, `-mqtt` and
`-web`. They are for people who run it with Docker; the app does not use them. The decision is in
[ADR-0065](../architecture/decisions/0065-deliver-the-platform-as-signed-images-with-https-of-its-own.md),
and how to use and verify them in
[Run it with Docker](../sdr/DOCKER_DEPLOYMENT.md#7-images-that-are-published).

| | |
| --- | --- |
| Switch | The repository variable `PUBLISH_SDR_IMAGES`, exactly `true`. A release does not wait for it, and does not fail without it |
| Workflow | `.github/workflows/sdr-images.yml`, called by `release-please.yml` once the release is out |
| Environment | `release-image` for the jobs that push, as for the app: only from `main`, without reviewers and without secrets |
| Order | For each architecture, in a job that cannot write to the registry: build, export, all tests in containers, Trivy. Then for each image, in a job that runs nothing of the tests and has no checkout of the repository: both builds by digest, one index, its tag (written once), the signature, the check of it, GitHub's attestation |
| Signed as | `https://github.com/infamousrusty/the-cookie-jar/.github/workflows/sdr-images.yml@refs/heads/main` |

To switch it on: **Settings → Secrets and variables → Actions → Variables**, `PUBLISH_SDR_IMAGES` =
`true`. The next release publishes them. Afterwards go through
[After the first publish](#after-the-first-publish-ghcr) for each of the five packages. If a job
fails, **Re-run failed jobs** goes on, for as long as the builds are kept (7 days): what is there with the same content stays, and a tag with
other content stops it. To stop publishing, delete the variable. For everything else the table of
[incidents](#revocation-and-incidents) holds here as well.

## Rotation

| Credential | Rotation |
| --- | --- |
| Workflow token, signing certificate | Nothing to rotate: issued per job, valid for minutes |
| Docker OIDC connection | Nothing to rotate. Review its ruleset when the workflow or default branch is renamed |
| Docker personal access token | Before its 90-day expiry: create the new token, replace the `DOCKERHUB_TOKEN` environment secret, confirm the next mirror run, then delete the old token. The expiry of an existing token cannot be edited |

A token that expires unnoticed fails the mirror job only; the release and the
GHCR image are unaffected.

## Revocation and incidents

**Stop publishing first.** Set `PUBLISH_ADDON_IMAGE` to anything but `true`
(and remove `DOCKERHUB_IMAGE`). No further image job can start, and because
the manifest declares the image, no further release can be published until the
variable is set again.

| Event | Steps |
| --- | --- |
| Docker Hub token leaked or suspected | Delete the token in Docker Home (Deactivate keeps it for inspection). Create a new one and replace the environment secret. Compare every tag's digest with GHCR and run verification step 2 on each; delete any tag or repository the workflow did not create. A Read & Write token reaches every repository the account manages, so check them all. |
| A workflow or action is suspected compromised | Stop publishing. The workflow token expired with its job, so there is nothing to revoke; the question is what it wrote. List the package versions against the releases, verify each tag (steps 2 and 3), and delete versions that do not verify. Review the run logs and the Actions pins changed since the last good release. |
| A faulty image was published | Release a repaired version and leave the image where it is: whoever restores a backup needs it ([withdrawing a release](governance.md#4d-withdrawing-a-release)). Never reuse the version number. |
| A harmful image was published (somebody else's code, or a secret in it) | A keyless signature cannot be revoked: the certificate has already expired and the log entry is permanent. Release a repaired version first, then delete the package version in GHCR and the tag on Docker Hub (immutable tags must be relaxed for that), and publish a security advisory naming the digest. A host that has the image already keeps running it, so the advisory says to update, and that a backup with that version cannot be restored any more. |
| GitHub or Docker account compromised | Regain the account, change the password, revoke sessions and re-enrol two-factor authentication. Review tokens, SSH keys, OAuth and GitHub Apps, the security log, the package's access list and the environments' secrets. Then treat it as "a workflow is suspected compromised". |
| A signature from this identity that no release explains | Someone ran the release workflow on `main`. Review pushes to `main` and the ruleset bypass list ([governance §2](governance.md)), then treat it as an account compromise. |
