# Retain complete audit observations with the crawl

- Status: proposed
- Date: 2026-12-17
- Deciders: GroktoCrawl maintainers

## Context

A site audit needs the original page relationships. A crawler may discard a
duplicate before publication or synthesize a success code for compatibility.
Reconstructing those facts from a Markdown page would mislead a site owner.

## Decision drivers

One traversal, honest partial results, job-scoped storage, compatible clients
and the same lifetime and access controls as the originating crawl.

## Considered options

1. Fetch missing information during reporting. This would change the sample.
2. Archive full HTML or use a second database. This increases exposure and
   introduces an independent retention and migration problem.
3. Observe existing requests before loss and publish compact facts at completion.

## Decision outcome

Choose 3. Reuse discovery HTML, scope policy, scrape outcomes and the existing
job fence. An opt-in projection can use a sibling Valkey key because the normal
job value includes unbounded bodies. Write it with terminal success under the
same fence. Bound its lifetime by the parent and require the live completed
parent on every read. Ignore unknown versions safely. No new persistent schema.
Retain only facts with known provenance. Without a projection read
the retained historical records and identify unavailable facts.

## Consequences

Audit capture costs CPU and memory even though it adds no requests. The crawl
policy alone controls scope. Preserve every captured observation, including
links and headings beyond the first transport chunk. Historical jobs can be incomplete.
Workers must understand the option before admission is enabled. A failure to
observe an optional field must not fail a crawl or change normal outputs.

## Links

[Traversal](0038-crawl-engine.md) · [Recovery](0072-valkey-leased-legacy-job-recovery.md) ·
[Migration policy](0087-automatic-additive-migrations.md) · [Verification](../verification/crawl-audit.md)
