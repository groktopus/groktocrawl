# Gate 1 review — LightRAG output destination

## Verdict

**CONDITIONS.** The [specification](../specs/output-destinations.spec.md) is a draft for maintainer review. The contract boundary is clear enough for isolated discovery. Dependent implementation planning remains gated on the decisions below.

- Candidate version: draft 0.1.0
- Current specification SHA-256: `b9f8ffa0aa22cd5a4c0c3749f8037c8c1102915a757acd3b721d8e85b7817f66`
- Current bundle SHA-256: `bd19a962963b8bec19a80d1ab106f57556f49eb681e3a6e92703df98cf173ada`
- Independently reviewed specification SHA-256: `98eabbb8659355e67e5b1dade8bd6df1cc27db0e4de6813ae59d4058b9b609b0`
- Independently reviewed bundle SHA-256: `603d222c7b41b411e9fd8cb8c36b1bb0eca0e669d73195ff6dacf4f04a29eb0a`
- Source baseline: local checkout `91e7a0ce` and targeted reads from GitHub main `41590db4b0cc6f42c4fd2c8313c571830f3bdba2`

## Review scope and evidence

One separate reviewer reconstructed the first release as opt-in named LightRAG destinations, independent report and source export, and restartable delivery ending at acceptance. The reviewer confirmed that webhook investigation was separate. It completed an initial review and one targeted re-review. The drafting conversation was withheld. The selected inputs were the specification, the [ADR](../adr/0085-add-opt-in-output-destination-adapters.md), and the [webhook issue draft](../plans/explore-webhook-destinations.issue.md). Review was instructed to be read-only. Filesystem isolation was not enforced by the tool.

| Check | Result |
| --- | --- |
| Spec structure check | Passed. This checks section presence only. |
| Independent failure-contract review | Completed. The revised contract covers ambiguous delivery, stalled queue admission, and credential rotation. |
| Author check of routing clarification | Passed. The example sets a default destination and AC-004 exercises two scheduled runs that automatically inherit it. The previous independent review covers the delivery findings. The routing clarification has author review only. |
| LightRAG integration and application acceptance | Unrun. This is a design review. |

## Finding dispositions

| Finding | Disposition |
| --- | --- |
| G1-01 — Ambiguous receipt policy | Resolved in the contract. Lost acknowledgements require pinned evidence for safe retry. Otherwise the handoff ends as unconfirmed. |
| G1-02 — Stalled queue can block the producer | Resolved in the contract. AC-008 and NFR-002 require a finite admission budget and a held-queue fixture. Apply the budget across the workload's fan-out when selecting defaults in A-004. |
| G1-03 — Credential validation and rotation timing | Resolved in the contract. Activation validates presence, dispatch resolves the credential, and pending records use rotations for the same endpoint. |
| G1-04 — Schedule invocation and destination authorization | Open under A-001 and A-002. Maintainers must choose the trigger ingress, trusted routing context, and scope and authorization rules before dependent decomposition. |
| G1-05 — Runtime qualification, queue defaults, and coverage matrix | Open under A-003 and A-004. Integration and backend owners must qualify the pinned receiver behavior, select queue limits and retention, and identify release producer entry points before approving affected tasks. |

Webhook discovery is independent of these conditions. No Gate 2, implementation, runtime acceptance, or promotion verdict has been issued.
