"""Bind the proposed per-stage Brave ceilings to exact pre-dispatch allocations."""

import hashlib
import json
from pathlib import Path

MILESTONE_LIMIT = 332
EXTENSION_LIMIT = 384
CONFIDENCE_SPLIT_LIMIT = 406
RETAINED_PLAN_SPLIT_LIMIT = 424
PROPOSED_DECISION_LIMIT = 440
POST800_DECISION_LIMIT = 495
PHASE_MAX_TRIALS = {"calibration": 2, "decision": 45}
EXPECTED_PREPARATION = 1
EXPECTED_FOLLOWUP = 1
EXPECTED_COMBINED_ARM = 2


def expected_search_limits(allocation):
    try:
        combined = allocation["total_searches"]
        reuse = allocation.get("reuse_combined_first_pass", False)
        if type(reuse) is not bool:
            raise ValueError("Invalid first-pass reuse flag")
        if reuse and "preparation_search_limit" in allocation:
            raise ValueError("Reused first pass cannot reserve a separate search")
        preparation = 0 if reuse else allocation["preparation_search_limit"]
        followup = allocation["followup"]["search_queries"]
    except (KeyError, TypeError) as exc:
        raise ValueError("The launch is missing its bound search allocation") from exc
    limits = (combined, preparation, followup)
    if any(type(value) is not int for value in limits) or limits != (
        EXPECTED_COMBINED_ARM,
        0 if reuse else EXPECTED_PREPARATION,
        EXPECTED_FOLLOWUP,
    ):
        raise ValueError("The allocation is outside the milestone search budget")
    return {
        "control": combined,
        "treatment": combined,
        "components": preparation + 2 * followup,
    }


def validate_search_plan(
    launch_dir,
    launch_sha256,
    configured_limits,
    reserved_prior_attempts,
    *,
    require_reuse=False,
    approved_extension=False,
    split_discovery=False,
    fresh39=False,
):
    root = Path(launch_dir).resolve(strict=True)
    raw = (root / "launch.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != launch_sha256:
        raise ValueError("The launch manifest changed")
    manifest = json.loads(raw)
    purpose = manifest["purpose"]
    if purpose not in PHASE_MAX_TRIALS:
        raise ValueError("Unexpected launch purpose")
    trials = manifest["trials"]
    if not 1 <= len(trials) <= PHASE_MAX_TRIALS[purpose] or (
        purpose == "decision" and len(trials) != (39 if fresh39 else 45)
    ):
        raise ValueError("The launch count is outside the approved phase")
    ceiling = (
        EXTENSION_LIMIT if approved_extension or split_discovery else MILESTONE_LIMIT
    )
    if split_discovery and reserved_prior_attempts == 226:
        ceiling = CONFIDENCE_SPLIT_LIMIT
    if split_discovery and reserved_prior_attempts == 244:
        ceiling = RETAINED_PLAN_SPLIT_LIMIT
    if split_discovery and reserved_prior_attempts == 260:
        ceiling = PROPOSED_DECISION_LIMIT
    if split_discovery and reserved_prior_attempts in (315, 337):
        ceiling = POST800_DECISION_LIMIT
    if split_discovery and (
        approved_extension
        or purpose != "decision"
        or not require_reuse
        or reserved_prior_attempts not in (157, 166, 178, 200, 226, 244, 260, 315, 337)
    ):
        raise ValueError("Split discovery requires its settled decision budget")
    if fresh39 and (not split_discovery or reserved_prior_attempts != 337 or not require_reuse):
        raise ValueError("Fresh 39-trial decision requires the settled split budget")
    if not fresh39 and reserved_prior_attempts == 337:
        raise ValueError("Prior allocation belongs to the fresh 39-trial decision")
    if approved_extension and (
        purpose != "decision" or not require_reuse or reserved_prior_attempts != 114
    ):
        raise ValueError("The extension must follow the exact retained decision")
    if (
        type(reserved_prior_attempts) is not int
        or not 0 <= reserved_prior_attempts <= ceiling
    ):
        raise ValueError("The campaign's existing reservations must be known")
    projected = 0
    known_paths = set()
    for trial in trials:
        relative = trial["allocation_path"]
        candidate = (root / relative).resolve(strict=True)
        if not candidate.is_relative_to(root / "cases") or relative in known_paths:
            raise ValueError("Unallocated or duplicate trial source")
        known_paths.add(relative)
        contents = candidate.read_bytes()
        if hashlib.sha256(contents).hexdigest() != trial["allocation_sha256"]:
            raise ValueError("A trial input changed")
        allocation = json.loads(contents)
        if require_reuse and allocation.get("reuse_combined_first_pass") is not True:
            raise ValueError("Every reduced trial must reuse the combined first pass")
        if split_discovery and reserved_prior_attempts >= 178 and (
            allocation["followup"]["elapsed_ms"] != 45_000
            or allocation["deadline_ms"] != 120_000
        ):
            raise ValueError("The repaired candidate requires its rehearsed time allowance")
        if split_discovery and reserved_prior_attempts in (244, 260, 315, 337) and (
            allocation.get("reuse_combined_claim_plan") is not True
        ):
            raise ValueError("Every retained-plan trial must use the serving planner receipt")
        limits = expected_search_limits(allocation)
        if (
            not isinstance(configured_limits, dict)
            or any(type(value) is not int for value in configured_limits.values())
            or configured_limits != limits
        ):
            raise ValueError(
                "The runner's metered calls do not match the sealed trials"
            )
        projected += (
            limits["control"] + limits["treatment"]
            if split_discovery
            else sum(limits.values())
        )
    if projected + reserved_prior_attempts > ceiling:
        raise ValueError("The launch would exceed the remaining Brave budget")
    if approved_extension and projected != 270:
        raise ValueError("The extension requires the frozen 270-attempt allocation")
    if split_discovery and projected != (156 if fresh39 else 180):
        raise ValueError("Split decision does not match its authorized attempt ceiling")
    return projected
