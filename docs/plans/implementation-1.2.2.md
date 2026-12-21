# Implement the 1.2.2 default portal correction

Follow the [release contract](release-1.2.2.md) and [ADR-0092](../adr/0092-retain-portal-research.md).
Start from v1.2.1. Each row is a reviewable change or verification task. Record
the PR, tested revision, evidence and remaining failures against its ID.
All tasks are open. Preserve unrelated checkout changes.

## Work and dependencies

Offsets are working days from kickoff. Early and late columns give start and
finish relative to a 13-day engineering schedule with independent contributors,
including release checks. Float is the delay available without moving
that finish. Dependencies represent required outputs, even when tests can be
written earlier.

| ID | Needs | Days | Early | Late | Float | Owner and deliverable | Acceptance evidence |
|---|---|---:|---|---|---:|---|---|
| A | — | 1 | 0–1 | 0–1 | 0 | QA establishes the baseline and maps every requested outcome to a release test. | Archive sanitized Compose service lists, browser traces, capabilities and reproducible missing actions on v1.2.1. Confirm ordinary Copy already works. |
| B | A | 1 | 1–2 | 1–2 | 0 | Agent and portal owners agree on session identity, capability responses, error states and compatibility aliases. | Contract tests cover anonymous setup, existing proxy owners, explicit disables and storage failure. Review retention and secret handling before D. |
| C | B | 2 | 2–4 | 3–5 | 1 | Platform brings bundled PostgreSQL into default Compose, provisions credentials and verifies startup migrations and archive storage. | Empty and populated volumes, two concurrent starts, missing credential on old volume, external verify-only DSN, full disk and failed migration. |
| D | B | 3 | 2–5 | 2–5 | 0 | Portal and agent implement private browser sessions, service authentication and trusted proxy compatibility. | Two simultaneous owners cannot read, mutate or export each other's results. Repeat after restart, session expiry and proxy misconfiguration. |
| E | B | 2 | 2–4 | 5–7 | 3 | Frontend merges retained controls into the existing home and renderer using the B contracts. | Exercise keyboard, mobile, streaming, citation formatting, recovery, stale responses and deep links against contract fixtures. |
| F | C, D | 2 | 5–7 | 5–7 | 0 | Agent connects verified storage and identity to live runs, direct Ask, background publication, workspace and private exports. | Public HTTP checks prove both profiles, bounded source scope, callback recovery, no replay of unknown operations, archive isolation and scoped stops. |
| G | E, F | 2 | 7–9 | 7–9 | 0 | Portal integrates the real API, removes duplicate home, selectors and redundant rollout checks, and updates deployment guidance. | Both browsers complete the release matrix on actual services. A single home handles normal, unavailable and recovering states. Check old URLs and v2 clients. |
| H | A | 2 | 1–3 | 7–9 | 6 | Release engineering wires default-install tests and immutable candidate promotion into required CI. | A missing journey, injected rollout override or changed digest blocks promotion. Prove a tag cannot rebuild or publish unverified stable images. |
| I | G, H | 1 | 9–10 | 9–10 | 0 | Release manager freezes the patch candidate and captures the service and platform digest manifest. | Review generated notes, manifest, composition, required checks and published review. Pull the candidate by digest for J and K. |
| J | I | 2 | 10–12 | 10–12 | 0 | QA and research run the complete fresh install, upgrade, regression and independent Ask and Deep qualification suites. | Attach browser traces, archive comparisons, public client results, fixture verdicts and timing diagnostics and per-mode verdicts to the release PR. Allow additional elapsed time below. |
| K | I | 1 | 10–11 | 11–12 | 1 | Operations rehearses rollback and recovery on an isolated populated clone. | Supply the timed transcript, record counts, old client checks, retained reads, recovery limits and approved downtime budget. |
| L | J, K | 1 | 12–13 | 12–13 | 0 | Maintainer checks sign-offs, publishes the verified patch through Release Please and checks the distributed artifacts. | Match registry digests, repeat the default journey from published images, record disposition for every request and follow the authorized canary plan. |

**Critical path** is A → B → D → F → G → I → J → L. Estimates total
20 person-days. Reserve three additional working days for identity integration,
upgrade failures and a candidate rerun. A single implementer should budget 23
working days before external review delays. With parallel staffing budget 16. Schedule
C and D against separate files or serialize their Compose edits through C.
If staffing or runner availability changes, recompute before committing a date.

J uses the [portal release checks](../experiments/portal-retained-research.md)
with isolated providers and the two existing browser engines. No live benchmark,
paid calls or grading panel is scheduled. A records the expected results.
H verifies that a deliberately broken citation or cross-owner read fails CI.
Return to I on a candidate change and repeat affected J and K checks.
December 28 remains a progress checkpoint.

## Integration instructions

- **A and H.** Extend `tests/integration/test_portal.py`,
  `tests/browser/test_portal_owned_journeys.py` and
  `.github/workflows/portal-browser-tests.yml`. Start a disposable project
  from stock Compose with normal provider endpoints pointed at isolated
  services. Capture `docker compose config --services` without profile overrides.
  Upgrade the same project and volumes from v1.2.1, once from plain defaults
  and once with existing retained history. Fail on skipped tests or missing
  services. Keep failure reproduction separate from required green PR checks
  until G integrates the correction. Make the complete matrix mandatory at G.
