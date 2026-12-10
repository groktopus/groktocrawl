"""Measure incumbent synthesis on the exact packets used by the verifier."""

import asyncio
import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path

from agent.exceptions import RetryableRateLimitError
from agent.llm import (
    LLMClient,
    ProviderCall,
    ProviderOutputError,
    collect_provider_calls,
)
from agent.research.claim_shadow_store import ShadowReceiptBundle
from agent.research.claim_verifier import assessment_payload
from agent.research.prompts import SYSTEM_PROMPT

from scripts.run_m13_deep_pair import write_receipt

_SYSTEM_PROMPT = (
    SYSTEM_PROMPT + "\n\nAssess the supplied claim under its evidence obligation. "
    "Use the provided passage IDs for citations. State what the passages establish."
)


async def run_fixed_control(
    bundle: ShadowReceiptBundle, llm: LLMClient, receipt_dir: Path
) -> str:
    """Act on a fixed packet only. Leave raw verdict grading to the sealed scorer."""
    if bundle.job.arm != "fixed_packet" or bundle.result.outcome != "complete":
        raise ValueError(
            "fixed control requires the prepared verifier packets for this trial"
        )
    if bundle.result.used_shared_plan or bundle.result.followup is not None:
        raise ValueError("fixed control requires the original acquisition packet")
    packets = bundle.result.prepared_packets
    if not 1 <= len(packets) <= 2:
        raise ValueError("fixed control requires one or two admitted packets")
    packet_hashes = [packet.input_digest() for packet in packets]
    packet_set_digest = hashlib.sha256(
        json.dumps(packet_hashes, separators=(",", ":")).encode()
    ).hexdigest()
    receipt_dir.mkdir(mode=0o700, exist_ok=False)
    parent_fd = os.open(
        receipt_dir.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    )
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    results: list[dict] = []
    calls: list[ProviderCall] = []
    outcome = "unavailable"
    try:
        with collect_provider_calls() as calls:
            async with asyncio.timeout(bundle.job.budget.elapsed_ms / 1000):
                for packet, digest in zip(packets, packet_hashes, strict=True):
                    if not any(source.passages for source in packet.evidence):
                        break
                    payload, _ = assessment_payload(packet)
                    response = await llm.generate_with_provenance(
                        system_prompt=_SYSTEM_PROMPT,
                        user_prompt=payload,
                        stage="synthesis",
                    )
                    if not response.content.strip():
                        break
                    results.append(
                        {
                            "claim_id": packet.claim_id,
                            "input_digest": digest,
                            "reported_model": response.resolved_model,
                            "report": response.content,
                        }
                    )
                else:
                    outcome = "complete"
    except TimeoutError:
        outcome = "deadline"
    except (ProviderOutputError, RetryableRateLimitError):
        outcome = "unavailable"
    finally:
        write_receipt(
            receipt_dir / "control.json",
            {
                "packet_set_digest": packet_set_digest,
                "packet_digests": packet_hashes,
                "outcome": outcome,
                "assessments": results,
                "provider_calls": [asdict(call) for call in calls],
            },
        )
    return outcome
