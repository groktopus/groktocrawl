"""Describe paired outcomes by sealed per-pair serving search route, without deciding release."""

import hashlib
import json
import math
from collections import Counter, defaultdict
from statistics import mean

from m13_serving_routes import serving_route_overlay
from scripts.analyze_m13_claim_challenge import (
    _answer,
    _cluster_interval,
    _graded,
    _paired_rows,
    _recall,
)


def sealed_routes(launch, launch_sha, candidate_revision):
    raw = (launch / "launch.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != launch_sha:
        raise ValueError("The launch manifest changed")
    manifest = json.loads(raw)
    overlay = serving_route_overlay(launch, launch_sha, manifest)
    alternate_paths = set(overlay["alternate_allocation_paths"])
    if manifest.get("candidate_revision") != candidate_revision:
        raise ValueError("Route manifest differs from the frozen candidate")
    result = {}
    for row in manifest["trials"]:
        key = (row["case_id"], row["repetition"])
        if key in result:
            raise ValueError("Duplicate pair in sealed launch")
        result[key] = (
            overlay["alternate_serving_engine"]
            if row["allocation_path"] in alternate_paths
            else "brave"
        )
    return result


def report(freeze, dossier, routes):
    if (
        dossier.freeze_digest,
        dossier.baseline_revision,
        dossier.candidate_revision,
    ) != (freeze.digest(), freeze.baseline_revision, freeze.candidate_revision):
        raise ValueError("Observations differ from the frozen comparison")
    paired = _paired_rows(freeze, dossier)
    expected = {(case.case_id, rep) for case, rep, _, _ in paired["combined_job"]}
    if any(
        {(case.case_id, rep) for case, rep, _, _ in rows} != expected
        for rows in paired.values()
    ):
        raise ValueError("Comparisons do not share identical assigned pairs")
    if set(routes) != expected:
        raise ValueError("Routes must bind each assigned pair exactly once")
    counts = Counter(routes.values())
    if counts == {"brave": 37, "bing-rss": 9}:
        alternate_engine = "bing-rss"
    elif counts == {"brave": 2, "exa-mcp-lite": 44}:
        alternate_engine = "exa-mcp-lite"
    else:
        raise ValueError("Route strata do not match the 46-pair plan")
    output = {"status": "descriptive-not-a-release-decision", "strata": {}}
    if alternate_engine == "exa-mcp-lite":
        output["stratified_by"] = "combined_job_serving_engine"
        output["component_acquisition_engine"] = "exa-mcp-lite"
    for route in ("brave", alternate_engine):
        group = {}
        for name, values in paired.items():
            rows = [row for row in values if routes[(row[0].case_id, row[1])] == route]
            metrics = {}
            for label, outcome in (
                ("false", "supported"),
                ("non_supportable", "supported"),
                ("supportable", "supported"),
                ("unresolved", "abstained"),
            ):
                subset = (
                    [r for r in rows if r[0].expected != "supportable"]
                    if label == "non_supportable"
                    else [r for r in rows if r[0].expected == label]
                )
                before = [_answer(a, outcome) for _, _, a, _ in subset]
                after = [_answer(b, outcome) for _, _, _, b in subset]
                grouped = defaultdict(list)
                for (case, _, _, _), a, b in zip(subset, before, after, strict=True):
                    grouped[case.case_id].append(b - a)
                interval = (
                    _cluster_interval(grouped, freeze) if len(grouped) >= 2 else None
                )
                metrics[label] = {
                    "allocated_pairs": len(subset),
                    "distinct_cases": len(grouped),
                    "control": sum(before),
                    "treatment": sum(after),
                    "paired_delta": (sum(after) - sum(before)) / len(subset)
                    if subset
                    else None,
                    "paired_95_interval": interval,
                }
            if name == "matched_discovery":
                subset = [r for r in rows if r[0].required_contrary]
                before = [_recall(a, c.required_contrary) for c, _, a, _ in subset]
                after = [_recall(b, c.required_contrary) for c, _, _, b in subset]
                grouped = defaultdict(list)
                for (case, _, _, _), a, b in zip(subset, before, after, strict=True):
                    grouped[case.case_id].append(b - a)
                metrics["counterevidence_recall"] = {
                    "allocated_pairs": len(subset),
                    "distinct_cases": len(grouped),
                    "control": sum(before),
                    "treatment": sum(after),
                    "paired_delta": (sum(after) - sum(before)) / len(subset)
                    if subset
                    else None,
                    "paired_95_interval": _cluster_interval(grouped, freeze)
                    if len(grouped) >= 2
                    else None,
                }
            durations = [
                b.elapsed_ms - a.elapsed_ms
                for _, _, a, b in rows
                if a is not None
                and b is not None
                and a.elapsed_ms is not None
                and b.elapsed_ms is not None
            ]
            costs = [
                b.cost_microusd - a.cost_microusd
                for _, _, a, b in rows
                if a is not None
                and b is not None
                and a.cost_microusd is not None
                and b.cost_microusd is not None
            ]
            ordered_durations = sorted(durations)
            group[name] = {
                "allocated_pairs": len(rows),
                "gradable_pairs": sum(_graded(a) and _graded(b) for _, _, a, b in rows),
                "metrics": metrics,
                "latency_delta_ms": {
                    "paired_count": len(durations),
                    "mean": mean(durations) if durations else None,
                    "p95": ordered_durations[
                        math.ceil(len(ordered_durations) * 0.95) - 1
                    ]
                    if ordered_durations
                    else None,
                },
                "cost_delta_microusd": {
                    "paired_count": len(costs),
                    "mean": mean(costs) if costs else None,
                },
                "limitations": [
                    "The cost basis must be carried from the frozen dossier; estimated cost is not billed cost.",
                    "Failures remain in assigned denominators.",
                    "Route-stratum results are descriptive and do not replace the frozen release gates.",
                ],
            }
        output["strata"][route] = group
    return output
