# ADR-0086 — Package retained evidence for offline review

- Status: proposed
- Deciders: GroktoCrawl maintainers
- Date: 2026-12-17

## Context

A reviewer may need the pages supporting a research run after the originals disappear.
The live acquisition receipt currently retains extracted Markdown. Schema 16 stores
citation text. Neither establishes that complete HTML or image bytes are available.
The output dispatcher sends text documents to independently configured destinations.

## Decision drivers

Preserve source identity, caller-selected representations, privacy, bounded execution
and delivery recovery without changing existing research or LightRAG submissions.

## Considered options

Revisiting a URL at export would substitute a later observation. Sending binary
payloads through the text queue would consume its bounded capacity and change its
contract. A separate archive service would duplicate ownership and recovery logic.

## Decision

Keep response selection, opt-in preservation, packaging and delivery independent.
Capture permitted material during the original acquisition. Bind it to a scoped
snapshot under the existing expiry and deletion authority. Preserve the existing
research budgets and operation identities for old admissions. Do not add captured
HTML to model context. Export one retained snapshot or a run from verified bytes.

An offline writer emits a versioned manifest, inert local pages, selected text
and checksums. It cannot fetch assets. Report missing representations, use generated
paths and resolve only unambiguous links. Distinguish source and output hashes.
The first writer excludes embedded assets. Only explicitly retained, permitted
assets may be added by a later writer.

Use explicit destination capabilities. LightRAG accepts text only. A private
download destination receives an artifact reference and checks the current
authority on every read. Record generation independently of publication and
reconcile retries against the same artifact and destination revision. Revoke
visibility before deleting bytes. API, CLI and MCP share these operations.
Do not offer shared MCP access without an authenticated scope for each caller.

## Consequences

Historical text can still be reviewed with an HTML omission. The offline page
preserves readable structure and intentionally loses executable behavior and
styling. Exported copies remain under the recipient's control after expiry.
The format alone provides integrity checks, not proof of authorship.

## Confirmation and rollback

Verify hostile pages in an instrumented browser, test denied access, expiry,
concurrent generation and interrupted publication, and compare existing text
deliveries. Keep capture and publication disabled until these checks pass.
Disable admission and downloads before draining work. Keep compatible retention
readers and cleanup running through rollback.

## Links

- [Issue #833](https://github.com/groktopus/groktocrawl/issues/833)
- [ADR-0069](0069-adopt-bounded-research-substrate.md)
- [ADR-0070](0070-execute-live-durable-research.md)
- [ADR-0085](0085-add-opt-in-output-destination-adapters.md)