- **B and D.** Trace `portal-svc/portal/retained_owner.py`,
  `common/portal_owner.py` and `agent-svc/agent/portal_owner.py`. Test the
  proposed browser credential through the public port. Define expiration,
  revocation, origin checks and owner continuity. Preserve configured proxy
  identities. A failed proxy must never fall back to another owner. Test
  `tests/service/test_portal_retained_owners.py` and direct API access.
- **C.** In `docker-compose.yml`, resolve the PostgreSQL profile dependency
  and password file default of `/dev/null`. Provision a persistent secret on
  first initialization only. Preserve configured credentials and external
  DSNs. Never reinitialize a populated database on authentication failure.
  Exercise `migration_runner.py`, `portal_startup.py` and the offline evidence
  volume. Preserve existing output destinations when supplying private defaults.
- **E through G.** Use `portal-svc/portal/app.py` and `templates/index.html`
  as the entry point. Reuse the retained modules, consolidate action handling
  and remove `retained_home.html` once parity passes. Match
  `retained_proxy.py` to `agent-svc/agent/routes/experimental_research.py`
  and `offline_exports.py`. Verify direct delivery, delayed save, failed save,
  read after ledger expiry, download during deletion and one new run per
  deliberate repeat. Keep existing v2 handlers independent of UI selection.
- **H through L.** Inspect `.github/workflows/docker.yml` tag publication,
  `release-please.yml`, `promote-release-images.yml` and
  `scripts/promote_release_images.py`. The current tag build can assign
  stable tags. Ensure a single verified digest set reaches all aliases.
  Extend `tests/unit/test_release_image_promotion.py` with mismatched revision,
  missing architecture and rebuild cases. Keep pre-release candidates private
  until authorization. No tag, production change or provider spend is implied
  by this plan.

## Risk and rollback

Probability and impact are planning judgments. The operator may halt rollout
immediately. Every failed outcome remains open for correction.

| Risk | Probability / impact | Preventive work | Contingency |
|---|---|---|---|
| Owner crossover or lost identity | Medium / high | D tests forged headers, isolation and restarts. | Close affected ingress, preserve records and credentials, reconcile access before reopening. |
| Existing volume cannot start | Medium / high | C validates credentials and migrations on copies. | Stop writes, restore previous configuration and compatible images, retain additive data. |
| Ask stalls during saving | Medium / high | F exercises occupied save slots and checks that Copy remains usable. | Trace queue and publication delays, fix the blocking step and replay the failing case. |
| New default breaks an older client | Medium / high | G runs old CLI, MCP and v2 requests against the candidate. | Revert the incompatible change and rerun the upgrade suite. |
| Tag rebuild bypasses verification | Medium / high | H checks every platform digest before alias updates. | Halt promotion, quarantine mismatched images and restore prior verified aliases. |

A–B produce tests and contracts only. Revert an erroneous harness change and
retain its evidence. For C–G use disposable environments and roll back the
affected PR before integration. Keep the volume and secrets for verification.
For H–I restore prior workflow definitions and leave stable aliases untouched.

For J–L follow the [release recovery sequence](release-1.2.2.md#promotion-and-recovery).
First exercise the existing storage-only rehearsal on a prepared, isolated
CI storage stack with a fresh database and private evidence directory.

```sh
COMPOSE_PROJECT_NAME=portal-rollback-122 sh scripts/rehearse-portal-rollback.sh "$EVIDENCE_DIR"
```

Then rehearse the application downgrade separately. Before upgrade, capture
the previous Compose file, project name, secret paths, environment and digest
override in the same project directory. After draining work and verifying
compatibility, run on the isolated clone with those recorded inputs.

The [portal upgrade CI workflow](../../.github/workflows/portal-upgrade.yml)
rehearses stock and populated v1.2.1 projects with the published baseline
images and local provider fixtures. It compares retained response and archive
bytes after a restart and after rolling the applications back and forward.
The populated case also reads a pre-upgrade durable result through the native
API. The report records image identities, database counts, and timings without
including credentials. The workflow exercises compatible readers on forward
recovery because v1.2.1 cannot unlock the new browser session namespace.

```sh
docker compose -p "$PROJECT" --env-file "$PRIOR_ENV" -f "$PRIOR_COMPOSE" -f "$PRIOR_DIGESTS" config --quiet
docker compose -p "$PROJECT" --env-file "$PRIOR_ENV" -f "$PRIOR_COMPOSE" -f "$PRIOR_DIGESTS" up -d --no-build --wait
```

Keep prior profiles and service env files consistent with the snapshot.
Do not run an incompatible downgrade or delete volumes. Preserve compatible
readers and repair forward if prior images cannot serve saved data. Measure
interruption from admission pause to verified reads and submissions. Repeat
owner and archive checks, including records created after upgrade. K fails if
recovery exceeds the operator's downtime budget or any record is lost.
