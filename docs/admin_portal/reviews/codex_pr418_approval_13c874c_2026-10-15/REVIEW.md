# Codex review — PR #418 — APPROVED

Reviewed 15 October 2026. **APPROVED at `13c874cf48bf56b7e862f8297ae96041e4f20c62`; no blocking findings.**

PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/418

The subscription-health card now shows its own response-derived coverage and data-through for complete and partial results, and unknown freshness when no read succeeded. This closes the presentation gap recorded as N-417-D01 within the reviewed source and local-test scope.

## Identity and scope

| Item | Verified |
|---|---|
| Head | `13c874cf48bf56b7e862f8297ae96041e4f20c62` |
| Base | `bb832a3a193c51ef116a7649505621841a468fc7` |
| Runtime change | Only `frontend/src/pages/admin/AdminSubscriptionHealth.jsx` |
| Other changes | Three new cases in the existing component test; six maintained admin records; one exact-file guard exception; 19 archived approval-pack files |
| Backend runtime | Unchanged |
| GitHub | Exact head open, auto-merge off, required review pending, all reported checks successful |
| Checkout | Clean at the full head before and after checks |

## Behavior verified

`Freshness` is inside the existing data-present branch and renders for every subscription-health result. It reads that result's `_coverage` and `_data_through`; it does not use the dashboard KPI timestamp, `_generated_at` or the current client time. Nullish coverage fallback preserves zero, so an all-failed result displays `Coverage 0/12`. A null observation time displays `unknown (no valid observation)`.

The existing partial notice and unavailable-versus-zero rendering remain intact. ISO instants are formatted through the same `parseDate` helper and locale options used by report cards. The backend already supplies the metadata, so no query, cache, role, session or mutation-control change is introduced.

The three new regression cases are meaningful: complete coverage and a response timestamp; partial coverage with a data-through different from generation time; and all-failed coverage with null freshness despite a valid attempt timestamp. The existing two count/notice cases remain. Independent browser payloads also deliberately give the KPI card, data-through and attempt time different timestamps.

Source references: `frontend/src/pages/admin/AdminSubscriptionHealth.jsx:7-24,102`; `frontend/src/pages/admin/AdminSubscriptionHealth.unavailable.test.jsx:33-63`.

## Records, acceptance and integrity

- D-20 records the Founder’s acceptance of the original P01-G scope at `6b6a0fc`, merged as `bb832a3`, with its documented limits. The packet, handoff, gate register and new build-record section preserve **ADM-009 in progress** for this follow-up and keep APG-01 open. The filed quote agrees with the supplied builder handoff; this review did not independently retrieve the builder-session transcript.
- Only ADM-009 changes in the backlog and only APG-01 changes in the gate register. Gate-level acceptance, test status and release authority retain their prior boundaries.
- #417’s merge record is correct: approved head and merge have tree `84d67d8f1119f73d7541e9fa282e4fa4c80edd2c`; merge `bb832a3` has sole parent `3d7b235c0ea528a1e3cf48910320d21b735f27ca`; the complete diff is empty. Recorded time is 11:50:11Z.
- The stored final-head approval pack has **19 files and 18/18 valid checksum entries**. Every member is byte-identical to the resident original unpacked delivery pack. Previous stored packs remain unchanged. No fresh comparison of external ZIP container bytes is claimed.
- The guard change adds only the exact archived `integrity_review.json` path, with a comment. That file contains three quoted guard matches; the guard AST outside that one allowlist addition is identical. No wildcard, directory exemption or scanner change was introduced.

## Non-blocking record notes

Carry these to the next substantive records touch; neither needs a standalone commit or blocks this head’s technical approval.

**N-418-01 — backlog acceptance field.** `docs/admin_portal/APG_BACKLOG.csv:10` still has bare `NOT_RECORDED` in `founder_acceptance_status`. Make the distinction explicit: original P01-G scope accepted under D-20; follow-up/task completion acceptance still pending. Do not mark ADM-009 complete merely to reconcile this field.

**N-418-02 — final “Not implied” paragraph.** `docs/admin_portal/evidence/P01-G/P01-G_BUILD_RECORD_2026-10-15.md:124` still lists “Founder acceptance of P01-G” as not implied, although the new section above expressly records D-20. Scope that sentence to acceptance of this follow-up and ADM-009 completion, or label the original statement historical. Preserve the gate, policy, staging and production limits.

