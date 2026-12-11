"""Describe paired outcomes by sealed per-pair search ceiling, without deciding release."""

import json
import math
from collections import defaultdict
from statistics import mean

from m13_capped_search_policy import validate_search_plan
from scripts.analyze_m13_claim_challenge import (
    _answer,
    _cluster_interval,
    _graded,
    _paired_rows,
    _recall,
)


def sealed_ceilings(launch, launch_sha, candidate_revision):
    validate_search_plan(
        launch,
        launch_sha,
        {"control": 2, "treatment": 2, "components": 2},
        337,
        require_reuse=True,
        split_discovery=True,
        mixed_decision=True,
    )
    manifest = json.loads((launch / "launch.json").read_bytes())
    if manifest.get("candidate_revision") != candidate_revision:
        raise ValueError("Ceiling manifest differs from the frozen candidate")
    result = {}
    for row in manifest["trials"]:
        key = (row["case_id"], row["repetition"])
        if key in result:
            raise ValueError("Duplicate pair in sealed launch")
        result[key] = json.loads((launch / row["allocation_path"]).read_bytes())[
            "total_searches"
        ]
    return result


def report(freeze, dossier, ceilings):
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
    if set(ceilings) != expected or any(
        type(v) is not int or v not in (1, 2) for v in ceilings.values()
    ):
        raise ValueError("Ceilings must bind each assigned pair exactly once")
    if list(ceilings.values()).count(1) != 13 or list(ceilings.values()).count(2) != 33:
        raise ValueError("Ceiling strata do not match the 46-pair plan")
    output = {"status": "descriptive-not-a-release-decision", "strata": {}}
    for budget in (1, 2):
        group = {}
        for name, values in paired.items():
            rows = [
                row for row in values if ceilings[(row[0].case_id, row[1])] == budget
            ]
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
                    "Budget-stratum results are descriptive and do not replace the frozen release gates.",
                ],
            }
        output["strata"][str(budget)] = group
    return output
