# Weekly Jev compatibility check

The **Weekly Jev Compatibility** workflow runs Mondays at 15:23 UTC on the
upstream default branch. It can also be run manually on `main`.

1. Create a dedicated, spend-limited TypeSafe credential for the synthetic
   checks. In repository Settings → Environments → jev-ci, add it as the
   environment secret `JEV_COMPATIBILITY_API_KEY` and verify the sole allowed
   deployment ref is the `main` branch. The proposal job receives no provider
   credential. Without the environment secret the check fails and makes no
   compatibility claim.
2. The check resolves `jev-latest` from the provider's versioned response. It
   skips equal or older targets, and otherwise sends the same synthetic
   fixtures to the incumbent and the candidate by exact model ID. CI fails
   if the API is unavailable, the response does not conform, a useful source
   would be dropped, or a known distractor leaks through relative to the
   incumbent. This is a smoke gate, not a general benchmark.
3. A pass opens one PR per version, limited to the central model pin. A
   previously closed PR is not recreated. If a push succeeds but PR creation
   fails, a rerun reuses the existing branch only if its entire patch matches
   the compatibility-tested pin change. It never force-pushes. A maintainer may need to approve the
   PR's Actions runs because it was opened by `GITHUB_TOKEN`. Review the
   findings and normal required checks before merging and deploying. No
   automatic merge, deployment, or endpoint change is performed.

The run never reads production data or secrets. It does not track
`jev-preview`, and the production filter's fail-open behavior is unchanged.

After migrating the credential, dispatch the workflow on `main` and verify
the compatibility step succeeds. Then remove this repository from the old
organization secret grant after confirming its other consumers retain access.
