# Publish stable and versioned release images

Release Please opens the version and changelog pull request. Once the reviewed
PR is merged and **Docker Build & Publish** succeeds at its exact merge
commit, a maintainer can dispatch **Release Please** from `main` with that
PR number. The workflow verifies the candidate indexes before creating the
tag and GitHub release at that commit. It uses the notes from the merged
changelog.

After verifying the GitHub release, a maintainer can dispatch **Promote
Release Images** from `main` with the release tag, such as `v1.2.2`.

Tag pushes do not build images. The successful mainline run must include
Integration Tests on GitHub-hosted `ubuntu-latest` and Runtime Gate. Keep the
ten immutable release-index artifacts from the successful attempt until
promotion. The mainline stack
pulls the standard images by digest. The protected capture composition pins
the three protected images from the same attempt, and the upgrade rehearsal
uses its agent and portal indexes. Rerun all jobs if a retry lacks this
attempt's receipts. A missing receipt or changed index blocks publication
before any tag write.
For a dry run use an authenticated GitHub CLI with read access to Actions
artifacts. Record the run URL and image digests with the release.

The job verifies all ten published images before writing any image tag. It
requires both `linux/amd64` and `linux/arm64`, matching OCI source/revision
labels, and the agent's baked source revision. It copies the original index
bytes to `stable`, major, minor, patch, and the exact release tag, then checks
that every resulting digest is unchanged. It downloads no image layers and
performs no rebuild or deployment.

Download the `release-image-provenance` artifact for the source workflow,
commit, platform manifests, and published index digests. A failed gate writes
no tags. If a registry write fails partway through publication, rerun the same
release after resolving the registry error; copying the same index is
idempotent. A local verification-only run is available with:

```sh
python scripts/promote_release_images.py --release-tag v1.2.2
```
