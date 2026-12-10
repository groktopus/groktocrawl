"""Bind a stopped decision's exact attempted prefix without carrying reports."""

import hashlib
import json
from collections import Counter

COMPARISONS = ("combined_job", "fixed_packet", "matched_discovery")
ORIGINAL_RUN = 48533653358
ORIGINAL_WORKFLOW = "795d018db8b8593689b47484aece54d7b610360c"
ORIGINAL_LAUNCH = "7340a98e55568aa4eb2efa37a19d4fe234cce6dfb484b6ee99b69948a0202216"
ORIGINAL_DOSSIER = "4811b0afcc70880b93773ebc45da8955f172fb8e8603dff00cfc0219db2624cc"
COMPLETED_ALLOCATIONS = 4
PRIOR_ATTEMPTS = 129


def identity(row):
    return f"{row['case_id']}-{row['repetition']:02d}"


def seal(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def validate_continuation(prefix, manifest, launch_sha):
    fixed = {
        "schema_version": "m13-decision-continuation/1",
        "run_id": ORIGINAL_RUN,
        "workflow_sha256": ORIGINAL_WORKFLOW,
        "launch_sha256": ORIGINAL_LAUNCH,
        "dossier_sha256": ORIGINAL_DOSSIER,
        "attempts": PRIOR_ATTEMPTS,
    }
    fields = {*fixed, "encrypted_artifact_sha256", "allocations"}
    if (
        not isinstance(prefix, dict)
        or prefix.keys() != fields
        or any(prefix[key] != value for key, value in fixed.items())
        or launch_sha != ORIGINAL_LAUNCH
        or manifest.get("purpose") != "decision"
        or len(manifest["trials"]) != 45
    ):
        raise ValueError("Continuation differs from the sealed stopped decision")
    digest = prefix["encrypted_artifact_sha256"]
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(ch not in "0123456789abcdef" for ch in digest)
    ):
        raise ValueError("Expected the encrypted prefix receipt digest")
    allocations = prefix["allocations"]
    if not isinstance(allocations, list) or len(allocations) != COMPLETED_ALLOCATIONS:
        raise ValueError("Expected all four admitted allocations")
    missing = Counter()
    for expected, allocation in zip(
        manifest["trials"][:COMPLETED_ALLOCATIONS], allocations, strict=True
    ):
        if (
            not isinstance(allocation, dict)
            or allocation.keys() != {"trial", "outcome", "ungraded"}
            or allocation["trial"] != identity(expected)
            or allocation["outcome"]
            not in {"receipt_collected", "terminal_evidence_incomplete"}
        ):
            raise ValueError("Expected the exact ordered admitted prefix")
        ungraded = allocation["ungraded"]
        if (
            not isinstance(ungraded, list)
            or any(
                not isinstance(name, str) or name not in COMPARISONS
                for name in ungraded
            )
            or sorted(set(ungraded)) != ungraded
        ):
            raise ValueError("Invalid prefix comparison outcomes")
        missing.update(ungraded)
    if (
        min(45 - missing[name] for name in COMPARISONS) < 41
        or PRIOR_ATTEMPTS + (45 - COMPLETED_ALLOCATIONS) * 6 > 384
    ):
        raise ValueError(
            "The remaining allocation cannot qualify within the approved envelope"
        )
    return seal(prefix), missing, manifest["trials"][COMPLETED_ALLOCATIONS:]


def retained_prefix(out, ungradable_comparisons):
    launch = out / "launch"
    raw = (launch / "launch.json").read_bytes()
    launch_sha = hashlib.sha256(raw).hexdigest()
    assert launch_sha == ORIGINAL_LAUNCH
    manifest = json.loads(raw)
    assert (
        hashlib.sha256((out / "dossier-public.json").read_bytes()).hexdigest()
        == ORIGINAL_DOSSIER
    )
    terminal = json.loads((out / "runner-terminal.private.json").read_bytes())
    assert (
        terminal["headSha"] == ORIGINAL_WORKFLOW and terminal["status"] == "completed"
    )
    assert (
        terminal["conclusion"] == "success" and terminal["event"] == "workflow_dispatch"
    )
    raw_archive = out / "custody" / "unpacked"
    status = raw_archive / "trial-status"
    expected = [identity(row) for row in manifest["trials"][:COMPLETED_ALLOCATIONS]]
    assert {
        path.name.removesuffix(".intent.json") for path in status.glob("*.intent.json")
    } == set(expected)
    assert {
        path.name.removesuffix(".result.json") for path in status.glob("*.result.json")
    } == set(expected)
    assert {path.name for path in (raw_archive / "trials").iterdir()} == set(expected)
    result = []
    for case in expected:
        intent = json.loads((status / f"{case}.intent.json").read_bytes())
        terminal = json.loads((status / f"{case}.result.json").read_bytes())
        assert intent == {"trial": case, "launch_sha256": ORIGINAL_LAUNCH}
        assert terminal["trial"] == case
        # Counts come directly from the runner's qualified receipt test.
        cases = raw_archive / "trials" / case / "receipts"
        result.append(
            {
                "trial": case,
                "outcome": terminal["outcome"],
                "ungraded": sorted(ungradable_comparisons(cases, case)),
            }
        )
    capsule = out / "custody" / f"m13-private-{ORIGINAL_RUN}.cms"
    prefix = {
        "schema_version": "m13-decision-continuation/1",
        "run_id": ORIGINAL_RUN,
        "workflow_sha256": ORIGINAL_WORKFLOW,
        "launch_sha256": ORIGINAL_LAUNCH,
        "dossier_sha256": ORIGINAL_DOSSIER,
        "attempts": PRIOR_ATTEMPTS,
        "encrypted_artifact_sha256": hashlib.sha256(capsule.read_bytes()).hexdigest(),
        "allocations": result,
    }
    proof, missing, suffix = validate_continuation(prefix, manifest, launch_sha)
    return prefix, proof, missing, suffix