## Independent checks

| Check | Result |
|---|---|
| Whole frontend component suite | **76 suites / 298 tests passed**, zero failed or pending; all five subscription-health tests included |
| Production frontend build | **PASS**, CI mode, existing dependencies, localhost backend URL; no dependency installation |
| Backend P01-G + document/service-register guards + platform-role isolation | **43 passed**, four warnings: 29 + 7 + 7 |
| Browser | **Six state/viewport checks passed**: complete, partial and all-failed responses at both 1440×1000 and 390×844 |
| Stored pack | **18/18 checksums**, complete inventory and exact original-member comparison |
| Authored whitespace | Clean with CRLF allowance; archived review files excluded |
| Source identity | Exact head unchanged and shared checkout clean after testing |

The backend runner used sanitized synthetic settings and an isolated local MongoDB database that was removed afterward. The route tests use controlled fakes; passing checks are not deployed-runtime evidence. Backend runtime is unchanged; the focused rerun verifies compatibility and the new archive guard entry.

## Rendered QA

Flow: open the admin dashboard → read subscription health with a partial response → reload with a complete response → reload with all reads failed. The flow was repeated on desktop and mobile with the production frontend, actual router and AuthContext.

Environment: `http://127.0.0.1:4318/admin/portal/dashboard`, Chromium via existing Playwright, UTC browser timezone, 1440×1000 and 390×844. Browser plugin unavailable; the frontend-testing-debugging skill’s Playwright fallback was used. All API responses were synthetic and all external requests were intercepted, including web fonts. Screenshots therefore use fallback fonts. No backend, real login, staging or provider was contacted.

| Required browser check | Result |
|---|---|
| Page identity / nonblank screen | PASS: expected URL, EquineSync title, actual admin layout and meaningful card content |
| Framework overlay | PASS: absent |
| Console / page errors | PASS: zero captured errors |
| Response-derived timestamps | PASS: 12/12 shows 03:45; 10/12 shows 02:30; neither substitutes the 06:00 attempt time or KPI timestamp |
| All-failed state | PASS: 0/12 and unknown freshness, never the 04:00 attempt time; all ten displayed count cells unavailable |
| Existing count behavior | PASS: genuine zeros remain zero; partial failure leaves other valid values visible |
| Interaction loop | PASS: reload transitions update values, coverage, notices and freshness together |
| Layout | PASS: freshness wraps on mobile; no horizontal overflow in any checked state |
| Screenshot evidence | PASS: three desktop states and mobile all-failed state captured; desktop complete/partial and mobile all-failed images visually inspected |

Other browsers, live authentication, actual database outages and deployed end-to-end data flow were not exercised. Installing the Browser plugin would provide the integrated browser workflow for future UI reviews; it is not required for this approval.

## Next step and boundaries

The builder may recheck the full approved head, required checks and Founder GitHub approval, then use the existing squash auto-merge workflow pinned to `13c874cf48bf56b7e862f8297ae96041e4f20c62`. If the head changes, return the delta before carrying approval forward. After merge, verify the actual merge tree against the reviewed head and record its SHA.

Store this review pack and tidy N-418-01/02 with the next substantive records update; no pack-only or note-only commit is requested. Codex made no repository edits, commits, GitHub reviews, merge actions or auto-merge changes.

This approval is **not acceptance of the follow-up, ADM-009 completion, APG-01 closure, staging verification, a policy decision or production authorization**. D-20’s original scoped acceptance remains intact. Jobs configuration still represents stated intent, and the heartbeat/delivery, population exclusion, MRR normalization, pulse and CSV boundaries remain documented.

## Screenshots

![Synthetic local subscription-health validation: desktop complete](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR418_13c874c_Evidence/desktop_complete.png)

![Synthetic local subscription-health validation: desktop partial](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR418_13c874c_Evidence/desktop_partial.png)

![Synthetic local subscription-health validation: desktop all failed](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR418_13c874c_Evidence/desktop_all_failed.png)

![Synthetic local subscription-health validation: mobile all failed](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR418_13c874c_Evidence/mobile_all_failed.png)

