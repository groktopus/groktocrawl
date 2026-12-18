"""Bind a sealed, label-free component claim to a retained first-pass input.

This does not authorize dispatch or alter the combined-job candidate. The
caller must separately isolate the sealed input and enforce the work order.
"""

import hashlib
import re

from agent.research.claim_challenge import ClaimProposal
from agent.research.claim_planner import ClaimPlanResult, claim_plan_input_digest
from agent.research.claim_retrieval import followup_passages
from agent.research.claim_shadow import (
    _MAX_PLANNER_EVIDENCE_CHARS,
    ShadowJob,
    _validate_baseline,
)

_MAX_PROPOSAL_BYTES = 64 * 1024


async def bind_frozen_component_plan(
    job: ShadowJob, proposal_bytes: bytes, expected_sha256: str
) -> ClaimPlanResult:
    """Validate a precommitted claim and bind it to this exact first pass."""
    if (
        not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
        or len(proposal_bytes) > _MAX_PROPOSAL_BYTES
        or hashlib.sha256(proposal_bytes).hexdigest() != expected_sha256
    ):
        raise ValueError("component proposal differs from its sealed digest")
    proposal = ClaimProposal.model_validate_json(proposal_bytes)
    _validate_baseline(job)
    evidence = await followup_passages(
        list(job.baseline_captures),
        scope_id=job.scope_id,
        research_id=job.research_id,
        query=job.objective,
        chars=_MAX_PLANNER_EVIDENCE_CHARS,
    )
    context = "\n\n".join(
        passage.quote for source in evidence for passage in source.passages
    )
    return ClaimPlanResult(
        status="proposed",
        proposals=(proposal,),
        input_digest=claim_plan_input_digest(job.objective, context),
    )
