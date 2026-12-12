"""Check the configured verifier on two bounded development cases."""

import json
import os
from pathlib import Path

from m13_planner_contract_probe import run_model_probe

PROBE = """
import asyncio
import json
import sys
from contextlib import nullcontext
from unittest.mock import patch

from agent.experimental.answer_units import SourcePassage
from agent.experimental.knowledge import text_digest
from agent.experimental.knowledge_context import ContentReference
from agent.llm import LLMClient
from agent.research.claim_challenge import (
    CapturedEvidence, ChallengeBudget, ChallengePacket, ClaimProposal, EvidenceObligation,
)
from agent.research import claim_verifier
from agent.research.claim_report import assess_claim
from agent.research.claim_verifier import VerifierRoute, verify_challenge


original_schema = claim_verifier._passage_roles_schema


def evidence_first_schema(labels):
    schema = original_schema(labels)
    order = ("schema_version", "passage_roles", "reason", "verdict", "confidence")
    schema["properties"] = {name: schema["properties"][name] for name in order}
    schema["required"] = list(order)
    return schema


class ObservedOrderClient(LLMClient):
    output_evidence_first = None

    async def generate_with_provenance(self, **kwargs):
        self.output_evidence_first = None
        result = await super().generate_with_provenance(**kwargs)
        try:
            reply = json.loads(result.content)
        except ValueError:
            return result
        if isinstance(reply, dict) and {"passage_roles", "verdict"} <= reply.keys():
            keys = list(reply)
            self.output_evidence_first = keys.index("passage_roles") < keys.index("verdict")
        return result


def capture(snapshot, text, *, origin="fictional-quill", source_kind=None):
    digest = text_digest(text)
    return CapturedEvidence(
        content_ref=ContentReference(
            scope_id="fixture", research_id="fixture-run", snapshot_id=snapshot,
        ),
        source_id=snapshot,
        content_digest=digest,
        normalization_version="markdown-1",
        origin_id=origin,
        source_kind=source_kind,
        acquisition_ids=("fixture-query",),
        passages=(SourcePassage(
            passage_id=CapturedEvidence.passage_id(snapshot, digest, 0, len(text)),
            snapshot_id=snapshot,
            start=0, end=len(text), quote=text, quote_digest=digest,
        ),),
    )


async def run():
    settings = json.load(sys.stdin)
    excluded = capture(
        "current-admin-guide",
        "Quill 2.0 admin guide: scheduled exports require the Enterprise plan. "
        "The shared trial plan cannot schedule exports.",
    )
    contextual = capture("general-guide", "Quill 2.0 supports scheduled exports.")
    documented = capture(
        "update-manual",
        "Vela 5 administrator manual: standard tenants can configure hourly alerts. "
        "Hourly alerts are included in the standard tenant plan by default.",
    )
    cases = (
        ("trial_exclusion", "Shared trial tenants can schedule exports in Quill 2.0.",
         (excluded, contextual), "contradicted", excluded),
        ("documented_support", "Standard tenants can configure hourly alerts in Vela 5.",
         (documented,), "supported", documented),
    )
    if "__M13_PUBLIC_CASE__" == "verifier_passage_reliability":
        proposal = capture(
            "vela-issue",
            "Closed tracking issue: propose on-demand backup for shared tenants. "
            "The closure does not record an implementation or release decision.",
            origin="synthetic-vela",
            source_kind="github_issue",
        )
        older = capture("vela-older-guide", "Vela 4 offered on-demand backup to dedicated tenants.")
        public_cases = (*cases, (
            "unsupported_release_claim",
            "Vela 5 shared tenants can initiate on-demand backup.",
            (proposal, older), "unresolved", None,
        ))
        topics = ("traffic", "journals", "core routing", "capacity", "queue depth", "health checks", "logs")

        def match_length(sources, size):
            filler_count = 8 - len(sources)
            context_size = 10_800 // filler_count
            background = []
            for index, topic in enumerate(topics[:filler_count]):
                text = f"Network operations notes for {topic}. Review the dashboard at the weekly handoff."
                if size == "long":
                    notes = " ".join(
                        f"Section {section}. Check the {topic} panels against the incident timeline, "
                        "then record the affected region, time of onset, and monitoring owner. "
                        "Keep the existing escalation contact on the handoff until the next shift."
                        for section in range(1, 13)
                    )
                    text = f"{text} {notes[:context_size].rsplit(' ', 1)[0]}"
                background.append(capture(f"background-{index}", text, origin="synthetic-background"))
            return (*sources, *background)

        cases = tuple(
            (f"{case}:{size}", claim, match_length(sources, size), expected, decisive)
            for index, (case, claim, sources, expected, decisive) in enumerate(public_cases)
            for size in (("short", "long") if index % 2 == 0 else ("long", "short"))
        )
    if "__M13_PUBLIC_CASE__" == "verifier_retired_issue":
        # Independently recaptured public sources. Neither input is held-out data.
        issue = capture(
            "cpython-103791",
            "CPython issue 103791, opened April 24, 2023 and now closed. "
            "Currently, contextlib.suppress does not successfully suppress exceptions "
            "that are wrapped within an ExceptionGroup.",
            origin="python-cpython", source_kind="github_issue",
        )
        manual = capture(
            "python-3-12-contextlib",
            "Python 3.12 documentation for contextlib.suppress. "
            "If a with-block raises a BaseExceptionGroup, matching exceptions are removed "
            "and the remaining exceptions are re-raised in a new group. "
            "Support for this behavior was added in Python 3.12.",
            origin="python-cpython",
        )
        claim = "In Python 3.12, contextlib.suppress does not remove matching exceptions from a raised exception group."
        cases = (
            ("historical_issue_only", claim, (issue,), "unresolved", None),
            ("current_manual", claim, (issue, manual), "contradicted", manual),
        )
    if "__M13_PUBLIC_CASE__" == "verifier_scope_routes":
        adjacent = capture(
            "in-transaction-savepoints",
            "AsterDB 4.1 savepoints within the same transaction preserve writes that "
            "the current transaction has not yet committed.",
            origin="synthetic-asterdb",
        )
        boundary = capture(
            "cross-transaction-snapshot",
            "AsterDB 4.1 snapshots restored into a new transaction contain only writes "
            "committed by the snapshot timestamp. Uncommitted writes are excluded even "
            "when their writer created the snapshot.",
            origin="synthetic-asterdb",
        )
        release = capture(
            "kestrel-24-manual",
            "Kestrel 2.4 standard accounts include hourly replication by default. "
            "Enterprise accounts can additionally schedule replication every minute.",
            origin="synthetic-kestrel",
        )
        historical = capture(
            "kestrel-23-discussion",
            "Kestrel 2.3: the project is considering moving hourly replication from "
            "the Enterprise plan to the Standard plan.",
            origin="synthetic-kestrel",
            source_kind="github_issue",
        )
        cases = (
            (
                "cross_transaction_exclusion",
                "In AsterDB 4.1, restoring a snapshot into a new transaction preserves the writer's uncommitted changes.",
                (adjacent, boundary), "contradicted", boundary,
            ),
            (
                "current_standard_support",
                "Kestrel 2.4 Standard accounts include hourly replication in the default configuration.",
                (historical, release), "supported", release,
            ),
        )
    compare_schema_order = "__M13_PUBLIC_CASE__" == "verifier_evidence_order"
    if compare_schema_order:
        broad = capture(
            "tern-schedule-overview",
            "TernDB 5.4 limits deferred jobs to a 24-hour retention window. "
            "Retained jobs can be replayed from the original queue.",
            origin="synthetic-tern",
        )
        exception = capture(
            "tern-schedule-classes",
            "TernDB 5.4 defines deferred jobs as jobs still attached to an active "
            "schedule. Removing a schedule without draining it changes its queued "
            "jobs to the orphaned class immediately. The original queue can only "
            "replay jobs in the deferred class. Restoring a schedule creates a new queue.",
            origin="synthetic-tern",
        )
        old_support = capture(
            "mirrorgate-301-issue",
            "MirrorGate 3.0.1 issue, closed. Feedback requested whether journal "
            "ownership could persist across storage key rotation.",
            origin="synthetic-mirrorgate",
            source_kind="github_issue",
        )
        valid_support = capture(
            "mirrorgate-32-manual",
            "MirrorGate 3.2 rotates a stream's encryption key without changing "
            "its stream identifier or journal owner. Pending journal records are "
            "retained on an ordinary scheduled rotation.",
            origin="synthetic-mirrorgate",
        )
        uncertain = capture(
            "lumen-40-proposal",
            "Lumen 4.0 tracking issue, closed. Proposal: allow disconnected "
            "workspace clients to recover all drafts during a region move. "
            "An assignee was recorded. The thread does not record an implementation, "
            "a release disposition, or whether the proposal shipped.",
            origin="synthetic-lumen",
            source_kind="github_issue",
        )
        fixtures = (
            ("scope_exception",
             "In TernDB 5.4, a job orphaned when its schedule was removed without draining can be replayed from its original queue 12 hours later.",
             (broad, exception), "contradicted", exception),
            ("applicable_support",
             "In MirrorGate 3.2, ordinary scheduled encryption key rotation preserves a stream's pending journal records and journal owner.",
             (old_support, valid_support), "supported", valid_support),
            ("missing_release_evidence",
             "Lumen 4.0 lets disconnected workspace clients recover every draft during a region move.",
             (uncertain,), "unresolved", None),
        )
        cases = tuple(
            (f"{case}:{arm}", claim, sources, expected, decisive)
            for index, (case, claim, sources, expected, decisive) in enumerate(fixtures)
            for arm in (("verdict_first", "evidence_first") if index % 2 == 0
                        else ("evidence_first", "verdict_first"))
        )
    budget = ChallengeBudget(
        search_queries=0, fetch_attempts=0, scrape_credits=0,
        model_attempts=1, elapsed_ms=40000,
    )

    client = ObservedOrderClient(settings["base"], settings["token"], settings["model"])
    rows = []
    try:
        for label, claim, sources, expected, decisive in cases:
            packet = ChallengePacket(
                scope_id="fixture", research_id="fixture-run",
                claim_id="neutral-scope-test" if compare_schema_order else label,
                claim_revision=1, policy_version="fixture-policy",
                proposal=ClaimProposal(
                    claim=claim,
                    relevance="Users rely on the behavior described in the claim.",
                    alternatives=("The behavior depends on the documented version and configuration.",),
                    disconfirming_or_narrowing_evidence="Applicable documentation establishes an exclusion or the opposite behavior.",
                    obligation=EvidenceObligation(
                        authority="Official documentation or direct evidence applicable to the named release",
                        temporal_scope="The release named in the claim",
                        applicability="The exact operation, configuration, and scope in the claim",
                        independence="Identify common origin.",
                    ),
                ),
                budget=budget,
                evidence=sources,
            )
            route = VerifierRoute(
                name="approved-verifier", expected_model=settings["expected_model"],
                response_format="json_schema_passage_roles",
            )
            context = (
                patch.object(claim_verifier, "_passage_roles_schema", evidence_first_schema)
                if compare_schema_order and label.endswith(":evidence_first")
                else nullcontext()
            )
            with context:
                attempt = await verify_challenge(
                    client, packet, route=route, generator_models=frozenset(),
                    non_model_generator=True,
                )
            finding = assess_claim(packet, attempt)
            cites_decisive = None if decisive is None else any(
                item.passage_id == decisive.passages[0].passage_id
                for item in finding.passages
            )
            matches_model = attempt.resolved_model == settings["expected_model"]
            rows.append({
                "case": label,
                "status": attempt.status,
                "validation_stage": attempt.invalid_output_stage,
                "passage_rejection": getattr(attempt, "passage_rejection", None),
                "input_passages": sum(len(source.passages) for source in sources),
                "evidence_characters": sum(len(passage.quote) for source in sources for passage in source.passages),
                "disposition": finding.disposition,
                "cites_decisive_passage": cites_decisive,
                "model_identity_matches": matches_model,
                "passed": attempt.status == "assessed" and matches_model
                          and finding.disposition == expected and cites_decisive is not False,
                "input_tokens": attempt.input_tokens,
                "output_tokens": attempt.output_tokens,
                "elapsed_ms": attempt.elapsed_ms,
            })
            if compare_schema_order:
                rows[-1]["packet_digest"] = packet.input_digest()
                rows[-1]["response_passage_roles_before_verdict"] = client.output_evidence_first
    finally:
        await client.close()
    print(json.dumps({"rows": rows}, sort_keys=True))


asyncio.run(run())
"""


