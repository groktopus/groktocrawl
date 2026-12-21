# GroktoCrawl 1.2.2 bugfix release

**Planning checkpoint 2026-12-28. Release date pending qualification.**
The [implementation plan](implementation-1.2.2.md) gives dependencies, estimates,
critical path, risks and rehearsal steps. Reserve 16 working days with parallel
staffing plus any external review delays.

Restore the behavior advertised in 1.2.1 and its underlying 1.x releases.
A user upgrading a standard installation should ask a question, leave, return
to the same answer, copy it with sources, download its ZIP and run the question
again. One portal must support that entire journey.

[ADR-0092](../adr/0092-retain-portal-research.md) governs delivery.
Use scoped `fix:` changes against v1.2.1. Preserve HTTP, CLI, MCP, session,
job, citation, storage and URL compatibility, including the map security fix.
Run Again starts fresh research. Synthesis-only regeneration would be a new
portal feature and stays outside this patch. Defer unrelated research work,
vector cutovers and changes to optional providers.

## Delivery sequence

The maintainer owns go/no-go. Only the requester can approve a scope reduction.
Track each requested outcome from its acceptance test through verification of
the published images. Keep failed items open and fix them before release. The responsible roles
below supply evidence. Consult operators on identity, storage and rollback,
and inform users through the release and upgrade notes.

1. **QA and release engineering, A, B and H.** Reproduce on v1.2.1. Record
   defaults, capability responses and missing actions. Add failing acceptance
   cases before changing defaults. Inventory every feature switch with its
   owner, consumer, Compose mapping and disposition. Check requested outcomes against
   the inventory, acceptance tests and release notes in CI.
2. **Agent and platform, C and F.** Graduate live durable research,
   workspace, callbacks, evidence capture and offline export together.
   Verify Valkey, schema 16, presentation and export extensions, configured
   providers and private quota-limited storage. Use [ADR-0087](../adr/0087-automatic-additive-migrations.md)
   for additive upgrades, verification, locks and failure handling. Respect
   external database administration and existing destinations. Exercise a
   populated backup, concurrent starts, migration failure and recovery.
3. **Platform and portal, B and D.** Supply identity and secrets through
   Compose. The 1.2.1 portal receives only the agent URL. Prove a bundled
   installation can establish a private owner without an external proxy or
   manual flag edits. Proposed approach for review is an isolated browser
   session with a persistent server-issued credential and stable server
   secrets. Explain session loss, expiry, retention and deletion before
   saving. Preserve existing authenticated issuer and subject mappings.
   Reject forged identity headers, shared anonymous history and direct
   unauthenticated artifact reads. Keep privileged credentials server-side.
   Block release if safe default ownership cannot be demonstrated.
4. **Portal, E and G.** Consolidate the existing home and retained actions
   into one template and controller. Preserve search, modes, streaming,
   keyboard and mobile behavior, Markdown Copy, history suggestions and
   existing deep links. Keep workspace detail views within that experience.
   Delete the duplicate home, selector and parallel UI tests in the same
   change. Show a specific reason and recovery action for unavailable
   operations. Never fall through to an unrestricted or paid second request.
5. **QA and release manager, I through L.** Complete the matrix below and
   rehearse rollback. Use short PRs to main, no stabilization branch.
   Freeze the candidate at the reviewed Release Please PR head. Check the
   manifest moves from 1.2.1 to 1.2.2 and review generated claims by hand.
   Requalify changes before merging the release PR. Verify the immutable
   images from the exact merge commit before authorizing a separate
   publication of its tag and GitHub release.

## Configuration transition

| Existing control | Required 1.2.2 behavior |
|---|---|
| `FEATURE_EXPERIMENTAL_RESEARCH` and its `_RUNS`, `_DURABLE`, `_POSTGRES_ARTIFACTS` variants | Remove internal activation chain. Standard live operation follows verified dependencies. Remove Compose's injected false defaults. |
| `FEATURE_PORTAL_RETAINED_RESEARCH` and `_LEGACY_FALLBACK` | Retire both UI selectors. No setting restores another home. |
| Retained portal `_OWNERS` and `_PRESENTATION` | Enforce ownership unconditionally for saved data. Verify presentation storage automatically. |
| Retained portal `_ASK`, `_DEEP`, `_ASK_STREAM` and `FEATURE_PORTAL_ASK_BACKGROUND_SAVE` | Qualify and enable the shipped paths. Retire rollout checks. Keep independent admission stops and safe recovery for in-flight work. |
| Retained portal `_WHOLE_RUN_EXPORTS` | Enable on verified private storage. Keep an independent export stop. |
| `FEATURE_EXPERIMENTAL_RESEARCH_FIXTURE_RUNS`, `MCP_PRIVATE_EXPORTS` | Keep fixtures off and private MCP access restricted to explicitly configured single-principal servers. |

