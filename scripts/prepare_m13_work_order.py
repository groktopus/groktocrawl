#!/usr/bin/env python3
"""Materialize a label-free milestone 13 launch from an approved allocation."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent-svc"), str(ROOT)]

from agent.research.claim_challenge import ClaimProposal

Identity = Annotated[str, Field(min_length=1, max_length=200)]
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
MAX_INPUT_BYTES = 4 * 1024 * 1024


class Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class Allowance(Record):
    search_queries: Count
    fetch_attempts: Count
    scrape_credits: Count
    model_attempts: Annotated[int, Field(ge=1, le=4)]
    elapsed_ms: Annotated[int, Field(ge=1, le=300_000)]


class TrialCase(Record):
    case_id: Annotated[str, Field(pattern=r"^m13-[0-9a-f]{12}$")]
    question: Annotated[str, Field(min_length=1, max_length=100_000)]
    repetitions: Annotated[int, Field(ge=1, le=20)]
    component_proposal: ClaimProposal | None = None


class WorkOrder(Record):
    schema_version: Literal["m13-shadow-work-order/1"]
    purpose: Literal["calibration", "decision"]
    scope_id: Identity
    policy_version: Identity
    candidate_revision: Revision
    source_cutoff: AwareDatetime
    isolation_receipt_digest: Digest
    baseline_revision: Revision
    reference_freeze_digest: Digest | None = None
    total_searches: Annotated[int, Field(ge=1, le=50)]
    preparation_search_limit: Annotated[int, Field(ge=1, le=50)] | None = None
    reuse_combined_first_pass: bool = False
    reuse_combined_claim_plan: bool = False
    total_credits: Annotated[int, Field(ge=1, le=100)]
    deadline_ms: Annotated[int, Field(ge=1, le=300_000)]
    followup: Allowance
    cases: Annotated[tuple[TrialCase, ...], Field(min_length=1, max_length=256)]

    @model_validator(mode="after")
    def validate_work_order(self) -> Self:
        if len({case.case_id for case in self.cases}) != len(self.cases):
            raise ValueError("launch case identities must be unique")
        if self.purpose == "decision":
            if self.reference_freeze_digest is None or len(self.cases) < 36:
                raise ValueError(
                    "decision launch requires a frozen reference digest and 36 distinct cases"
                )
            if self.baseline_revision == self.candidate_revision:
                raise ValueError(
                    "decision launch requires distinct pinned baseline and candidate commits"
                )
        if (
            self.followup.search_queries > self.total_searches
            or self.followup.fetch_attempts > self.total_credits
            or self.followup.scrape_credits > self.total_credits
            or self.followup.elapsed_ms > self.deadline_ms
        ):
            raise ValueError("follow-up allowance cannot exceed the total allocation")
        component_inputs = [case.component_proposal is not None for case in self.cases]
        if any(component_inputs) and (
            not all(component_inputs)
            or (
                not self.reuse_combined_first_pass
                and self.preparation_search_limit is None
            )
            or self.reuse_combined_claim_plan
        ):
            raise ValueError(
                "frozen component proposals require all cases, a retained or "
                "separately budgeted first pass, and an independent combined plan"
            )
        if self.reuse_combined_claim_plan and not self.reuse_combined_first_pass:
            raise ValueError(
                "combined claim-plan reuse requires combined first-pass reuse"
            )
        if self.reuse_combined_first_pass and self.preparation_search_limit is not None:
            raise ValueError(
                "combined first-pass reuse has no separate preparation search"
            )
        if (
            self.preparation_search_limit is not None
            and self.preparation_search_limit + self.followup.search_queries
            > self.total_searches
        ):
            raise ValueError(
                "preparation search limit must preserve the follow-up allowance"
            )
        return self


def _write_new(directory: Path, name: str, data: bytes) -> None:
    fd = os.open(
        directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _json(payload: dict) -> bytes:
    return (
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode()


def materialize(raw: bytes, launch_dir: Path) -> dict:
    """Write private trial inputs and the counterbalanced, inert work order."""
    order = WorkOrder.model_validate_json(raw)
    work_order_sha = hashlib.sha256(raw).hexdigest()
    launch_dir.mkdir(mode=0o700, exist_ok=False)
    cases_dir = launch_dir / "cases"
    cases_dir.mkdir(mode=0o700)
    (launch_dir / "receipts").mkdir(mode=0o700)
    components_dir = launch_dir / "component-proposals"
    if order.cases[0].component_proposal is not None:
        components_dir.mkdir(mode=0o700)
    steps: list[dict] = []
    allocation_number = 0

    for case in order.cases:
        for repetition in range(1, case.repetitions + 1):
            trial_id = f"{case.case_id}-{repetition:02d}"
            research_id = (
                "m13-"
                + hashlib.sha256(f"{work_order_sha}/{trial_id}".encode()).hexdigest()[
                    :24
                ]
            )
            allocation = {
                "schema_version": "claim-baseline-allocation/1",
                "objective": case.question,
                "scope_id": order.scope_id,
                "research_id": research_id,
                "policy_version": order.policy_version,
                "total_searches": order.total_searches,
                "total_credits": order.total_credits,
                "deadline_ms": order.deadline_ms,
                "followup": order.followup.model_dump(mode="json"),
            }
            if order.preparation_search_limit is not None:
                allocation["preparation_search_limit"] = order.preparation_search_limit
            if order.reuse_combined_first_pass:
                allocation["reuse_combined_first_pass"] = True
            if order.reuse_combined_claim_plan:
                allocation["reuse_combined_claim_plan"] = True
            data = _json(allocation)
            _write_new(cases_dir, f"{trial_id}.json", data)
            discovery = (
                ["ordinary_followup", "targeted_followup"]
                if allocation_number % 2 == 0
                else ["targeted_followup", "ordinary_followup"]
            )
            component_entry = {}
            if case.component_proposal is not None:
                proposal_data = _json(case.component_proposal.model_dump(mode="json"))
                _write_new(components_dir, f"{trial_id}.json", proposal_data)
                component_entry = {
                    "component_proposal_path": f"component-proposals/{trial_id}.json",
                    "component_proposal_sha256": hashlib.sha256(
                        proposal_data
                    ).hexdigest(),
                }
            steps.append(
                {
                    **component_entry,
                    "case_id": case.case_id,
                    "repetition": repetition,
                    "research_id": research_id,
                    "allocation_path": f"cases/{trial_id}.json",
                    "allocation_sha256": hashlib.sha256(data).hexdigest(),
                    "commands": [
                        {"mode": "prepare_baseline"},
                        {
                            "mode": "fixed_packet",
                            "fixed_control_first": allocation_number % 2 == 0,
                        },
                        *[
                            {"mode": arm, "reuse_plan_from": "fixed_packet"}
                            for arm in discovery
                        ],
                    ],
                }
            )
            allocation_number += 1

    launch = {
        "schema_version": "m13-materialized-shadow-launch/1",
        "purpose": order.purpose,
        "scope_id": order.scope_id,
        "policy_version": order.policy_version,
        "baseline_revision": order.baseline_revision,
        "candidate_revision": order.candidate_revision,
        "source_cutoff": order.source_cutoff.isoformat(),
        "reference_freeze_digest": order.reference_freeze_digest,
        "isolation_receipt_digest": order.isolation_receipt_digest,
        "work_order_sha256": work_order_sha,
        "trials": steps,
    }
    _write_new(launch_dir, "launch.json", _json(launch))
    return launch


class LaunchStep(Record):
    mode: Literal[
        "prepare_baseline", "fixed_packet", "ordinary_followup", "targeted_followup"
    ]
    reuse_plan_from: Literal["fixed_packet"] | None = None
    fixed_control_first: bool | None = None


def source_revision(root: Path, *, image: bool) -> str:
    """Read the embedded revision or verify an unchanged candidate checkout."""
    if image:
        revision = os.environ.get("GROKTOCRAWL_REVISION", "")
        if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
            raise ValueError("the verified image requires an embedded source revision")
        return revision
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    if subprocess.run(
        ["git", "diff-index", "--quiet", "HEAD", "--"], cwd=root
    ).returncode:
        raise ValueError("the approved launch requires an unchanged candidate checkout")
    return revision


def _read_input(path: Path) -> bytes:
    with path.open("rb") as handle:
        raw = handle.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("materialized work order exceeds its input allowance")
    return raw


def read_launch_manifest(launch_dir: Path, manifest_sha256: str) -> dict:
    raw = _read_input(launch_dir / "launch.json")
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise ValueError("launch manifest differs from the approved bytes")
    launch = json.loads(raw)
    if (
        not isinstance(launch, dict)
        or launch.get("schema_version") != "m13-materialized-shadow-launch/1"
    ):
        raise ValueError("unexpected launch manifest schema")
    return launch


def read_launch_step(
    launch_dir: Path,
    *,
    manifest_sha256: str,
    candidate_revision: str,
    trial_id: str,
    step_number: int,
) -> tuple[bytes, LaunchStep]:
    """Resolve a bounded command from a pinned, pre-materialized work order."""
    if re.fullmatch(r"m13-[0-9a-f]{12}-[0-9]{2}", trial_id) is None:
        raise ValueError("unknown trial identity")
    if not 1 <= step_number <= 4:
        raise ValueError("trial step must be in the range 1..4")

    launch = read_launch_manifest(launch_dir, manifest_sha256)
    if launch.get("candidate_revision") != candidate_revision:
        raise ValueError("checkout does not match the approved candidate revision")
    matches = [
        entry
        for entry in launch["trials"]
        if f"{entry['case_id']}-{entry['repetition']:02d}" == trial_id
    ]
    if len(matches) != 1:
        raise ValueError("trial is missing or duplicated in the approved launch")
    trial = matches[0]
    expected_path = f"cases/{trial_id}.json"
    if trial["allocation_path"] != expected_path or len(trial["commands"]) != 4:
        raise ValueError("invalid path or step count in materialized trial")
    data = _read_input(launch_dir / expected_path)
    if hashlib.sha256(data).hexdigest() != trial["allocation_sha256"]:
        raise ValueError("case allocation differs from the approved bytes")
    return data, LaunchStep.model_validate(trial["commands"][step_number - 1])


def read_component_proposal(
    launch_dir: Path, *, manifest_sha256: str, candidate_revision: str, trial_id: str
) -> tuple[bytes, str]:
    """Read a component-only proposal bound to the approved launch."""
    if re.fullmatch(r"m13-[0-9a-f]{12}-[0-9]{2}", trial_id) is None:
        raise ValueError("unknown trial identity")
    launch = read_launch_manifest(launch_dir, manifest_sha256)
    if launch.get("candidate_revision") != candidate_revision:
        raise ValueError("checkout does not match the approved candidate revision")
    matches = [
        entry
        for entry in launch["trials"]
        if f"{entry['case_id']}-{entry['repetition']:02d}" == trial_id
    ]
    if len(matches) != 1:
        raise ValueError("trial is missing or duplicated in the approved launch")
    trial = matches[0]
    expected_path = f"component-proposals/{trial_id}.json"
    digest = trial.get("component_proposal_sha256")
    if (
        trial.get("component_proposal_path") != expected_path
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        raise ValueError("invalid component proposal binding")
    dirfd = os.open(
        launch_dir / "component-proposals", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    )
    try:
        directory_info = os.fstat(dirfd)
        if (
            directory_info.st_uid != os.getuid()
            or stat.S_IMODE(directory_info.st_mode) & 0o077
        ):
            raise ValueError("component proposal directory must be private and owned")
        fd = os.open(
            f"{trial_id}.json",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=dirfd,
        )
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise ValueError(
                    "component proposal must be a private owned regular file"
                )
            data = handle.read(MAX_INPUT_BYTES + 1)
    finally:
        os.close(dirfd)
    if len(data) > MAX_INPUT_BYTES or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("component proposal differs from approved bytes")
    ClaimProposal.model_validate_json(data)
    return data, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-order", required=True, type=Path)
    parser.add_argument(
        "--launch-dir",
        required=True,
        type=Path,
        help="New directory below private experiment custody",
    )
    args = parser.parse_args()
    with args.work_order.open("rb") as handle:
        raw = handle.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("work order exceeds the input allowance")
    materialize(raw, args.launch_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
