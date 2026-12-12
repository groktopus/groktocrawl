"""Validate the sealed route assignments shared by accounting and reporting."""

from m13_capped_search_policy import validate_search_plan


def serving_route(launch_root, launch_sha, manifest):
    overlay = manifest["qualification_route_overlay"]
    if overlay.get("schema_version") == "m13-single-route-overlay/1":
        validate_search_plan(
            launch_root,
            launch_sha,
            {"control": 2, "treatment": 2, "components": 3},
            0,
            split_discovery=True,
            paired_route=True,
            frozen_components=True,
            separate_components=True,
            free_web=True,
        )
        return overlay["serving_engine"], {
            trial["allocation_path"] for trial in manifest["trials"]
        }
    alternate_engine = overlay["alternate_serving_engine"]
    if alternate_engine == "exa-mcp-lite":
        validate_search_plan(
            launch_root,
            launch_sha,
            {"control": 2, "treatment": 2, "components": 3},
            481,
            split_discovery=True,
            paired_route=True,
            frozen_components=True,
            separate_components=True,
            followup_split=True,
        )
    else:
        validate_search_plan(
            launch_root,
            launch_sha,
            {"control": 2, "treatment": 2, "components": 2},
            345,
            require_reuse=True,
            split_discovery=True,
            paired_route=True,
        )
    return alternate_engine, set(overlay["alternate_allocation_paths"])
