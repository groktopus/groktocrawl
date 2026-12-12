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
SEPARATE_PREPARATION_PRIOR = 399
SEPARATE_PREPARATION_ALTERNATE_PAIRS = 23
BOUNDED_SPLIT_PRIOR = 438
BOUNDED_SPLIT_ALTERNATE_PAIRS = 34
BOUNDED_SPLIT_CAMPAIGN_CEILING = 491
FOLLOWUP_SPLIT_PRIOR = 481
FOLLOWUP_SPLIT_ALTERNATE_PAIRS = 44
FOLLOWUP_SPLIT_ALTERNATE_LIMIT = 314
FREE_WEB_ENGINE = "searxng-yahoo"
FREE_WEB_SEARCH_LIMIT = 322
FREE_WEB_BACKEND_IMAGE = (
    "docker.io/searxng/searxng@sha256:"
    "2c7656ab9a5f6d50783c9345174d126c070de859ac784045b603b90db7effcd0"
)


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
    paired_route=False,
    frozen_components=False,
    separate_components=False,
    bounded_split=False,
    followup_split=False,
    free_web=False,
):
    if (
        type(bounded_split) is not bool
        or type(followup_split) is not bool
        or type(free_web) is not bool
        or sum((bounded_split, followup_split, free_web)) > 1
        or (
            (bounded_split or followup_split or free_web)
            and not (split_discovery and paired_route and separate_components)
        )
    ):
        raise ValueError(
            "The bounded splits require independent components and paired routes"
        )
    root = Path(launch_dir).resolve(strict=True)
    raw = (root / "launch.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != launch_sha256:
        raise ValueError("The launch manifest changed")
    manifest = json.loads(raw)
    purpose = manifest["purpose"]
    if purpose not in PHASE_MAX_TRIALS:
        raise ValueError("Unexpected launch purpose")
    trials = manifest["trials"]
    expected_trials = 46 if paired_route else PHASE_MAX_TRIALS[purpose]
    if not 1 <= len(trials) <= expected_trials or (
        purpose == "decision" and len(trials) != expected_trials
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
    if split_discovery and reserved_prior_attempts in (
        315,
        345,
        SEPARATE_PREPARATION_PRIOR,
    ):
        ceiling = POST800_DECISION_LIMIT
    if bounded_split or followup_split:
        ceiling = BOUNDED_SPLIT_CAMPAIGN_CEILING
    if free_web:
        ceiling = 0
    if split_discovery and (
        approved_extension
        or purpose != "decision"
        or require_reuse == separate_components
        or (
            not free_web
            and reserved_prior_attempts
            not in (
                157,
                166,
                178,
                200,
                226,
                244,
                260,
                315,
                345,
                SEPARATE_PREPARATION_PRIOR,
                BOUNDED_SPLIT_PRIOR,
                FOLLOWUP_SPLIT_PRIOR,
            )
        )
    ):
        raise ValueError("Split discovery requires its settled decision budget")
    settled_pair_count = (
        0
        if free_web
        else FOLLOWUP_SPLIT_PRIOR
        if followup_split
        else BOUNDED_SPLIT_PRIOR
        if bounded_split
        else SEPARATE_PREPARATION_PRIOR
        if separate_components
        else 345
    )
    if paired_route and (
        not split_discovery or reserved_prior_attempts != settled_pair_count
    ):
        raise ValueError("Paired-route decision requires the settled split ledger")
    if type(frozen_components) is not bool:
        raise ValueError("Invalid frozen component policy")
    if frozen_components and not paired_route:
        raise ValueError("Frozen components require the paired-route budget")
    if type(separate_components) is not bool or (
        separate_components and not (paired_route and frozen_components)
    ):
        raise ValueError(
            "Separate component preparation requires its frozen split-route plan"
        )
    if reserved_prior_attempts in (
        345,
        SEPARATE_PREPARATION_PRIOR,
        BOUNDED_SPLIT_PRIOR,
        FOLLOWUP_SPLIT_PRIOR,
    ) and (not paired_route or reserved_prior_attempts != settled_pair_count):
        raise ValueError("The settled ledger requires the paired-route decision")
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
    alternate_projected = 0
    known_paths = set()
    alternate_paths = set()
    alternate_pairs = (
        46
        if free_web
        else FOLLOWUP_SPLIT_ALTERNATE_PAIRS
        if followup_split
        else BOUNDED_SPLIT_ALTERNATE_PAIRS
        if bounded_split
        else SEPARATE_PREPARATION_ALTERNATE_PAIRS
        if separate_components
        else 9
    )
    if free_web:
        if manifest.get("qualification_route_overlay") != {
            "schema_version": "m13-single-route-overlay/1",
            "serving_engine": FREE_WEB_ENGINE,
            "component_engine": FREE_WEB_ENGINE,
            "backend_image": FREE_WEB_BACKEND_IMAGE,
        }:
            raise ValueError(
                "The free launch must assign every window to pinned Yahoo search"
            )
        alternate_paths = {trial["allocation_path"] for trial in trials}
    elif paired_route:
        overlay = manifest.get("qualification_route_overlay")
        if (
            not isinstance(overlay, dict)
            or set(overlay)
            != {
                "schema_version",
                "default_serving_engine",
                "alternate_serving_engine",
                "alternate_allocation_paths",
            }
            or overlay["schema_version"] != "m13-paired-route-overlay/1"
            or overlay["default_serving_engine"] != "brave"
            or overlay["alternate_serving_engine"]
            != ("exa-mcp-lite" if followup_split else "bing-rss")
            or not isinstance(overlay["alternate_allocation_paths"], list)
            or any(
                not isinstance(value, str)
                for value in overlay["alternate_allocation_paths"]
            )
        ):
            raise ValueError("Invalid paired-serving-route overlay")
        alternate_paths = set(overlay["alternate_allocation_paths"])
        if (
            len(alternate_paths) != alternate_pairs
            or len(overlay["alternate_allocation_paths"]) != alternate_pairs
        ):
            raise ValueError(
                f"Paired-route decision requires exactly {alternate_pairs} distinct alternate pairs"
            )
    if (bounded_split or followup_split) and {
        trial["allocation_path"] for trial in trials[:alternate_pairs]
    } != alternate_paths:
        raise ValueError(
            "The complete alternate-provider block must precede all paid pairs"
        )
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
        if (
            separate_components
            and allocation.get("reuse_combined_first_pass", False) is not False
        ):
            raise ValueError(
                "Separate component preparation cannot reuse the serving first pass"
            )
        if (
            split_discovery
            and (free_web or reserved_prior_attempts >= 178)
            and (
                allocation["followup"]["elapsed_ms"] != 45_000
                or allocation["deadline_ms"] != 120_000
            )
        ):
            raise ValueError(
                "The repaired candidate requires its rehearsed time allowance"
            )
        if split_discovery and (
            free_web
            or reserved_prior_attempts
            in (
                244,
                260,
                315,
                345,
                SEPARATE_PREPARATION_PRIOR,
                BOUNDED_SPLIT_PRIOR,
                FOLLOWUP_SPLIT_PRIOR,
            )
        ):
            if frozen_components:
                component = trial.get("component_proposal_path")
                expected_component = relative.replace(
                    "cases/", "component-proposals/", 1
                )
                if (
                    allocation.get("reuse_combined_claim_plan", False) is not False
                    or component != expected_component
                    or not isinstance(trial.get("component_proposal_sha256"), str)
                ):
                    raise ValueError("Invalid independent component binding")
                component_file = (root / component).resolve(strict=True)
                if (
                    not component_file.is_relative_to(root / "component-proposals")
                    or hashlib.sha256(component_file.read_bytes()).hexdigest()
                    != trial["component_proposal_sha256"]
                ):
                    raise ValueError("Independent component input changed")
            elif allocation.get("reuse_combined_claim_plan") is not True:
                raise ValueError(
                    "Every retained-plan trial must use the serving planner receipt"
                )
        limits = expected_search_limits(allocation)
        if (
            not isinstance(configured_limits, dict)
            or any(type(value) is not int for value in configured_limits.values())
            or configured_limits != limits
        ):
            raise ValueError(
                "The runner's metered calls do not match the sealed trials"
            )
        if followup_split or free_web:
            alternate_projected += limits["components"]
        if paired_route and relative in alternate_paths:
            if followup_split or free_web:
                alternate_projected += limits["control"] + limits["treatment"]
        else:
            projected += (
                limits["control"] + limits["treatment"]
                if split_discovery
                else sum(limits.values())
            )
    if followup_split and alternate_projected != FOLLOWUP_SPLIT_ALTERNATE_LIMIT:
        raise ValueError("The alternate route must match its 314-attempt allocation")
    if free_web and (projected != 0 or alternate_projected != FREE_WEB_SEARCH_LIMIT):
        raise ValueError(
            "The free route requires 322 search slots and zero Brave attempts"
        )
    if paired_route and not alternate_paths <= known_paths:
        raise ValueError("Paired-route overlay includes an unknown allocation")
    if projected + reserved_prior_attempts > ceiling:
        raise ValueError("The launch would exceed the remaining Brave budget")
    if approved_extension and projected != 270:
        raise ValueError("The extension requires the frozen 270-attempt allocation")
    expected_projection = (
        EXPECTED_COMBINED_ARM * 2 * (expected_trials - alternate_pairs)
        if paired_route
        else 180
    )
    if split_discovery and projected != expected_projection:
        raise ValueError("Split decision does not match its authorized ceiling")
    return projected
