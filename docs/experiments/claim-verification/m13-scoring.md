# Milestone 13 benchmark scoring

Use this command with the [claim challenge protocol](m13-protocol.md).

## Scoring the frozen pairs

Run the scorer on the approved freeze and the independently adjudicated
observations. The freeze allocates each case, comparison, repetition and
reference outcome. For fixed packets, `first_pass_digest` identifies the
entire frozen claim and evidence packet. In the matched discovery comparison,
it identifies the common captures and both arms must record the same frozen
search and fetch caps. Record the exact baseline and candidate commits, source
cutoff, and digest of the execution manifest in the freeze. Each observation
dossier must reference the same freeze digest and observed commits. Observation
files use opaque evidence IDs from the
grader and omit raw provider prompts and source bodies.

```bash
uv run --no-sync python scripts/analyze_m13_claim_challenge.py \
  --freeze frozen-cases.json --observations adjudicated-pairs.json \
  --output benchmark-summary.json
```

Use the `m13-benchmark-freeze/1` and `m13-benchmark-observations/1` contracts in
the scorer. The observation file contains each arm's terminal grade or failure
reason, actual timing and cost where known, and evidence for the separately
exercised isolation, publication, source access, egress, and default parity
checks. The report preserves allocated denominators, unresolved observations,
paired confidence intervals, and file digests. Exit success means the report
was written. Use its `decision` and gate evidence for the release review.
