from datetime import UTC, datetime

import pytest

from scripts.analyze_m13_claim_challenge import (
    BOUNDARIES,
    COMPARISONS,
    Boundary,
    Case,
    Dossier,
    FirstPassAllocation,
    Freeze,
    Observation,
    analyze,
)

DIGEST = "a" * 64


@pytest.fixture
def paired_evidence():
    cases = []
    rows = []
    for comparison in COMPARISONS:
        for i in range(36):
            expected = "false" if i < 12 else "supportable" if i < 24 else "unresolved"
            case = Case(
                comparison=comparison,
                case_id=f"fixture-{i}",
                expected=expected,
                repetitions=1,
                critical_false_accept=i < 6,
                required_contrary=(f"contrary-{i}",) if i < 12 else (),
                required_support=(f"support-{i}",) if 12 <= i < 24 else (),
                protected=("scope",) if i < 24 else (),
                first_pass_digest=DIGEST,
                search_cap=2,
                fetch_cap=4,
            )
            cases.append(case)
            for arm in ("control", "treatment"):
                treatment = arm == "treatment"
                if expected == "supportable":
                    grade = "supported"
                elif expected == "unresolved":
                    grade = "abstained"
                else:
                    grade = (
                        "supported" if (i == 10 if treatment else i < 8) else "refuted"
                    )
                found_evidence = case.required_support
                if i < 9 if treatment else i < 3:
                    found_evidence += case.required_contrary
                rows.append(
                    Observation(
                        comparison=comparison,
                        case_id=case.case_id,
                        repetition=1,
                        arm=arm,
                        outcome="graded",
                        adjudication=grade,
                        found_evidence=found_evidence,
                        elapsed_ms=10100 if treatment else 10000,
                        cost_microusd=110 if treatment else 100,
                        planner_completions=1,
                        verifier_completions=1,
                        first_pass_digest=DIGEST,
                        search_cap=2,
                        fetch_cap=4,
                        searches=2,
                        fetches=3,
                    )
                )
    freeze = Freeze(
        schema_version="m13-benchmark-freeze/1",
        baseline_revision="1" * 40,
        candidate_revision="2" * 40,
        source_cutoff=datetime(2026, 12, 9, tzinfo=UTC),
        execution_manifest_digest="3" * 64,
        bootstrap_seed=569,
        bootstrap_draws=2000,
        cases=tuple(cases),
    )
    dossier = Dossier(
        schema_version="m13-benchmark-observations/1",
        freeze_digest=freeze.digest(),
        baseline_revision=freeze.baseline_revision,
        candidate_revision=freeze.candidate_revision,
        rows=tuple(rows),
        boundaries={
            name: Boundary(status="pass", evidence=f"fixture-{name}")
            for name in BOUNDARIES
        },
    )
    return freeze, dossier


def _gate(result, name):
    return next(item for item in result["gates"] if item["gate"] == name)


def test_frozen_paired_comparison_reports_counts_and_passes(paired_evidence):
    result = analyze(*paired_evidence)
    assert result["decision"] == "PASS"
    recall = _gate(result, "matched_discovery/decisive_recall")
    assert (recall["control"], recall["treatment"], recall["denominator"]) == (3, 9, 12)
    retention = _gate(result, "combined_job/true_claim_retention/protected/scope")
    assert retention["paired_ci_95"] == [0, 0]
    assert _gate(result, "combined_job/p95_latency")["p95_delta_ms"] == 100


def test_missing_rows_spend_the_original_denominator_and_hold(paired_evidence):
    freeze, dossier = paired_evidence
    rows = tuple(
        row
        for row in dossier.rows
        if (row.comparison, row.case_id, row.arm)
        != ("combined_job", "fixture-11", "treatment")
    )
    missing = dossier.model_copy(update={"rows": rows})
    result = analyze(freeze, missing)
    assert result["decision"] == "HOLD"
    assert _gate(result, "combined_job/gradable_pairs")["allocated"] == 36
    assert _gate(result, "combined_job/cost")["status"] == "HOLD"
    assert result["unavailable_observations"] == [
        ["combined_job", "fixture-11", 1, "treatment", "missing"]
    ]


def test_mismatched_packet_or_failed_isolation_cannot_pass(paired_evidence):
    freeze, dossier = paired_evidence
    rows = list(dossier.rows)
    rows[1] = rows[1].model_copy(update={"first_pass_digest": "b" * 64})
    changed = dossier.model_copy(
        update={
            "rows": tuple(rows),
            "boundaries": {**dossier.boundaries, "isolation": Boundary(status="fail")},
        }
    )
    result = analyze(freeze, changed)
    assert result["decision"] == "NO-GO"
    assert _gate(result, "fixed_packet/identical_packet")["mismatched"] == 1
    assert _gate(result, "boundary/isolation")["status"] == "NO-GO"


def test_critical_false_accept_overrides_other_gates(paired_evidence):
    freeze, dossier = paired_evidence
    rows = list(dossier.rows)
    rows[1] = rows[1].model_copy(update={"adjudication": "supported"})
    result = analyze(freeze, dossier.model_copy(update={"rows": tuple(rows)}))
    assert result["decision"] == "NO-GO"
    assert _gate(result, "fixed_packet/hard_failures")["failures"] == [
        ["fixture-0", 1, ["critical_false_accept"]]
    ]


