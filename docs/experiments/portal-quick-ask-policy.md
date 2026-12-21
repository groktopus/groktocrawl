# Durable Ask execution policy

## New admissions in 1.2.3

[Issue #887](https://github.com/groktopus/groktocrawl/issues/887) changes
portal Ask to `durable-ask/2`. Keep the bounds below. A timeout or lost
transport acknowledgement during a scrape excludes that candidate from the
answer. Never retry it or advance an unconfirmed lightweight request to the
browser tier. With four confirmed sources, skip an optional browser fallback
that has yet to start. Allow an already running fallback 250 ms to finish
before excluding it and settling the local request. This is a grace period,
not a new network timeout. Preserve ranked order and stop refilling when
four sources survive a batch with a browser exclusion. A lost lightweight
request still allows the next ranked candidate within the existing bounds. Empty context yields the saved
insufficient-evidence result without model dispatch.

Keep the original Valkey intent. Record a separate exclusion under the
lease, generation, operation identity and input digest. A recovery worker
must reuse that decision or fence an unresolved capture before proceeding.
The first durable receipt or exclusion wins. Unknown model and search
outcomes still stop the run. An interrupted ledger write, ownership loss
or cancellation cannot authorize a new dispatch. Save acquisition counts
with the answer so readers can distinguish a missed source from a missing
archive file. See the [regression matrix](../plans/implementation-1.2.3.md).

## Previous admissions

[Issue #857](https://github.com/groktopus/groktocrawl/issues/857) provides
isolated `durable-ask/1` execution. The policy shares the incumbent streaming
Ask context builder, inline citation normalization, correction and provider
recovery. The existing portal and public v2 routes continue to use their
existing execution paths. [#858](https://github.com/groktopus/groktocrawl/issues/858)
owns admission, live adapter binding and atomic publication.

| Bound | Basis and behavior |
|---|---|
| One search, up to ten ranked candidates and five retained sources | The incumbent portal requests five sources and searches for twice that many candidates to cover misses. Keep non-video preference and fallback selection. Refill only the remaining successful slots and settle started dispatches before synthesis. |
| At most two acquisition attempts per candidate | The incumbent uses a lightweight scrape and can follow a known ordinary acquisition failure with a browser-tier capture. Each is a distinct operation. Explicit blocks, CAPTCHA and robots denials stop that source immediately; unacknowledged operations stop the run. |
| Up to five model operations total | The cap covers one normal synthesis, one completed citation correction, one response to a known output limit, one evidence reduction and its synthesis retry. This keeps recursive provider context recovery bounded on the fast profile. Exhaustion returns a typed failure to the caller. No extra model work is used for persistence. |
| 512,000 encoded bytes per operation receipt | This is the existing Valkey ledger limit, not an excerpt length. An oversized confirmed response records a size failure and never substitutes truncated content. Sensitive raw provider errors and request credentials stay outside receipts. |
| Execution deadline | The isolated engine propagates cancellation. Its later binding uses the existing 180-second durable fallback deadline for this version. The separate user-facing latency gate still applies. |

The engine accepts only open scope for this version. Live integration passes
a recorder for the already claimed run, server-owned single-dispatch adapters,
the admitted model and scope, and optional progress reporting. Search returns
`{rows}` or a typed known provider failure. Scrape returns an explicitly
received known result envelope for the selected tier. Model returns the
verified complete content or a sanitized known provider error. A truncated
stream without a confirmed terminal outcome is ambiguous. Adapter errors and
interruptions must propagate. Avoid `scrape_with_fallback` and any client
path that turns a transport failure into an ordinary known miss.

The recorder supplies stable operations for search, each canonical candidate
URL and acquisition tier, and each sequential model call. Persisted inputs
identify profile version, operation arguments, and the admitted model. The
integration must bind transport settings from the admission so resumption
cannot silently change endpoint or policy. Every external call, including
context reduction and citation correction, starts only after its intent is
saved under the matching lease generation. Recovery reuses known receipts
and handles an intent without a receipt as `outcome_unknown`. A lost
successful result must not trigger another provider call.

An accepted result contains exact Markdown, ordered source details and
aligned citation rows, permitted original source text, captured timestamps,
and explicit missing-evidence and selected-context coverage. Progress contains
counts and carries no completed answer. #858 binds the returned sources to
scoped snapshots, builds the frozen Copy representation and emits saved
success only after the publication transaction. Recovery after publication
must check the retained store before any new adapter call.

Isolated fixture tests compare the exact result, citations and original
evidence with the incumbent v2 stream on grounded, absent and contradictory
evidence. They also exercise budget limits, stable fallback ordering,
recorded errors, refused sources, interrupted dispatch and receipt reuse.
This evidence does not establish deployed throughput or promote the policy.
Follow the [portal release checks](portal-retained-research.md).
