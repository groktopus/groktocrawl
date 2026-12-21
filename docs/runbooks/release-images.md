# Publish stable and versioned release images

After release-please creates a published stable release and **Docker Build &
Publish** succeeds on `main` at that release commit, a maintainer can dispatch
**Promote Release Images** from `main`. Enter the existing tag, such as
`v1.2.2`. The workflow uses its package-scoped GitHub token, so no personal
access token or replacement Git tag is needed.

Tag pushes do not build images. The successful mainline run must include
Integration Tests and Runtime Gate. Keep the ten release-index artifacts
from that run until promotion. The mainline stack pulls the standard images
by digest. The upgrade rehearsal uses the same agent and portal indexes.
A missing receipt or changed index blocks publication before any tag write.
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
