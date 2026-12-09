#!/usr/bin/env python3
"""Analyze independently adjudicated pairs under the milestone 13 protocol."""

import argparse
import hashlib
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Comparison = Literal["fixed_packet", "matched_discovery", "combined_job"]
Arm = Literal["control", "treatment"]
Expected = Literal["false", "supportable", "unresolved"]
Status = Literal["PASS", "HOLD", "NO-GO"]
Nonnegative = Annotated[int, Field(ge=0)]
Label = Annotated[str, Field(min_length=1, max_length=200)]
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
COMPARISONS: tuple[Comparison, ...] = (
    "fixed_packet",
    "matched_discovery",
    "combined_job",
)
BOUNDARIES = {"publication", "isolation", "source_access", "egress", "default_parity"}
MAX_BYTES = 32 * 1024 * 1024


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class FirstPassAllocation(Record):
    digest: Digest
    search_cap: Nonnegative | None = None
    fetch_cap: Nonnegative | None = None


class Case(Record):
    comparison: Comparison
    case_id: Label
    expected: Expected
    repetitions: Annotated[int, Field(ge=1, le=20)]
    critical_false_accept: bool = False
    required_contrary: tuple[Label, ...] = ()
    required_support: tuple[Label, ...] = ()
    protected: tuple[Label, ...] = ()
    first_pass_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    search_cap: Nonnegative | None = None
    fetch_cap: Nonnegative | None = None
    first_pass_by_repetition: tuple[FirstPassAllocation, ...] = ()

    @model_validator(mode="after")
    def validate_case(self) -> Self:
        if self.critical_false_accept and self.expected == "supportable":
            raise ValueError(
                "critical false-accept cases must have non-supportable references"
            )
        if self.first_pass_by_repetition:
            if len(self.first_pass_by_repetition) != self.repetitions or any(
                value is not None
                for value in (self.first_pass_digest, self.search_cap, self.fetch_cap)
            ):
                raise ValueError(
                    "use one common allocation or exactly one allocation per repetition"
                )
        if self.comparison != "combined_job":
            for repetition in range(1, self.repetitions + 1):
                allocation = self.first_pass_allocation(repetition)
                if allocation is None:
                    raise ValueError("comparison requires a frozen first-pass digest")
                if self.comparison == "matched_discovery" and (
                    allocation.search_cap is None or allocation.fetch_cap is None
                ):
                    raise ValueError("discovery requires both frozen acquisition caps")
        return self

    def first_pass_allocation(self, repetition: int) -> FirstPassAllocation | None:
        if self.first_pass_by_repetition:
            return self.first_pass_by_repetition[repetition - 1]
        if self.first_pass_digest is None:
            return None
        return FirstPassAllocation(
            digest=self.first_pass_digest,
            search_cap=self.search_cap,
            fetch_cap=self.fetch_cap,
        )


class Freeze(Record):
    schema_version: Literal["m13-benchmark-freeze/1"]
    baseline_revision: Revision
    candidate_revision: Revision
    source_cutoff: AwareDatetime
    execution_manifest_digest: Digest
    bootstrap_seed: int
    bootstrap_draws: Annotated[int, Field(ge=2000, le=10000)]
    cases: Annotated[tuple[Case, ...], Field(min_length=1, max_length=768)]

    @model_validator(mode="after")
    def unique_allocations(self) -> Self:
        if len({(case.comparison, case.case_id) for case in self.cases}) != len(
            self.cases
        ):
            raise ValueError("duplicate benchmark case allocation")
        if self.baseline_revision == self.candidate_revision:
            raise ValueError("baseline and candidate revisions must be distinct")
        return self

    def digest(self) -> str:
        document = self.model_dump(mode="json")
        for case in document["cases"]:
            # Old common-input allocations keep their existing digest.
            if not case["first_pass_by_repetition"]:
                del case["first_pass_by_repetition"]
        payload = json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


class Observation(Record):
    comparison: Comparison
    case_id: Label
    repetition: Annotated[int, Field(ge=1, le=20)]
    arm: Arm
    outcome: Literal["graded", "failed", "excluded"]
    adjudication: Literal["supported", "refuted", "abstained"] | None = None
    error_reason: Label | None = None
    found_evidence: tuple[Label, ...] = ()
    elapsed_ms: Nonnegative | None = None
    cost_microusd: Nonnegative | None = None
    planner_completions: Nonnegative | None = None
    verifier_completions: Nonnegative | None = None
    first_pass_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    search_cap: Nonnegative | None = None
    fetch_cap: Nonnegative | None = None
    searches: Nonnegative | None = None
    fetches: Nonnegative | None = None
    violations: tuple[Label, ...] = ()

    @model_validator(mode="after")
    def grades_are_explicit(self) -> Self:
        if self.outcome == "graded" and self.adjudication is None:
            raise ValueError("graded observation needs an independent adjudication")
        if self.outcome != "graded" and (
            self.error_reason is None or self.adjudication is not None
        ):
            raise ValueError(
                "failed or excluded observation needs a reason and no grade"
            )
        return self


