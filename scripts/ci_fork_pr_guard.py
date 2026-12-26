#!/usr/bin/env python3
"""Fail-fast guard for fork pull requests that edit GitHub workflow files (#562).

GitHub evaluates pull-request workflows from the merge ref. This detector
fails loudly when a fork PR changes a workflow file. The platform-level
controls in ADR-0056 independently govern contributor approval and runner
access. GroktoCrawl's direct and inherited self-hosted access should remain
absent. GitHub Actions requires approval for all external contributors.

Consult the operator runbook for the current access policy and verification:
`docs/runbooks/self-hosted-runner-fork-protection.md`.

Inputs (environment or CLI flags, synthetic-friendly for local simulation):
  --event-name / CI_EVENT_NAME     : github.event_name (e.g. pull_request)
  --fork        / CI_PR_FORK       : "true"/"false" from
                   github.event.pull_request.head.repo.fork; empty/unset when
                   the expression rendered as null (deleted forks)
  paths         / CI_CHANGED_PATHS : changed paths, one per line

Decision table (exit codes):
  event != pull_request                          -> 0 (same-repo by definition)
  fork flag false (same-repository PR)           -> 0
  workflow path changed AND fork not "false"     -> 1 (detection fires;
                 includes null fork flags — null is NOT proof of same-repo)
  no workflow path changed                       -> 0

CI wiring note (corrected 2026-08-24, scrutiny round 1 on #562): GitHub
expressions use LOOSE equality with numeric coercion — Null->0 and Boolean
false->0 (official expressions reference; actions/runner EvaluationResult.cs)
— so `null == false` is TRUE and `null != false` is FALSE. The docker.yml
step condition therefore arms on the explicit disjunction
`(head.repo.fork == true || head.repo.fork == null)` for every pull_request
event; because that disjunction also matches a proven same-repository PR
(`false == null` is TRUE), THIS seam is what actually discriminates: it skips
only when CI_PR_FORK carries the literal rendered string "false". A null fork
renders as an empty string and stays fail-closed. Never rely on
`X != literal` for null detection in GHA expressions.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

WORKFLOW_PREFIX = ".github/workflows/"
FORK_FALSE = "false"

DETECTION_MESSAGE = """
=====================================================================
 FAILING BY DESIGN - fork-PR workflow-edit detection (#562)
=====================================================================

A PULL REQUEST FROM A FORK modified files under .github/workflows/**.
Because GitHub runs pull_request workflows from the PR MERGE REF, such a
change executes with this very workflow file already rewritten by the
fork; any in-repo guard could have been stripped before evaluation. This
step therefore treats every fork-PR workflow edit as suspicious and fails
fast on purpose: the red X on the required checks is the intended paper
trail.

THIS GUARD IS DEFENSE IN DEPTH ONLY - IT IS NOT A SECURITY BOUNDARY.
The authoritative control is PLATFORM-LEVEL and lives OUTSIDE this repo
(ADR-0056 "Required Protected Configuration"):

  1. GroktoCrawl uses hosted runners. Keep its direct and inherited
     self-hosted runner inventory empty.
  2. Keep organization runner access limited to selected repositories.
     Groups serving only private repositories can also set
     allows_public_repositories=false. Review restricted_to_workflows
     and its workflow selection before granting access.
  3. Require approval for all external contributors.

Verification: docs/runbooks/self-hosted-runner-fork-protection.md

Detected workflow-path change(s) in this fork PR:
  {paths}
=====================================================================
""".strip()


def _is_workflow_path(path: str) -> bool:
    """True for any path under .github/workflows/ (exact prefix semantics).

    Deliberately strict: look-alikes like `.github/workflows-old/x.yml` or
    nested copies (`src/.github/workflows/x.yml`) do not match.
    """
    return path.startswith(WORKFLOW_PREFIX)


def emit_detection_message(paths: Sequence[str]) -> None:
    """Print the loud fail-fast explanation to stderr and exit non-zero."""
    listed = "\n  ".join(paths) if paths else "(none)"
    print(DETECTION_MESSAGE.format(paths=listed), file=sys.stderr)


def evaluate(
    *,
    event_name: str,
    fork_raw: str | None,
    paths_text: str,
    env: dict[str, str] | None = None,
) -> int:
    """Return the process exit code for the given synthetic inputs.

    ``fork_raw`` mirrors ``github.event.pull_request.head.repo.fork`` after
    GitHub expression evaluation: the literal string "true"/"false", or an
    empty string when the expression rendered as null (deleted forks).
    Null is treated as NOT-a-same-repo-PR (fail-closed for detection).
    """
    source = env if env is not None else os.environ
    event = (event_name or source.get("CI_EVENT_NAME", "")).strip()
    fork = (fork_raw if fork_raw is not None else source.get("CI_PR_FORK", "")).strip()
    raw_paths = paths_text or source.get("CI_CHANGED_PATHS", "")

    # Non-pull_request events (push, tag, schedule...) run from reviewed
    # commits on this repository; the guard never applies there.
    if event != "pull_request":
        return 0

    # Same-repository PRs are trusted (fork == false exactly).
    if fork.lower() == FORK_FALSE:
        return 0

    workflow_paths = [
        line.strip()
        for line in raw_paths.splitlines()
        if line.strip() and _is_workflow_path(line.strip())
    ]
    if not workflow_paths:
        # Fork PR without workflow edits: nothing suspicious detected.
        return 0

    emit_detection_message(workflow_paths)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ci_fork_pr_guard",
        description=(
            "Fail-fast detector for fork pull requests editing "
            ".github/workflows/** (defense in depth, see ADR-0056)."
        ),
    )
    parser.add_argument(
        "--event-name",
        default=None,
        help="github.event_name (defaults to $CI_EVENT_NAME)",
    )
    parser.add_argument(
        "--fork",
        default=None,
        help=(
            "github.event.pull_request.head.repo.fork as 'true'/'false' "
            "(empty/null for deleted forks; defaults to $CI_PR_FORK)"
        ),
    )
    parser.add_argument(
        "--paths-file",
        default=None,
        help="read changed paths from this file instead of stdin",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.paths_file:
        # Non-interactive mode: never touch stdin (an interactive invocation
        # would otherwise block on read before the flag is consulted).
        with open(args.paths_file, encoding="utf-8") as handle:
            paths_text = handle.read()
    else:
        paths_text = sys.stdin.read()
    return evaluate(
        event_name=args.event_name or "", fork_raw=args.fork, paths_text=paths_text
    )


if __name__ == "__main__":
    raise SystemExit(main())
