# Milestone 13: issue excerpt version safeguard

This is a development investigation for #797, not a milestone decision. The
stopped decision remains NO-GO. Its exposed example has been retired from the
held-out pool.

The retained verifier promoted a claim about a particular software version from
a historical issue excerpt that did not mention that version. The claim's
obligation also requested independent official evidence. The verifier cited only
the issue excerpt and marked the claim supported with confidence 100.

A 14-call paired model-only comparison tested a temporal prompt clarification
against the unchanged verifier on the exact retired packet and six controls.
Both prompts falsely supported the retired packet. The baseline had 3/4 false
supports in non-support controls and the candidate had 1/4; both preserved 3/3
support controls. This candidate was rejected. A second, nine-call development
probe emphasized the separate authority, date, applicability and independence
requirements. It still falsely supported the retired packet, though it passed
its eight synthetic controls. This candidate was also rejected. All 23 calls
were admitted and returned valid responses from the pinned model, with zero
Brave requests. Model provider charges and usable rate estimates were not
reported. The first setup attempt failed before the meter started and made no
model calls. Run records: [setup failure](https://github.com/groktopus/groktocrawl/actions/runs/48689824793),
[paired comparison](https://github.com/groktopus/groktocrawl/actions/runs/48690117116),
[obligation probe](https://github.com/groktopus/groktocrawl/actions/runs/48690502420).

The candidate safeguard checks whether all supporting citations come from GitHub
issue excerpts and, if the claim names numeric versions, whether the cited
excerpts contain those version numbers. Missing versions produce an unresolved
finding. Version mentions are only a necessary check: they do not establish
release inclusion, source authority, independence, or semantic entailment. The
safeguard does not detect an issue excerpt lacking its adapter header or ensure
that a non-issue citation is actually relevant. These limitations remain in
#797; no general verifier reliability claim follows from this patch.

Replaying 57 retained assessments from the stopped decision changed three
supported findings to unresolved, all for the exposed failure. The remaining
36 supported, 15 unresolved, and three contradicted dispositions were unchanged.
This is an ungraded development replay and does not establish correctness of the
unchanged findings or replace the frozen held-out decision. Focused tests cover
closed and open issue excerpts, explicit version text, adjacent version numbers,
a non-versioned historical claim, a non-issue source and a contradicted verdict.
The disposable public create-and-poll fixture and claim-verification tests also
run without live providers.

The disposable public create-and-poll regression also supplies a versioned
claim, an unversioned issue excerpt and an incorrect supported verifier result.
It checks that the completed public report and retained finding are unresolved.
This uses fixture adapters and a local disposable store, with no provider calls.

A follow-on development check found that a selected passage can omit the
adapter header. A false supported verdict on such a passage escaped the
original guard. The provenance candidate classifies canonical GitHub issue
URLs at capture time and retains only a coarse source kind in the private
packet, not the URL; the guard can then recognize header-free excerpts. The
classification is not proof of authoritativeness, version applicability, or
entailment. An issue mentioning a version incidentally or predicting a future
release can still be overaccepted; this remains part of #797.

All 57 retained assessments reloaded with their original input digests and
unchanged dispositions under the candidate. These are development records, not
a held-out decision. Focused tests cover issue, pull request and spoofed-host
URLs, header-free excerpts, old serialization and public create-and-poll. No
provider calls were made in this check.