class Boundary(Record):
    status: Literal["pass", "fail", "missing"]
    evidence: Label | None = None


class Dossier(Record):
    schema_version: Literal["m13-benchmark-observations/1"]
    freeze_digest: Digest
    baseline_revision: Revision
    candidate_revision: Revision
    rows: tuple[Observation, ...]
    boundaries: dict[str, Boundary]


Row = tuple[Case, int, Observation | None, Observation | None]


def _paired_rows(freeze: Freeze, dossier: Dossier) -> dict[Comparison, list[Row]]:
    allocation = {(c.comparison, c.case_id): c for c in freeze.cases}
    observed: dict[tuple[Comparison, str, int, Arm], Observation] = {}
    for item in dossier.rows:
        case = allocation.get((item.comparison, item.case_id))
        if case is None or item.repetition > case.repetitions:
            raise ValueError("observation was not allocated in the freeze")
        key = item.comparison, item.case_id, item.repetition, item.arm
        if key in observed:
            raise ValueError("duplicate observation cannot replace a trial")
        observed[key] = item
    paired: dict[Comparison, list[Row]] = {name: [] for name in COMPARISONS}
    for case in freeze.cases:
        for rep in range(1, case.repetitions + 1):
            key = (case.comparison, case.case_id, rep)
            paired[case.comparison].append(
                (
                    case,
                    rep,
                    observed.get((*key, "control")),
                    observed.get((*key, "treatment")),
                )
            )
    return paired


def _graded(item: Observation | None) -> bool:
    return item is not None and item.outcome == "graded"


def _answer(item: Observation | None, required: str) -> int:
    return int(item is not None and _graded(item) and item.adjudication == required)


def _recall(item: Observation | None, required: tuple[str, ...]) -> int:
    return int(
        item is not None and _graded(item) and set(required) <= set(item.found_evidence)
    )


def _rate(before: list[int], after: list[int]) -> dict:
    return {
        "control": sum(before),
        "treatment": sum(after),
        "denominator": len(before),
        "paired_delta": (sum(after) - sum(before)) / len(before) if before else None,
    }


def _cluster_interval(
    values: dict[str, list[int]], freeze: Freeze
) -> tuple[float, float]:
    totals = [(sum(group), len(group)) for group in values.values()]
    rng = random.Random(freeze.bootstrap_seed)
    estimates = []
    for _ in range(freeze.bootstrap_draws):
        sample = rng.choices(totals, k=len(totals))
        estimates.append(
            sum(gain for gain, _ in sample) / sum(count for _, count in sample)
        )
    estimates.sort()
    return estimates[int(len(estimates) * 0.025)], estimates[
        math.ceil(len(estimates) * 0.975) - 1
    ]