Distinguish unset values from explicit operator restrictions before rendering
Compose. Translate explicit disables into equivalent scoped stops or a visible
migration warning with the affected operation closed. Never interpret an old
owner disable as permission to share data. Test omitted, explicit true, false,
mixed and invalid values. Publish the mapping, deprecation window and removal
issue for compatibility aliases. Update Compose, sample environment, config
inventory, capability output, deployment guide and rollback instructions together.

## Release evidence

Run each applicable row on a clean standard Compose install and a populated
v1.2.1 upgrade retaining its environment and volumes. Include an already
enabled retained deployment. Use isolated provider endpoints and ordinary
credentials. For default cases prohibit feature overrides, preseeded owners,
fixture-run mode and test-only schema setup. Capture rendered settings with
secrets removed. Test Chromium and Firefox against the published portal port.

| Responsible role | Blocking evidence |
|---|---|
| Portal QA | One home with both modes. Submit, disconnect, resume, cancel, reload, restart, reopen after ledger expiry, delete and expire. Old prompt strings only prefill. Existing saved links still resolve for their owner. |
| Agent QA | Live adapter path, bounded Ask, Deep seeds and allowlists, date targeting, callbacks, workspace, evidence and interruption recovery through public interfaces. No ambiguous dispatch repeated. Existing v2 jobs, sessions and clients pass regression tests. |
| Portal QA | Observe sources and Copy during saving. Verify committed history, failed save messaging and retry behavior. Unzip offline HTML, Markdown and sources. Compare Copy bytes and citations. Report missing evidence. Reads and downloads make zero provider calls. Run Again creates exactly one fresh run with the same restrictions and preserves the original. |
| Platform QA | Two owners, restart, stale session, spoofed headers, direct URL access, deletion during export, storage full and unavailable database. Zero foreign reads or writes. Verify API and CLI export plus MCP denial by default and success on a dedicated authenticated instance. |
| Research lead | Attach [targeted release checks](../experiments/portal-retained-research.md) for both modes using isolated providers. Verify pinned answers, abstentions, citation support, dispatch counts and the Deep five-minute execution deadline. Record fixture latency for diagnosis. No live benchmark is required. |
| Release manager | Attach request-to-test map for every agreed outcome, migration and rollback logs, candidate SHA, image digests by platform, provenance and SBOMs. Verify published review and findings disposition, resolved threads, Code Quality Gate, Runtime Gate and both browser runs. |

Keep default journey tests in CI. Select additional checks by affected behavior. Reject missing outcomes, unmatched claims,
expired flags and tests that quietly enable a rollout flag. Label optional
integrations and their prerequisites separately. Hold 1.2.2 if any agreed
journey fails. Removing a release note cannot waive a failing test. Record sign-offs from QA, platform, research and the maintainer
on the release PR. All are pending.

## Promotion and recovery

Build once per platform. Test immutable candidate images and verify the
release workflow promotes those digests. Close any workflow gap before
publication. Record prior 1.2.1 digests and a coordinated database and archive
backup. Rehearse on a populated clone. Record operator, commands, elapsed time,
before/after counts and recovered reads in the release PR.

After deployment authorization, canary on one isolated installation for at
least 30 minutes and complete both modes with two owners. Check authenticated
capabilities, save lag, errors, latency, ZIP integrity and provider counts.
Stop immediately on isolation failure, data loss, duplicate work, migration
failure or a failed core journey. Hold expansion on a breached execution deadline. The operator can stop rollout immediately and notify the maintainer.

1. Block affected ingress on isolation failure. Otherwise pause affected new
   work or exports and preserve safe reads. Drain saves, jobs and callbacks
   on compatible workers. Reconcile unknown outcomes before any retry.
2. Restore prior image digests and configuration after verifying data
   compatibility. Keep additive tables, volumes and owner secrets. Preserve
   compatible access to new records if the prior version cannot read them.
   Require operator approval for any backup restore or destructive action.
3. Verify health, v2 requests, ownership, retained counts and pending work.
   Record impact and recovery time. Publish limitations and corrected upgrade
   guidance before resuming. Review errors and latency again after 24 hours.

Release notes must identify the 1.2.1 default-availability defect, show the
upgrade and verification steps, explain retention and explicit opt-outs,
and distinguish Run Again from reusing saved evidence.
