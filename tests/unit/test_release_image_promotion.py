"""Release promotion must verify every source image before writing any tag."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from scripts import promote_release_images as promotion
from scripts import publish_qualified_release as publication

REVISION = "a" * 40
TAG = "v1.2.3"


def document(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class GitHub:
    def __init__(self):
        self.revision = REVISION
        self.run_revision = REVISION
        self.run_status = "completed"
        self.run_attempt = 2
        self.jobs = [*promotion.IMAGES, "Integration Tests", "Runtime Gate"]
        self.annotated = False
        self.prerelease = False

    def __call__(self, path, *, paginate=False):
        if "/releases/tags/" in path:
            return {"tag_name": TAG, "draft": False, "prerelease": self.prerelease}
        if "/git/ref/tags/" in path:
            return {
                "object": {
                    "type": "tag" if self.annotated else "commit",
                    "sha": self.revision,
                }
            }
        if "/git/tags/" in path:
            return {"object": {"type": "commit", "sha": self.revision}}
        if "/jobs?" in path:
            assert paginate
            assert f"/attempts/{self.run_attempt}/jobs?" in path
            return [
                {
                    "jobs": [
                        {"name": name, "status": "completed", "conclusion": "success"}
                        for name in self.jobs
                    ]
                }
            ]
        if "/actions/workflows/docker.yml/runs?" in path:
            return {
                "workflow_runs": [
                    {
                        "id": 123,
                        "head_sha": self.run_revision,
                        "head_branch": "main",
                        "run_attempt": self.run_attempt,
                        "status": self.run_status,
                        "conclusion": "success",
                        "event": "push",
                        "path": ".github/workflows/docker.yml",
                        "repository": {"full_name": promotion.REPOSITORY},
                        "html_url": "https://github.com/groktopus/groktocrawl/actions/runs/123",
                    }
                ]
            }
        raise AssertionError(path)


class FixtureRegistry(promotion.Registry):
    """Exercise real registry digest/size/PUT checks using an in-memory transport."""

    def __init__(
        self,
        package,
        *,
        missing_arch=False,
        revision=REVISION,
        corrupt_readback=False,
        baked_revision=None,
    ):
        self.package = package
        self.token = "anonymous-fixture"
        self.objects = {}
        self.tags = {}
        self.writes = []
        self.corrupt_readback = corrupt_readback
        entries = []
        for arch in ("amd64", "arm64"):
            if missing_arch and arch == "arm64":
                continue
            config = document(
                {
                    "os": "linux",
                    "architecture": arch,
                    "config": {
                        "Labels": {
                            "org.opencontainers.image.revision": revision,
                            "org.opencontainers.image.source": promotion.SOURCE,
                        },
                        "Env": [
                            "GROKTOCRAWL_REVISION=" + (baked_revision or revision),
                            "OTHER=do-not-include-env",
                        ],
                    },
                }
            )
            config_digest = promotion.digest(config)
            self.objects[config_digest] = config
            manifest = document(
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {"digest": config_digest, "size": len(config)},
                }
            )
            manifest_digest = promotion.digest(manifest)
            self.objects[manifest_digest] = manifest
            entries.append(
                {
                    "digest": manifest_digest,
                    "size": len(manifest),
                    "platform": {"os": "linux", "architecture": arch},
                }
            )
        self.index = document(
            {
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": entries,
            }
        )
        self.tags["sha-" + REVISION] = self.index

    def _request(self, request):
        parsed = urlsplit(request.full_url)
        if parsed.path == "/token":
            assert "push" in parsed.query
            return b'{"token":"write-fixture"}', {}, 200
        reference = parsed.path.rsplit("/", 1)[-1]
        if request.get_method() == "PUT":
            assert self.token == "write-fixture"
            assert (
                request.get_header("Content-type")
                == "application/vnd.oci.image.index.v1+json"
            )
            self.writes.append((reference, request.data))
            self.tags[reference] = request.data
            return b"", {"Docker-Content-Digest": promotion.digest(request.data)}, 201
        body = self.tags.get(reference, self.objects.get(reference))
        assert body is not None, reference
        if self.corrupt_readback and reference == "stable":
            body = b"{}"
        return body, {"Docker-Content-Digest": promotion.digest(body)}, 200


@pytest.fixture
def github(monkeypatch):
    client = GitHub()
    monkeypatch.setattr(promotion, "gh_api", client)
    monkeypatch.setattr(
        promotion,
        "tested_indexes",
        lambda run_id, attempt: {
            service: promotion.digest(
                FixtureRegistry("groktopus/groktocrawl-" + suffix).index
            )
            for service, suffix in promotion.IMAGES.items()
        },
    )
    monkeypatch.setenv("GITHUB_ACTOR", "release-maintainer")
    monkeypatch.setenv("GH_TOKEN", "fixture-token")
    return client


def factory(clients, **overrides):
    def create(package):
        options = overrides if package.endswith("protected-flare") else {}
        client = FixtureRegistry(package, **options)
        clients.append(client)
        return client

    return create


@pytest.mark.parametrize(
    "tag",
    ["1.2.3", "v01.2.3", "v1.2", "v1.2.3-rc.1", "v1.2.3+build", "main", "v1.2.3;false"],
)
def test_nonstable_or_malformed_tags_cannot_write(github, tag):
    clients = []
    with pytest.raises(promotion.PromotionError, match="stable"):
        promotion.promote(tag, publish=True, registry_factory=factory(clients))
    assert clients == []


@pytest.mark.parametrize("change", ["sha", "unready", "attempt", "jobs", "prerelease"])
def test_release_or_publish_gate_failure_precedes_registry_access(github, change):
    if change == "sha":
        github.run_revision = "b" * 40
    elif change == "unready":
        github.run_status = "in_progress"
    elif change == "attempt":
        github.run_attempt = None
    elif change == "jobs":
        github.jobs.pop()
    else:
        github.prerelease = True
    clients = []
    with pytest.raises(promotion.PromotionError):
        promotion.promote(TAG, publish=True, registry_factory=factory(clients))
    assert clients == []


@pytest.mark.parametrize("options", [{"missing_arch": True}, {"revision": "b" * 40}])
def test_any_invalid_image_blocks_all_tag_writes(github, options):
    clients = []
    with pytest.raises(promotion.PromotionError):
        promotion.promote(
            TAG, publish=True, registry_factory=factory(clients, **options)
        )
    assert len(clients) == 10  # Last image fails after the first nine validated.
    assert all(
        client.writes == [] and client.token == "anonymous-fixture"
        for client in clients
    )


def test_agent_baked_revision_mismatch_blocks_all_writes(github):
    clients = []

    def create(package):
        client = FixtureRegistry(package, baked_revision="b" * 40)
        clients.append(client)
        return client

    with pytest.raises(promotion.PromotionError, match="baked revision"):
        promotion.promote(TAG, publish=True, registry_factory=create)
    assert all(not client.writes for client in clients)


def test_verification_is_default_and_annotated_tags_resolve(github):
    github.annotated = True
    clients = []
    result = promotion.promote(TAG, registry_factory=factory(clients))
    assert result["revision"] == REVISION
    assert result["published"] is False
    assert len(result["images"]) == 10
    assert all(not client.writes for client in clients)
    assert "do-not-include-env" not in json.dumps(result)


def test_promoted_tags_preserve_original_index_bytes_and_both_architectures(github):
    clients = []
    result = promotion.promote(TAG, publish=True, registry_factory=factory(clients))
    assert result["tags"] == ["stable", "1", "1.2", "1.2.3", TAG]
    assert sum(len(client.writes) for client in clients) == 50
    for client, evidence in zip(clients, result["images"], strict=True):
        assert set(evidence["platforms"]) == {"linux/amd64", "linux/arm64"}
        for tag, body in client.writes:
            assert body == client.index
            assert promotion.digest(client.tags[tag]) == evidence["index_digest"]


def test_registry_readback_mismatch_fails_publication(github):
    clients = []

    def create(package):
        client = FixtureRegistry(package, corrupt_readback=True)
        clients.append(client)
        return client

    with pytest.raises(promotion.PromotionError, match="original index digest"):
        promotion.promote(TAG, publish=True, registry_factory=create)
    assert sum(len(client.writes) for client in clients) == 1


def test_workflow_is_manual_mainline_only_and_uses_job_scoped_package_token():
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load(
        (root / ".github/workflows/promote-release-images.yml").read_text()
    )
    assert set(workflow.get("on", workflow.get(True))) == {"workflow_dispatch"}
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["promote"]
    assert job["permissions"] == {
        "contents": "read",
        "actions": "read",
        "packages": "write",
    }
    assert "github.ref == 'refs/heads/main'" in job["if"]
    step = next(step for step in job["steps"] if "run" in step)
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert step["env"]["RELEASE_TAG"] == "${{ inputs.release_tag }}"
    assert '--release-tag "$RELEASE_TAG" --publish' in step["run"]
    assert "${{ inputs." not in step["run"]
    matrix = yaml.safe_load((root / ".github/workflows/docker.yml").read_text())[
        "jobs"
    ]["build-and-push"]["strategy"]["matrix"]["include"]
    assert {entry["service"]: entry["image"] for entry in matrix} == {
        service: "ghcr.io/groktopus/groktocrawl-" + suffix
        for service, suffix in promotion.IMAGES.items()
    }


def test_rebuilt_index_cannot_be_promoted(github, monkeypatch):
    clients = []
    monkeypatch.setattr(
        promotion,
        "tested_indexes",
        lambda run_id, attempt: dict.fromkeys(promotion.IMAGES, "sha256:" + "b" * 64),
    )
    with pytest.raises(promotion.PromotionError, match="changed after integration"):
        promotion.promote(TAG, publish=True, registry_factory=factory(clients))
    assert len(clients) == len(promotion.IMAGES)
    assert all(not client.writes for client in clients)


def test_mainline_overlay_pins_every_default_service_and_requires_all_receipts(
    tmp_path,
):
    from scripts.release_candidates import overlay

    for service in promotion.IMAGES:
        (tmp_path / service).write_text("sha256:" + "a" * 64)
    services = overlay(tmp_path, promotion.IMAGES)["services"]
    aliases = {
        "browser-renderer-svc": "browser-svc",
        "service-auth-init": "scraper-svc",
        "flare-renderer-svc": "flare-protected",
        "flare-control-svc": "flare-control",
        "flare-control-socket-init": "flare-control",
    }
    assert set(services) == (
        set(promotion.IMAGES) - {"flare-protected", "flare-control"}
    ) | set(aliases)
    for name, item in services.items():
        image_service = aliases.get(name, name)
        assert (
            item["image"]
            == f"ghcr.io/groktopus/groktocrawl-{promotion.IMAGES[image_service]}@sha256:"
            + "a" * 64
        )
    protected = overlay(tmp_path, promotion.IMAGES, protected=True)["services"]
    for name, suffix in {
        "candidate-capture-egress": "capture-egress",
        "candidate-model-egress": "capture-egress",
        "candidate-flare-renderer": "protected-flare",
        "candidate-flare-control": "flare-control",
        "candidate-flare-control-socket-init": "flare-control",
    }.items():
        assert protected[name]["image"] == (
            f"ghcr.io/groktopus/groktocrawl-{suffix}@sha256:" + "a" * 64
        )
    (tmp_path / "portal-svc").write_text("latest")
    with pytest.raises(ValueError, match="portal-svc"):
        overlay(tmp_path, promotion.IMAGES)


@pytest.mark.parametrize("missing", [False, True])
def test_receipts_are_bound_to_the_integration_run(monkeypatch, missing):
    def download(args, **kwargs):
        assert args[:4] == ["gh", "run", "download", "123"]
        assert args[args.index("--repo") + 1] == promotion.REPOSITORY
        assert args[args.index("--pattern") + 1] == "release-index-2-*"
        assert kwargs["check"]
        base = Path(args[args.index("--dir") + 1])
        for service in promotion.IMAGES:
            attempt = 3 if missing and service == "portal-svc" else 2
            artifact = base / f"release-index-{attempt}-{service}"
            artifact.mkdir()
            (artifact / service).write_text("sha256:" + "f" * 64 + "\n")

    monkeypatch.setattr(promotion.subprocess, "run", download)
    if missing:
        with pytest.raises(promotion.PromotionError, match="missing or invalid"):
            promotion.tested_indexes(123, 2)
    else:
        assert promotion.tested_indexes(123, 2) == dict.fromkeys(
            promotion.IMAGES, "sha256:" + "f" * 64
        )


@pytest.mark.parametrize("blocked", [None, "unmerged", "unqualified", "wrong-tag"])
def test_source_release_is_published_only_at_qualified_merge_commit(
    monkeypatch, blocked
):
    parent = "b" * 40
    changes = []
    checks = []

    def api(path, *, body=None):
        if path.endswith("/pulls/42"):
            return {
                "merged": blocked != "unmerged",
                "merge_commit_sha": REVISION,
                "base": {"ref": "main"},
                "head": {
                    "ref": "release-please--branches--main",
                    "repo": {"full_name": publication.REPOSITORY},
                },
                "labels": [{"name": "autorelease: pending"}],
            }
        if path.endswith(f"/commits/{REVISION}"):
            return {"parents": [{"sha": parent}]}
        if "/contents/" in path:
            if "CHANGELOG" in path:
                value = "# Changelog\n\n## [1.2.3] (date)\n\nQualified notes\n\n## [1.2.2]\nPrior notes"
                assert path.endswith(REVISION)
            else:
                value = json.dumps({".": "1.2.2" if path.endswith(parent) else "1.2.3"})
            return {
                "encoding": "base64",
                "content": base64.b64encode(value.encode()).decode(),
            }
        assert checks == [REVISION]
        if path.endswith("/git/refs"):
            assert body == {"ref": f"refs/tags/{TAG}", "sha": REVISION}
            if blocked == "wrong-tag":
                raise promotion.PromotionError("Ref already exists")
            changes.append((path, body))
            return {"object": {"type": "commit", "sha": REVISION}}
        if path.endswith(f"/git/ref/tags/{TAG}"):
            return {"object": {"type": "commit", "sha": parent}}
        assert path.endswith("/releases")
        changes.append((path, body))

    def qualify(revision):
        checks.append(revision)
        if blocked == "unqualified":
            raise promotion.PromotionError("Candidate runtime did not qualify")
        return {"id": 123, "attempt": 2}, []

    monkeypatch.setattr(publication, "gh_api", api)
    monkeypatch.setattr(publication, "qualify", qualify)
    monkeypatch.setattr(publication, "resolve_release", lambda tag: REVISION)
    if blocked:
        with pytest.raises(promotion.PromotionError):
            publication.publish_release(42)
        assert changes == []
    else:
        report = publication.publish_release(42)
        assert report["revision"] == REVISION
        assert report["workflow"] == {"id": 123, "attempt": 2}
        assert [body for _, body in changes][1] == {
            "tag_name": TAG,
            "target_commitish": REVISION,
            "name": TAG,
            "body": "Qualified notes\n",
            "draft": False,
            "prerelease": False,
        }


def test_release_workflows_require_attempt_receipts_and_a_publication_dispatch():
    root = Path(__file__).resolve().parents[2] / ".github/workflows"
    docker = yaml.safe_load((root / "docker.yml").read_text())
    assert not docker[True]["push"].get("tags")
    receipt = next(
        step["with"]
        for step in docker["jobs"]["build-and-push"]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert (
        receipt["name"]
        == "release-index-${{ github.run_attempt }}-${{ matrix.service }}"
    )
    assert not receipt.get("overwrite")
    runtime = yaml.safe_load((root / "runtime.yml").read_text())
    protected = runtime["jobs"]["protected-capture-composition"]
    assert "github.event_name == 'push'" in protected["if"]
    assert any(
        step.get("with", {}).get("pattern")
        == "release-index-${{ github.run_attempt }}-*"
        for step in protected["steps"]
    )
    assert any("--no-build" in step.get("run", "") for step in protected["steps"])
    assert any(
        step.get("name") == "Verify running protected image identities"
        for step in protected["steps"]
    )
    assert (
        runtime["jobs"]["runtime-gate"]["steps"][0]["env"]["PUBLISHED_CANDIDATE"]
        == "${{ github.event_name == 'push' }}"
    )
    release = yaml.safe_load((root / "release-please.yml").read_text())["jobs"]
    assert release["release-please"]["steps"][0]["with"]["skip-github-release"] is True
    assert "github.event_name == 'workflow_dispatch'" in release["publish"]["if"]
    assert any(
        "scripts.publish_qualified_release" in step.get("run", "")
        for step in release["publish"]["steps"]
    )