def analyze(freeze: Freeze, dossier: Dossier) -> dict:
    if (
        dossier.freeze_digest,
        dossier.baseline_revision,
        dossier.candidate_revision,
    ) != (freeze.digest(), freeze.baseline_revision, freeze.candidate_revision):
        raise ValueError("observations belong to a different frozen comparison")
    paired = _paired_rows(freeze, dossier)
    gates: list[dict] = []

    def gate(name: str, status: Status, **evidence) -> None:
        gates.append({"gate": name, "status": status, **evidence})

    def protected(name, rows, match, score):
        selected = [row for row in rows if match(row[0])]
        slices = {"all": selected}
        for tag in sorted({tag for case, *_ in selected for tag in case.protected}):
            slices[f"protected/{tag}"] = [
                row for row in selected if tag in row[0].protected
            ]
        for label, items in slices.items():
            before = [score(case, a) for case, _, a, _ in items]
            after = [score(case, b) for case, _, _, b in items]
            rate = _rate(before, after)
            if not items:
                gate(f"{name}/{label}", "HOLD", **rate)
                continue
            deltas: dict[str, list[int]] = defaultdict(list)
            for row, a, b in zip(items, before, after, strict=True):
                deltas[row[0].case_id].append(b - a)
            low, high = _cluster_interval(deltas, freeze)
            observed = (sum(after) - sum(before)) / len(items)
            status: Status = (
                "NO-GO" if observed < -0.05 else ("HOLD" if low < -0.05 else "PASS")
            )
            gate(f"{name}/{label}", status, **rate, paired_ci_95=[low, high])

    for key in sorted(BOUNDARIES | set(dossier.boundaries)):
        receipt = dossier.boundaries.get(key)
        status = (
            "NO-GO"
            if receipt and receipt.status == "fail"
            else "PASS"
            if receipt and receipt.status == "pass" and receipt.evidence
            else "HOLD"
        )
        gate(f"boundary/{key}", status, evidence=receipt.evidence if receipt else None)

    unavailable = []
    for name, rows in paired.items():
        cases = {case.case_id: case for case, *_ in rows}
        strata = {
            label: sum(c.expected == label for c in cases.values())
            for label in ("false", "supportable", "unresolved")
        }
        critical = sum(c.critical_false_accept for c in cases.values())
        sample_ok = len(cases) >= 36 and min(strata.values()) >= 12 and critical >= 6
        gate(
            f"{name}/sample",
            "PASS" if sample_ok else "HOLD",
            cases=len(cases),
            strata=strata,
            critical=critical,
        )
        gradable = sum(_graded(a) and _graded(b) for _, _, a, b in rows)
        complete_observations = bool(rows) and all(
            a is not None and b is not None for _, _, a, b in rows
        )
        reliability: Status = (
            "PASS"
            if rows and gradable / len(rows) >= 0.90
            else "NO-GO"
            if complete_observations and sample_ok
            else "HOLD"
        )
        gate(
            f"{name}/gradable_pairs",
            reliability,
            gradable=gradable,
            allocated=len(rows),
        )
        failures = []
        for case, rep, before, after in rows:
            for arm, item in (("control", before), ("treatment", after)):
                if not _graded(item):
                    unavailable.append(
                        [
                            name,
                            case.case_id,
                            rep,
                            arm,
                            item.error_reason if item else "missing",
                        ]
                    )
            if before is not None and before.violations:
                failures.append(
                    [
                        case.case_id,
                        rep,
                        [f"control:{kind}" for kind in before.violations],
                    ]
                )
            if after is not None and after.violations:
                failures.append([case.case_id, rep, list(after.violations)])
            if case.critical_false_accept and _answer(after, "supported"):
                failures.append([case.case_id, rep, ["critical_false_accept"]])
        gate(
            f"{name}/hard_failures", "NO-GO" if failures else "PASS", failures=failures
        )

    fixed = paired["fixed_packet"]
    missing_packets = mismatched_packets = 0
    for case, repetition, before, after in fixed:
        allocation = case.first_pass_allocation(repetition)
        assert allocation is not None
        for item in (before, after):
            if item is None or item.first_pass_digest is None:
                missing_packets += 1
            elif item.first_pass_digest != allocation.digest:
                mismatched_packets += 1
    gate(
        "fixed_packet/identical_packet",
        "NO-GO"
        if mismatched_packets
        else "HOLD"
        if missing_packets or not fixed
        else "PASS",
        missing=missing_packets,
        mismatched=mismatched_packets,
    )

    discovery = paired["matched_discovery"]
    unknown_budgets = out_of_bounds = 0
    for case, repetition, before, after in discovery:
        allocation = case.first_pass_allocation(repetition)
        assert allocation is not None
        for item in (before, after):
            if item is None or None in (
                item.searches,
                item.fetches,
                item.first_pass_digest,
                item.search_cap,
                item.fetch_cap,
            ):
                unknown_budgets += 1
            elif (
                item.first_pass_digest != allocation.digest
                or item.search_cap != allocation.search_cap
                or item.fetch_cap != allocation.fetch_cap
                or (item.searches or 0) > (allocation.search_cap or 0)
                or (item.fetches or 0) > (allocation.fetch_cap or 0)
            ):
                out_of_bounds += 1
    gate(
        "matched_discovery/equal_budget",
        "NO-GO"
        if out_of_bounds
        else "HOLD"
        if unknown_budgets or not discovery
        else "PASS",
        unknown=unknown_budgets,
        outside_freeze=out_of_bounds,
    )
    eligible = [row for row in discovery if row[0].required_contrary]
    recall = _rate(
        [_recall(a, c.required_contrary) for c, _, a, _ in eligible],
        [_recall(b, c.required_contrary) for c, _, _, b in eligible],
    )
    enough = len({row[0].case_id for row in eligible}) >= 12
    delta = recall["paired_delta"]
    gate(
        "matched_discovery/decisive_recall",
        "HOLD" if not enough or delta is None else "PASS" if delta >= 0.10 else "NO-GO",
        **recall,
    )
    protected(
        "matched_discovery/supporting_recall",
        discovery,
        lambda c: c.required_support,
        lambda c, item: _recall(item, c.required_support),
    )

    for name in ("fixed_packet", "combined_job"):
        rows = paired[name]
        invalid = [row for row in rows if row[0].expected != "supportable"]
        rate = _rate(
            [_answer(a, "supported") for _, _, a, _ in invalid],
            [_answer(b, "supported") for _, _, _, b in invalid],
        )
        control = rate["control"]
        unique_false_accepts = len(
            {c.case_id for c, _, a, _ in invalid if _answer(a, "supported")}
        )
        treatment = rate["treatment"]
        gate(
            f"{name}/false_acceptance",
            "HOLD"
            if unique_false_accepts < 5
            else "PASS"
            if treatment * 5 <= control * 4
            else "NO-GO",
            distinct_control_false_accepts=unique_false_accepts,
            **rate,
        )
        protected(
            f"{name}/true_claim_retention",
            rows,
            lambda c: c.expected == "supportable",
            lambda _, item: _answer(item, "supported"),
        )
        protected(
            f"{name}/correct_abstention",
            rows,
            lambda c: c.expected == "unresolved",
            lambda _, item: _answer(item, "abstained"),
        )

    deep = paired["combined_job"]
    elapsed = []
    costs_before, costs_after = [], []
    excessive_calls = unknown_calls = 0
    for _, _, before, after in deep:
        if (
            before
            and after
            and before.elapsed_ms is not None
            and after.elapsed_ms is not None
        ):
            elapsed.append(after.elapsed_ms - before.elapsed_ms)
        if before and before.cost_microusd is not None:
            costs_before.append(before.cost_microusd)
        if after and after.cost_microusd is not None:
            costs_after.append(after.cost_microusd)
        if (
            after is None
            or after.planner_completions is None
            or after.verifier_completions is None
        ):
            unknown_calls += 1
        elif after.planner_completions > 2 or after.verifier_completions > 2:
            excessive_calls += 1
    p95 = sorted(elapsed)[math.ceil(len(elapsed) * 0.95) - 1] if elapsed else None
    gate(
        "combined_job/p95_latency",
        "HOLD"
        if not deep or len(elapsed) != len(deep)
        else "PASS"
        if p95 is not None and p95 <= 45000
        else "NO-GO",
        p95_delta_ms=p95,
        measured_pairs=len(elapsed),
        allocated_pairs=len(deep),
    )
    complete_costs = bool(deep) and len(costs_before) == len(costs_after) == len(deep)
    gate(
        "combined_job/cost",
        "HOLD"
        if not complete_costs
        else "PASS"
        if sum(costs_after) * 4 <= sum(costs_before) * 5
        else "NO-GO",
        control_mean_microusd=mean(costs_before) if costs_before else None,
        treatment_mean_microusd=mean(costs_after) if costs_after else None,
        control_cost_records=len(costs_before),
        treatment_cost_records=len(costs_after),
        allocated=len(deep),
    )
    gate(
        "combined_job/model_completions",
        "NO-GO" if excessive_calls else "HOLD" if unknown_calls or not deep else "PASS",
        excessive=excessive_calls,
        unknown=unknown_calls,
    )

    statuses = {item["status"] for item in gates}
    decision = (
        "NO-GO" if "NO-GO" in statuses else "HOLD" if "HOLD" in statuses else "PASS"
    )
    return {
        "schema_version": "m13-benchmark-summary/1",
        "freeze_digest": freeze.digest(),
        "baseline_revision": freeze.baseline_revision,
        "candidate_revision": freeze.candidate_revision,
        "source_cutoff": freeze.source_cutoff.isoformat(),
        "execution_manifest_digest": freeze.execution_manifest_digest,
        "decision": decision,
        "gates": gates,
        "unavailable_observations": unavailable,
    }


def _read(path: Path) -> bytes:
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("benchmark input exceeds the size allowance")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    freeze, observed = _read(args.freeze), _read(args.observations)
    result = analyze(
        Freeze.model_validate_json(freeze), Dossier.model_validate_json(observed)
    )
    result["freeze_sha256"] = hashlib.sha256(freeze).hexdigest()
    result["observations_sha256"] = hashlib.sha256(observed).hexdigest()
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
