---
name: review-standards
description: Review changed code against pinned project coding standards, native lint/typecheck/test results, and audited semantic judgments about code smells, architecture and naming. Produce an evidence-backed local report for review preparation; never modify reviewed code or confuse findings with feature verification.
---

# Review standards

Stage 4 of code review preparation. Keep three layers distinct: deterministic documented rules; actual native tooling results; and judgment-based semantic advisories. A semantic concern is never a deterministic violation. Do not invent standards or count the same issue twice across layers.

## Pin inputs

Require the repository root, base/head revisions and a trusted policy revision containing the agreed `CODING_STANDARDS.md`. Resolve all refs to full commit IDs. Do not adopt proposed standards changes in the reviewed feature without a deliberate policy update. Use a new run ID for every publication.

## Complete review

For the trusted Everyday App repository, when native execution and AI source review are authorized, use:

```sh
S=.agents/skills/review-standards/scripts/full_review.py
python3 -B "$S" run --root . --base BASE_SHA --head HEAD_SHA --policy POLICY_SHA --run-id ID --native --semantic
python3 -B "$S" validate --root . --run-id ID
```

The two flags opt in separately. Native execution runs trusted repository configuration and tests in disposable snapshots; it is not a security sandbox. Do not execute untrusted PR code. Semantic review sends bounded source evidence to fresh Codex sessions; use only when source disclosure to the configured provider is authorized. `--codex` optionally selects an existing CLI executable. Do not install dependencies or fetch fixtures. If a layer is blocked, retain its actual status and limitations; continue independent layers. Never fabricate a pass or an approval.

Use the deterministic-only entry point if neither additional layer is needed:

```sh
S=.agents/skills/review-standards/scripts/review_standards.cjs
node "$S" run --root . --base BASE_SHA --head HEAD_SHA --policy POLICY_SHA --run-id ID
node "$S" validate --root . --run-id ID
```

## Native checks

Compare full-project ESLint, TypeScript and Jest results on the base and head independently. The runner verifies Git snapshots, clones installed dependencies locally, records local fixture digests, generates Section routes and Expo types in each disposable workspace, and uses the local tool binaries without package lifecycle hooks. Preserve structured results, stdout/stderr and exit status. Do not equate a pre-existing failure with a clean pass. A timeout, unavailable tool, incompatible dependency manifest, setup failure or unparseable result is blocked, not a finding count of zero.

## Semantic review

A fresh read-only reviewer receives only a bounded packet of exact changed source, standards, glossary and architecture documentation. Review concrete new concerns about the Fowler smell catalogue, architecture and semantic naming. Require exact changed-line citations, separate observation from inference and provide a practical suggestion. Do not duplicate deterministic findings. Zero findings is valid.

A separate fresh reviewer checks every proposed advisory for source fidelity and No AI Slop: reject generic, speculative, redundant or unsupported prose. Reject or approve original findings; no new findings or rewrites during the audit. Only independently approved findings appear as advisories. Preserve rejected decisions, actual session identities, limitations and raw responses. A failed citation or audit blocks publication of semantic findings.

## Delivery

Read [references/contract.md](references/contract.md) for details. Open only the validated report unless the user requests otherwise. Report static violations, native before/after status and new diagnostics, audited advisories, unavailable evidence and limitations separately. Keep the result directory, companion static run, raw logs and review evidence for future orchestration. Do not change application source or commit without instruction. Static analysis and native checks do not prove functional behavior on devices.

## Tests

```sh
node --test .agents/skills/review-standards/tests/test_standards.cjs
python3 -B -m unittest discover -s .agents/skills/review-standards/tests -p 'test_full_review.py' -v
```
