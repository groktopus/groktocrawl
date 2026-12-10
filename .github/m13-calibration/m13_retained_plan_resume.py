"""Validate the exact paid prefix and restore only the unpaid component work."""

import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile

from m13_live_docker import RESTRICTIONS, docker

LAUNCH = "5456af2d8192899c5026de39e1d1580559ae6010e03a46600b793edea768363e"
ARCHIVE = "c0e49969797c944313dd652bc74831641dda5735dbf05e8c8a3248834894cc04"
FIRST = "m13-d951389cf475-01"
PREPARED = "c2503715a77767c74ce6889c6e6ad4fb14708e160f89de09815cb153103966aa.json"
PREPARED_SHA = "321d10794483eda85a191090784ea89c7834af503460a423940385759ad29d7f"
VOLUME = "groktocrawl-m13-retained-prefix-48662154244"
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load_archive(image):
    docker("volume", "inspect", VOLUME)
    return docker(
        "run", "--rm", "--network", "none", *RESTRICTIONS,
        "--mount", f"type=volume,source={VOLUME},target=/retained,readonly",
        "--entrypoint", "cat", image, "/retained/prefix.tar",
    )


def restore_prefix(root, manifest, launch_sha, raw):
    if (
        launch_sha != LAUNCH
        or sha(raw) != ARCHIVE
        or len(raw) > MAX_ARCHIVE_BYTES
        or len(manifest["trials"]) != 45
        or manifest["trials"][0]["allocation_path"] != f"cases/{FIRST}.json"
    ):
        raise ValueError("The retained prefix differs from the authorized study")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = archive.getmembers()
        names = set()
        total = 0
        for entry in members:
            path = PurePosixPath(entry.name)
            parts = path.parts
            if (
                not parts or path.is_absolute() or ".." in parts
                or entry.name in names or not (entry.isfile() or entry.isdir())
                or not (
                    parts in (("trials",), ("trial-status",))
                    or (parts[0] == "trials" and parts[1] == FIRST)
                    or parts in (
                        ("trial-status", f"{FIRST}.intent.json"),
                        ("trial-status", f"{FIRST}.result.json"),
                    )
                )
            ):
                raise ValueError("Unexpected member in the retained prefix")
            names.add(entry.name)
            total += entry.size
        if total > MAX_ARCHIVE_BYTES:
            raise ValueError("Retained prefix exceeds its extraction limit")
        archive.extractall(root, filter="data")

    trial = root / "trials" / FIRST
    receipts = trial / "receipts"
    statuses = root / "trial-status"
    intent = json.loads((statuses / f"{FIRST}.intent.json").read_bytes())
    terminal = json.loads((statuses / f"{FIRST}.result.json").read_bytes())
    if (
        intent != {"trial": FIRST, "launch_sha256": LAUNCH}
        or terminal != {"trial": FIRST, "outcome": "terminal_evidence_incomplete"}
    ):
        raise ValueError("The retained prefix must contain one stopped terminal allocation")
    original = receipts / f"deep-{FIRST}"
    assignment = json.loads((original / "assignment.json").read_bytes())
    row = manifest["trials"][0]
    if (
        assignment["launch_sha256"] != LAUNCH
        or assignment["trial_id"] != FIRST
        or assignment["allocation_sha256"] != row["allocation_sha256"]
        or assignment["candidate_revision"] != manifest["candidate_revision"]
        or assignment["baseline_revision"] != manifest["baseline_revision"]
        or json.loads((original / "verified.json").read_bytes())
        != {"endpoint_revisions_verified": True}
    ):
        raise ValueError("The serving pair differs from the frozen assignment")
    for arm in ("control", "treatment"):
        result = json.loads((original / f"{arm}.json").read_bytes())
        if result["status"] != "completed":
            raise ValueError("Both serving arms must have finished before continuation")
    prepared = receipts / PREPARED
    if sha(prepared.read_bytes()) != PREPARED_SHA:
        raise ValueError("The previously prepared packet changed")
    baseline = receipts / f"combined-{FIRST}" / "component-baseline"
    items = list(baseline.iterdir())
    if len(items) != 1 or not re.fullmatch(r"[a-f0-9]{64}\.json", items[0].name):
        raise ValueError("The retained first pass is unavailable")
    component_meter = trial / "component-meter"
    if any(path.is_file() for path in component_meter.rglob("*")):
        raise ValueError("Cannot replay a component provider operation")
    if component_meter.exists():
        shutil.rmtree(component_meter)
    return trial, prepared
