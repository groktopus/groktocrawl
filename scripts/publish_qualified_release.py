"""Publish the version and notes from a qualified, merged Release Please PR."""

from __future__ import annotations

import argparse
import base64
import json
import re
from pathlib import Path

from .promote_release_images import (
    RELEASE_TAG,
    REPOSITORY,
    SHA,
    PromotionError,
    gh_api,
    qualify,
    resolve_release,
)

_REPO = f"repos/{REPOSITORY}"
_RELEASE_BRANCH = re.compile(
    r"release-please--branches--main(?:--components--[\w.-]+)?"
)


def _release_commit(number: int) -> str:
    pull = gh_api(f"{_REPO}/pulls/{number}")
    head = pull.get("head", {})
    revision = pull.get("merge_commit_sha", "") or ""
    labels = {label.get("name") for label in pull.get("labels", [])}
    if (
        pull.get("merged") is not True
        or pull.get("base", {}).get("ref") != "main"
        or not _RELEASE_BRANCH.fullmatch(head.get("ref", ""))
        or (head.get("repo") or {}).get("full_name") != REPOSITORY
        or not labels.intersection({"autorelease: pending", "autorelease: tagged"})
        or not SHA.fullmatch(revision)
    ):
        raise PromotionError(
            "Select a merged Release Please pull request from this repository"
        )
    return revision


def _source_file(path: str, revision: str) -> str:
    blob = gh_api(f"{_REPO}/contents/{path}?ref={revision}")
    try:
        if blob.get("encoding") != "base64":
            raise ValueError("Missing base64 source")
        compact = "".join(blob["content"].splitlines())
        return base64.b64decode(compact, validate=True).decode("utf-8")
    except (KeyError, ValueError) as exc:
        raise PromotionError(
            f"Could not read {path} at the selected release commit"
        ) from exc


def _notes(changelog: str, version: str) -> str:
    sections = re.split(r"^## ", changelog, flags=re.MULTILINE)
    for section in sections[1:]:
        heading, _, body = section.partition("\n")
        if heading.startswith(f"[{version}]") and body.strip():
            return body.strip() + "\n"
    raise PromotionError(f"Release Please changelog section for {version} is missing")


def _publish(tag: str, revision: str, notes: str) -> None:
    path = f"{_REPO}/git/refs"
    try:
        ref = gh_api(path, body={"ref": f"refs/tags/{tag}", "sha": revision})
    except PromotionError:
        # The exact same ref can already exist after a partial publication.
        ref = gh_api(f"{_REPO}/git/ref/tags/{tag}")
    target = ref.get("object", {})
    if target.get("type") != "commit" or target.get("sha") != revision:
        raise PromotionError("The release tag does not identify the qualified commit")
    try:
        gh_api(
            f"{_REPO}/releases",
            body={
                "tag_name": tag,
                "target_commitish": revision,
                "name": tag,
                "body": notes,
                "draft": False,
                "prerelease": False,
            },
        )
    except PromotionError:
        # A runner or API failure may occur after committing the release.
        if resolve_release(tag) == revision:
            return
        raise
    if resolve_release(tag) != revision:
        raise PromotionError("Published release revision differs from qualification")


def publish_release(number: int) -> dict:
    revision = _release_commit(number)
    commit = gh_api(f"{_REPO}/commits/{revision}")
    parents = commit.get("parents") or []
    parent = parents[0].get("sha", "") if parents else ""
    if not SHA.fullmatch(parent):
        raise PromotionError("Could not identify the release commit's first parent")
    try:
        manifest = ".release-please-manifest.json"
        version = json.loads(_source_file(manifest, revision))["."]
        previous = json.loads(_source_file(manifest, parent))["."]
    except (KeyError, ValueError) as exc:
        raise PromotionError("Malformed Release Please version manifest") from exc
    tag = f"v{version}"
    if version == previous or not RELEASE_TAG.fullmatch(tag):
        raise PromotionError(
            "The release commit must change the manifest to a stable version"
        )
    notes = _notes(_source_file("CHANGELOG.md", revision), version)
    workflow, images = qualify(revision)
    _publish(tag, revision, notes)
    return {
        "tag": tag,
        "revision": revision,
        "pull_request": number,
        "workflow": workflow,
        "images": [image.evidence() for image in images],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-pr", type=int, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.release_pr < 1:
        parser.error("--release-pr must be a positive pull request number")
    try:
        report = publish_release(args.release_pr)
    except PromotionError as exc:
        parser.exit(1, f"Release publication failed: {exc}\n")
    args.report.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