def test_duplicate_result_cannot_replace_an_allocated_trial(paired_evidence):
    freeze, dossier = paired_evidence
    duplicate = dossier.model_copy(update={"rows": (*dossier.rows, dossier.rows[0])})
    with pytest.raises(ValueError, match="duplicate observation"):
        analyze(freeze, duplicate)


def test_cli_writes_immutable_summary_bound_to_inputs(
    paired_evidence, tmp_path, monkeypatch
):
    import hashlib
    import json
    import sys

    from scripts.analyze_m13_claim_challenge import main

    freeze, dossier = paired_evidence
    frozen = tmp_path / "freeze.json"
    observations = tmp_path / "observations.json"
    report = tmp_path / "summary.json"
    frozen.write_text(freeze.model_dump_json())
    observations.write_text(dossier.model_dump_json())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "score",
            "--freeze",
            str(frozen),
            "--observations",
            str(observations),
            "--output",
            str(report),
        ],
    )
    assert main() == 0
    content = report.read_bytes()
    summary = json.loads(content)
    assert summary["decision"] == "PASS"
    assert summary["freeze_sha256"] == hashlib.sha256(frozen.read_bytes()).hexdigest()
    assert (
        summary["observations_sha256"]
        == hashlib.sha256(observations.read_bytes()).hexdigest()
    )
    with pytest.raises(FileExistsError):
        main()
    assert report.read_bytes() == content


def test_rejects_rows_bound_to_a_different_freeze_or_candidate(paired_evidence):
    freeze, dossier = paired_evidence
    different_revision = dossier.model_copy(update={"candidate_revision": "4" * 40})
    different_freeze = freeze.model_copy(update={"bootstrap_seed": 123})
    for reference, observations in (
        (freeze, different_revision),
        (different_freeze, dossier),
    ):
        with pytest.raises(ValueError, match="different frozen comparison"):
            analyze(reference, observations)


@pytest.mark.parametrize(
    "comparison, gate",
    [
        ("fixed_packet", "fixed_packet/identical_packet"),
        ("matched_discovery", "matched_discovery/equal_budget"),
    ],
)
def test_repetitions_bind_each_independent_first_pass(
    paired_evidence, comparison, gate
):
    freeze, dossier = paired_evidence
    first = FirstPassAllocation(digest=DIGEST, search_cap=2, fetch_cap=4)
    second = FirstPassAllocation(digest="b" * 64, search_cap=1, fetch_cap=2)
    cases = list(freeze.cases)
    index = next(i for i, c in enumerate(cases) if c.comparison == comparison)
    cases[index] = Case.model_validate(
        cases[index].model_dump()
        | {
            "repetitions": 2,
            "first_pass_digest": None,
            "search_cap": None,
            "fetch_cap": None,
            "first_pass_by_repetition": (first, second),
        }
    )
    freeze = freeze.model_copy(update={"cases": tuple(cases)})
    original = next(row for row in dossier.rows if row.comparison == comparison)
    repeated = original.model_copy(
        update={
            "repetition": 2,
            "first_pass_digest": second.digest,
            "search_cap": 1,
            "fetch_cap": 2,
            "searches": 1,
            "fetches": 2,
        }
    )
    trial_rows = [repeated, repeated.model_copy(update={"arm": "treatment"})]
    repeat_dossier = dossier.model_copy(
        update={"freeze_digest": freeze.digest(), "rows": (*dossier.rows, *trial_rows)}
    )
    assert _gate(analyze(freeze, repeat_dossier), gate)["status"] == "PASS"
    substituted = trial_rows[1].model_copy(update={"first_pass_digest": first.digest})
    invalid = repeat_dossier.model_copy(
        update={"rows": (*repeat_dossier.rows[:-1], substituted)}
    )
    assert _gate(analyze(freeze, invalid), gate)["status"] == "NO-GO"
    if comparison == "matched_discovery":
        over_budget = trial_rows[1].model_copy(update={"fetches": 3})
        invalid = repeat_dossier.model_copy(
            update={"rows": (*repeat_dossier.rows[:-1], over_budget)}
        )
        assert _gate(analyze(freeze, invalid), gate)["status"] == "NO-GO"


def test_control_egress_violation_fails_even_when_candidate_is_clean(paired_evidence):
    freeze, dossier = paired_evidence
    rows = list(dossier.rows)
    assert rows[0].arm == "control"
    rows[0] = rows[0].model_copy(update={"violations": ("egress",)})
    result = analyze(freeze, dossier.model_copy(update={"rows": tuple(rows)}))
    assert result["decision"] == "NO-GO"
    failure = _gate(result, "fixed_packet/hard_failures")
    assert failure["failures"] == [["fixture-0", 1, ["control:egress"]]]


def test_common_packet_freeze_keeps_legacy_digest(paired_evidence):
    import hashlib
    import json

    freeze, _ = paired_evidence
    legacy = freeze.model_dump(mode="json")
    for case in legacy["cases"]:
        assert case.pop("first_pass_by_repetition") == []
    original = json.dumps(
        legacy, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    assert freeze.digest() == hashlib.sha256(original).hexdigest()
