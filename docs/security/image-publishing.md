# Add-on image publishing

How the Home Assistant app (add-on) image is published, which credentials that
takes, how to verify a published image, and what to do when something goes
wrong. The decision and its trade-offs are recorded in
[ADR-0012](../architecture/decisions/0012-publish-signed-add-on-images-to-ghcr-from-the-release-workflow.md).

Publishing is **off by default**. Nothing on this page happens until the owner
sets the repository variable `PUBLISH_ADDON_IMAGE` to `true`.

**Decision (2026-12-14):** publish to GHCR from the next release, with the
package kept private and no Docker Hub mirror. The add-on keeps installing from
the release bundle; the package goes public, and the add-on is pointed at it,
with the go-public bundle.

## What is published

| Item | Value |
| --- | --- |
| Image | `ghcr.io/infamousrusty/the-cookie-jar-addon:<version>` |
| Content | One multi-arch index: `linux/amd64` and `linux/arm64` (Home Assistant `amd64` and `aarch64`) |
| Tag | Exactly `version` from `addon/config.yaml` (for example `1.0.0-alpha.2`). No `latest`. |
| Signature | Cosign keyless, over the index digest |
| In the index | Per platform: SLSA provenance (`mode=max`) and an SPDX SBOM, as BuildKit attestations |
| GitHub attestation | Build provenance, once the repository is public |
| Optional mirror | `docker.io/<namespace>/the-cookie-jar-addon:<version>`, the same digest |

`addon/config.yaml` has no `image:` key, so the Supervisor still builds the app
from the release bundle. Adding `image:` is a go-public step: while the package
is private a host could pull it only with a stored GitHub classic token.

## How it runs

The jobs are in `.github/workflows/release-please.yml` and run only after the
`artefacts` job has tagged and published the release. That job carries the
release's one approval (`production` environment); the image jobs run in the
`release-image` environment, which is limited to `main` and asks nobody. A failure here cannot
block or change a release; **Re-run failed jobs** resumes it.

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
variable**: `PUBLISH_ADDON_IMAGE` = `true`. Any other value, or no variable,
means the image jobs are skipped.

Publishing from a private repository has two consequences to accept first:

- The GHCR package is created **private**. It inherits the repository's access
  permissions, not its visibility.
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
4. Visibility stays **Private** until go-public. Making a package public
   **cannot be reversed**, and the image contains the bridge source.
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

Needs `cosign` 3.x, `docker buildx` and `jq`. While the package is private, log
in first (`docker login ghcr.io`) with a short-lived classic token that has
only `read:packages`.

```sh
IMAGE=ghcr.io/infamousrusty/the-cookie-jar-addon
VERSION=1.0.0-alpha.2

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

# 5. Public phase only: the GitHub build provenance attestation.
gh attestation verify "oci://${IMAGE}@${DIGEST}" -R infamousrusty/the-cookie-jar
```

Step 2 must name the identity exactly. A signature made by any other workflow,
repository or ref does not verify. The signature covers the index digest, and
the index pins every platform image, provenance statement and SBOM by digest,
so steps 3 and 4 read data the signature protects.

The Docker Hub copy has the same digest and its own signature: run step 2 with
the `docker.io/...` name and the same `DIGEST`.

The Supervisor does not verify signatures. Verification is for the maintainer
after each release and for anyone deciding whether to trust an image.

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
(and remove `DOCKERHUB_IMAGE`). No further image job can start.

| Event | Steps |
| --- | --- |
| Docker Hub token leaked or suspected | Delete the token in Docker Home (Deactivate keeps it for inspection). Create a new one and replace the environment secret. Compare every tag's digest with GHCR and run verification step 2 on each; delete any tag or repository the workflow did not create. A Read & Write token reaches every repository the account manages, so check them all. |
| A workflow or action is suspected compromised | Stop publishing. The workflow token expired with its job, so there is nothing to revoke; the question is what it wrote. List the package versions against the releases, verify each tag (steps 2 and 3), and delete versions that do not verify. Review the run logs and the Actions pins changed since the last good release. |
| A bad image was published | A keyless signature cannot be revoked: the certificate has already expired and the log entry is permanent. Withdraw the artefact instead: delete the package version in GHCR and the tag on Docker Hub (immutable tags must be relaxed for that), publish a security advisory naming the digest, and release a fixed version. Never reuse the version number. |
| GitHub or Docker account compromised | Regain the account, change the password, revoke sessions and re-enrol two-factor authentication. Review tokens, SSH keys, OAuth and GitHub Apps, the security log, the package's access list and the environments' secrets. Then treat it as "a workflow is suspected compromised". |
| A signature from this identity that no release explains | Someone ran the release workflow on `main`. Review pushes to `main` and the ruleset bypass list ([governance §2](governance.md)), then treat it as an account compromise. |
