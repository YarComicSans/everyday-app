# Editorial gate

The reader's first question is: what is mine to do? Lead with assigned human actions, unresolved decisions and manual verification needed to close coverage, even without an explicit assignee. Distinguish proposed manual work from mandatory assignments. Then show accepted findings and automation-owned work. Do not confuse a known accepted defect, an automation evidence gap, an untested scenario, and a required human decision. A failed claim remains failed regardless of disposition.

Use short product-language statements, exact UI strings and numbers, meaningful grouping and one natural home for each fact. Do not repeat the technical review in the introduction. No generic summaries, fake completeness scores, decorative charts or invented severity. Manual-capability gaps belong visibly in the handoff. Explicitly deferred or accepted limitations remain separate. Unknown-capability gaps remain unassigned; do not invent an owner.

A fresh reviewer compares the bounded semantic packet to supplied authoritative excerpts and the original source of later decisions. Mechanical validation, not the reviewer, checks the full HTML. Check observed vs expected, direct vs derived measurements, platform applicability, limitations and responsibility. In particular, ensure the report does not request work that a user already accepted/deferred or automation already settled. Reviewer records concrete issues without editing the artifact. A humanizer is optional and bounded; all its changes must precede independent review.

### Semantic review boundary

The reviewer must distinguish report defects (blocking issues) from concerns about authoritative Stage 4 verdicts (advisories). A faithfully reproduced verdict with its material limitations is not a Stage 5 failure. The semantic packet carries indexed evidence IDs and kinds, including assertion-screenshot. If screenshot pixels are not supplied, record the visual-inspection limitation rather than treating the reference as missing. Do not claim independent visual inspection. Return separate issues, advisories and limitations; fail for material report defects only.