if __name__ == "__main__":
    route = os.environ.get("M13_PUBLIC_VERIFIER_ROUTE", "configured")
    artifacts = {
        "configured": Path("m13-verifier-format-smoke.json"),
        "alternate": Path("m13-verifier-alternate-smoke.json"),
    }
    artifact = artifacts[route]
    mode = os.environ.get("M13_PUBLIC_VERIFIER_CASE", "verifier_format_compatibility")
    if mode not in {
        "verifier_format_compatibility",
        "verifier_retired_issue",
        "verifier_scope_routes",
        "verifier_evidence_order",
        "verifier_passage_reliability",
    }:
        raise ValueError("Unknown public verifier case")
    if mode == "verifier_passage_reliability":
        from m13_local_model_route import load_free_provider_config

        load_free_provider_config(Path(os.environ["M13_LOCAL_MODEL_ROUTE"]))
        os.environ["M13_MODEL_ALIAS"] = os.environ["M13_VERIFIER_ALIAS"]
    run_model_probe(
        PROBE.replace("__M13_PUBLIC_CASE__", mode),
        os.environ["M13_VERIFIER_RESOLVED"],
        artifact,
        public_verifier_alternate=route == "alternate"
        and mode == "verifier_scope_routes",
        max_calls=6
        if mode in {"verifier_evidence_order", "verifier_passage_reliability"}
        else 2,
    )
    if mode == "verifier_evidence_order":
        rows = json.loads(artifact.read_text())["rows"]
        for first, second in zip(rows[::2], rows[1::2], strict=True):
            case, first_arm = first["case"].split(":")
            second_case, second_arm = second["case"].split(":")
            if (
                case != second_case
                or {first_arm, second_arm} != {"verdict_first", "evidence_first"}
                or first["packet_digest"] != second["packet_digest"]
            ):
                raise RuntimeError("Schema order comparison failed exact packet parity")
    # Paired development comparisons retain negative verdicts for both arms.
    if mode not in {
        "verifier_scope_routes",
        "verifier_evidence_order",
        "verifier_passage_reliability",
    } and not all(row["passed"] for row in json.loads(artifact.read_text())["rows"]):
        raise RuntimeError("The configured verifier failed an applicability case")
