# Runbook: Self-Hosted Runner Fork-PR Protection (#562)

GroktoCrawl CI runs on GitHub-hosted runners. Its dedicated self-hosted
registration was retired, and the organization runner group uses an explicit
repository selection that excludes GroktoCrawl. The repository requires
approval for all external contributors.

[PR #943](https://github.com/groktopus/groktocrawl/pull/943) moved the final
answer evaluation onto a GitHub-hosted runner.
[The qualification run](https://github.com/groktopus/groktocrawl/actions/runs/51706189972)
passed the HTTP smoke test, uploaded evaluation provenance, and completed
fixture cleanup. Docker integration tests already used GitHub-hosted
`ubuntu-latest` for eligible pull requests, merge groups, and release
qualification. The fork checks below remain defense in depth under
[ADR-0056](../adr/0056-twin-ci-evidence-and-calibration.md).

## Why fork PRs are special

On `pull_request` events GitHub runs workflows from the PR **merge ref**
(the merge of the PR head into the base). Consequences:

- A fork can modify `.github/workflows/docker.yml` itself; GitHub can
  evaluate the proposed workflow once the run is authorized.
- Any in-repo guard (an `if:` condition, a detection step) can be stripped by
  that same edit before it evaluates.
- Therefore no check that lives inside the workflow can be authoritative.

## What is shipped in-repo (defense in depth)

1. **Job-level fork guard** on `integration-tests` (`.github/workflows/
   docker.yml`): runtime pull requests require
   `format('{0}', github.event.pull_request.head.repo.fork) == 'false'`.
   Eligible merge groups and release qualification after a successful image
   build have separate admission conditions. A workflow edit can bypass this
   check. Null guard (corrected 2026-08-24, scrutiny round 1 on
   #562): loose equality coerces Null->0 and Boolean false->0, so a plain
   `fork == false` was TRUE for deleted forks (null), admitting them onto
   the lane; the string rendering discriminates exactly ('true'/'false'/''),
   keeping deleted forks out of the integration job.
2. **Fail-fast workflow-edit detector** (#562): inside the unskippable
   `changes` classification job, the step
   `Detect fork PR modifying GitHub workflows` runs
   `scripts/ci_fork_pr_guard.py` on every pull_request event whose condition
   arms via the explicit disjunction
   `(head.repo.fork == true || head.repo.fork == null)` — required because
   GHA loose equality makes `false == null` TRUE too, so the disjunction
   matches every pull_request event and the SEAM does the trust decision:
   it skips only when the rendered `CI_PR_FORK` is the literal string
   "false" (a proven same-repository PR); a null fork renders as an empty
   string and stays fail-closed. If any changed path is under
   `.github/workflows/**`, the script exits non-zero with an explanatory
   message, failing the classification job and tripping runtime-gate's
   fail-closed branch — the required checks go red as a paper trail.
3. **Runtime-gate fail-closed handling**: a missing/skipped
   `integration-tests` result fails Runtime Gate for runtime PRs, and fork
   PRs get an explicit "integration skipped for security" summary instead of
   silent success. The summary/exclusion conditions use the string-rendered
   comparison (`format('{0}', head.repo.fork) != 'false'`), so deleted forks
   (null) get the same explicit treatment as proven forks rather than a
   generic gate failure.

The decision logic lives in an executable seam so the three scenarios can be
simulated locally:

```bash
# 1. fork + workflow path -> exit 1 (detection fires)
printf '.github/workflows/docker.yml\n' | python3 scripts/ci_fork_pr_guard.py \
  --event-name pull_request --fork true; echo "exit=$?"
# 2. same-repo + workflow path -> exit 0
printf '.github/workflows/docker.yml\n' | python3 scripts/ci_fork_pr_guard.py \
  --event-name pull_request --fork false; echo "exit=$?"
# 3. fork + non-workflow path -> exit 0
printf 'agent-svc/agent/api.py\n' | python3 scripts/ci_fork_pr_guard.py \
  --event-name pull_request --fork true; echo "exit=$?"
# 4. deleted fork (null renders empty) + workflow path -> exit 1 (fail closed)
printf '.github/workflows/docker.yml\n' | python3 scripts/ci_fork_pr_guard.py \
  --event-name pull_request --fork ''; echo "exit=$?"
```

## Verify the GitHub access boundary

1. In repository Settings → Actions → Runners, verify that the direct and
   shared runner inventories are empty. The repository REST runner endpoint
   can confirm the direct registrations. Check inherited access separately
   using the repository settings page and organization runner-group policy.
2. In organization Settings → Actions → Runner groups, verify that each
   group uses explicit repository selection and excludes GroktoCrawl. The
   shared group retains access for the approved sibling repositories.
   Review selection before changing group visibility. GitHub can apply
   the visibility mode before saving a new repository selection.
3. In repository Settings → Actions → General, verify **Require approval
   for all external contributors**. Review the proposed workflow and target
   runner before approving any external contributor run.
4. After a runner placement change, dispatch the advisory answer evaluation
   on `main`. Verify GitHub-hosted assignment, a successful smoke test, the
   provenance artifact, and teardown. Retain the run link with the change.

If hosted evaluation fails, pause its advisory schedule and repair the
hosted fixture before resuming. Runner access is controlled separately
from the workflow source. Any future grant of self-hosted access needs a
separate decision and verification of which repositories and workflows can
use the group.

## Verification tooling

- `python3 scripts/enforce-branch-protection.py --verify-rulesets` — read-only
  (GET-only) assertion that both main rulesets ("main review policy",
  id 20314008; "main required checks", id 20314768) are still
  `enforcement == active` and diff-clean against the expected-state constants
  in the script. Exit 0 = both healthy; nonzero = drift, missing, inactive,
  or partial verification. Repo-scoped token suffices; no admin:org needed.
- `tests/service/test_fork_guard_contract.py` — Fast Tests coverage of the
  three detector scenarios and the workflow wiring.
