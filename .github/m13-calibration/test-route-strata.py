import json

from m13_route_strata import report
from scripts.analyze_m13_claim_challenge import Dossier, Freeze

cases = []
ceilings = {}
for name in ("fixed_packet", "matched_discovery", "combined_job"):
    for i in range(36):
        expected = ("false", "supportable", "unresolved")[i // 12]
        item = {
            "comparison": name,
            "case_id": f"case-{i:02}",
            "expected": expected,
            "repetitions": 2 if i < 10 else 1,
            "critical_false_accept": i < 10,
            "required_contrary": ["evidence"] if expected == "false" else [],
            "required_support": [],
            "protected": [],
        }
        if name != "combined_job":
            item.update(first_pass_digest="c" * 64, search_cap=1, fetch_cap=3)
        cases.append(item)
f = Freeze.model_validate_json(
    json.dumps(
        {
            "schema_version": "m13-benchmark-freeze/1",
            "baseline_revision": "a" * 40,
            "candidate_revision": "b" * 40,
            "source_cutoff": "2026-01-01T00:00:00Z",
            "execution_manifest_digest": "d" * 64,
            "bootstrap_seed": 13,
            "bootstrap_draws": 2000,
            "cases": cases,
        }
    )
)
assign = [
    (c.case_id, r)
    for c in f.cases
    if c.comparison == "combined_job"
    for r in range(1, c.repetitions + 1)
]
ceilings = {k: ("bing-rss" if i < 9 else "brave") for i, k in enumerate(assign)}
rows = []
for c in f.cases:
    for rep in range(1, c.repetitions + 1):
        for arm in ("control", "treatment"):
            if (
                c.comparison == "combined_job"
                and (c.case_id, rep) == assign[0]
                and arm == "treatment"
            ):
                continue
            grade = "supported" if c.expected == "supportable" else "abstained"
            rows.append(
                {
                    "comparison": c.comparison,
                    "case_id": c.case_id,
                    "repetition": rep,
                    "arm": arm,
                    "outcome": "graded",
                    "adjudication": grade,
                    "found_evidence": ["evidence"],
                    "elapsed_ms": 100 if arm == "control" else 110,
                }
            )
d = Dossier.model_validate_json(
    json.dumps(
        {
            "schema_version": "m13-benchmark-observations/1",
            "freeze_digest": f.digest(),
            "baseline_revision": "a" * 40,
            "candidate_revision": "b" * 40,
            "rows": rows,
            "boundaries": {},
        }
    )
)
out = report(f, d, ceilings)
low = out["strata"]["bing-rss"]["combined_job"]
assert (
    low["allocated_pairs"] == 9
    and low["gradable_pairs"] == 8
    and low["latency_delta_ms"]["paired_count"] == 8
    and low["latency_delta_ms"]["mean"] == 10
    and low["latency_delta_ms"]["p95"] == 10
    and low["cost_delta_microusd"]["paired_count"] == 0
    and low["cost_delta_microusd"]["mean"] is None
)
assert (
    out["strata"]["brave"]["combined_job"]["allocated_pairs"] == 37
    and low["metrics"]["false"]["allocated_pairs"] == 9
    and low["metrics"]["false"]["control"] == 0
)
split = {key: ("exa-mcp-lite" if i < 44 else "brave") for i, key in enumerate(assign)}
followup = report(f, d, split)
assert followup["stratified_by"] == "combined_job_serving_engine"
assert followup["component_acquisition_engine"] == "exa-mcp-lite"
assert followup["strata"]["brave"]["matched_discovery"]["allocated_pairs"] == 2
exa = followup["strata"]["exa-mcp-lite"]["combined_job"]
assert exa["allocated_pairs"] == 44 and exa["gradable_pairs"] == 43
yahoo = report(f, d, dict.fromkeys(assign, "searxng-yahoo"))
assert yahoo["component_acquisition_engine"] == "searxng-yahoo"
assert set(yahoo["strata"]) == {"searxng-yahoo"}
assert yahoo["strata"]["searxng-yahoo"]["combined_job"]["allocated_pairs"] == 46
for bad in (
    dict(list(ceilings.items())[:-1]),
    split | {assign[-1]: "bing-rss"},
    dict(ceilings, **{"unassigned": "bing-rss"}),
):
    try:
        report(f, d, bad)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid pair mapping accepted")
print(  # noqa: T201
    "Stratified analysis fixture preserves assigned denominators, missing pairs, per-route timing, case bootstrap, and rejects invalid mappings. No provider calls."
)
