# Review pack — EquineSync PR #461

Verdict: **REWORK**  
Reviewed head: d40330357a17d1bcd233f32ed75ba798b42133ca  
Reviewed base: 9d6f2972effd4c02c215e8f4c012ec774c60c539  
Date: 19 October 2026

Start with REVIEW.md, then CLAUDE_FOLLOWUP.md. No GitHub review/comment, merge, branch edit, deployment or provider action was performed.

## Contents and provenance

- REVIEW.md: root review and adjudicated findings R-461-01 through R-461-07; N-461-01 is advisory.
- CLAUDE_FOLLOWUP.md: implementation return instructions.
- evidence/authored.patch: exact base-to-head diff excluding prior review archives.
- evidence/focused_backend.log and .xml: 116 passed; includes isolated local Mongo exclusion checks.
- evidence/focused_jest.log and .json: 3 suites / 11 tests passed.
- evidence/contract_probe*, producer_probe*, surfaces_currency_probe*: synthetic offline reproductions, independent reviewer receipts and primary reruns. The primary JSONs are the final receipts.
- evidence/*_review.md: independent working subreviews. REVIEW.md controls priority and final disposition; unadopted candidate observations are not additional blocking findings.
- evidence/producer_tests*: 12 passing tests that overlap the main backend run, not an additional count.
- evidence/identity_and_integrity.json, gate_membership.json and github_final.json: exact artifact identity, checksums, record structure and timed GitHub status.
- evidence/check_commands.json: actual focused test and primary probe commands, with environment and scope.
- evidence/reproduction_assertions.json: assertions over the captured receipts demonstrating the counterexamples.
- SHA256SUMS: every other file in this pack. Verify from the pack root with shasum -a 256 -c SHA256SUMS.

## Reproduction

These probes were run against the extracted immutable source at /tmp/equinesync-pr461-d403303/source, with the repository virtualenv and installed frontend dependencies. The exact commands are in evidence/check_commands.json.

The three probe programs have explicit local source/dependency paths at the top. To run elsewhere, point those constants at a checkout of the intended exact SHA and its dependencies. Do not point at a shared moving checkout and describe the result as an exact-head test.

The contract probe uses pure synthetic dictionaries and an in-memory, length-faithful cursor. The producer probe uses the real pinned Stripe SDK with a custom local HTTP transport; its synthetic API key is an inert test string, and no request reaches Stripe. The surface probe renders the exact KPI disclosure using ReactDOMServer and executes the billing disclosure helpers with a minimal formatter stub; it does not claim a browser integration run.

The scripts print observations rather than serving as passing regression tests for repaired code. The captured reproduction assertions deliberately assert the bugs at this reviewed head. New fix tests should assert the corrected behavior and should cover the real adapter/producer paths.

## Boundaries

All money, user, workspace, subscription and product identifiers in probes are synthetic. Existing test data was not backfilled or promoted. The only database writes were the suite's marked, isolated local test harnesses, which clean up after themselves. No live Stripe, customer account, staging or production operations occurred.

The snapshot's green checks do not mean technical approval. No approval carries to a later head. Founder acceptance, ADM-008 completion and APG-01 closure remain separate.

