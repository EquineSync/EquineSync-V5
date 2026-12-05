# Codex delta-4 review — PR #487 at `10216db`

**REWORK for the PR: only the existing R-487-D07 remains open. R-487-D02 and R-487-D06 are resolved at this head. R-487-D08 remains resolved.** No additional runtime blocker was found in this delta. Keep auto-merge off while D07 is implemented and reviewed.

24 October 2026. Technical review of P01-E2, including proposal-v2 semantics. This is not Founder acceptance, ADM-005 completion, APG-01 closure, permission expansion, staging verification or production authority.

| Identity | Verified value |
|---|---|
| PR | [EquineSync-V5 #487](https://github.com/rianray2012-coder/EquineSync-V5/pull/487) |
| Head | `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce` |
| Tree | `3be449ff2308605635ae379ddce6a9b9dc9868e6` |
| Parent / prior reviewed head | `37788f201517209a20ee8a4184107a517bdd1192` |
| Base / observed main | `e19b538c7907c6d3d770d3162ea94e00f8db482b` |
| Exact source check | 3,544 tracked blobs; zero mismatches |

## Dispositions

### R-487-D02 — resolved: freeze historical terms in the original plan

`backend/routes/admin_billing_actions.py:2064–2080` now resolves and freezes the barn assignment's effective basis points, cap, mode and scheduled flag when the immutable plan is created. Ledger settlement at `2089–2112` reads that snapshot instead of consulting later configuration. Provider/practice fee-tier planning and ledger output likewise use the frozen `effective_bps` (`1503–1512`, `1525–1537`).

Independent real-Mongo probes exercised a landed update with lost acknowledgement, followed by changed defaults and a clock advance before settlement:

- Scheduled override and return-to-default assignments both preserve the original **75 bps / 2,500-cent cap** in the historical entry after defaults become **100 / 3,000**.
- The original timestamp and scheduled flag survive. The barn receipt's live view remains distinct: it shows the activated override or the new platform defaults as appropriate.
- Another same-key replay leaves exactly one unchanged ledger entry.
- Synthetic compatibility fixtures representing older persisted plans without `historical_effective` produce null historic terms and `historical_terms_recorded: false`, rather than inventing historical values from current configuration.
- Provider fee-tier probes likewise keep the originally frozen rate after a synthetic resolver change; an older plan without that field reports null and false. The current-view resolver remains separate.

These six cases passed. The legacy fixtures remove only the new plan field after the first uncertain write to model the persisted pre-delta shape; this is not a production migration or corruption-recovery claim. Evidence: `evidence/root/test_fixed_cases.py`, `barn_*` and `provider_*` JSON files, and JUnit.

### R-487-D06 — resolved for the reviewed API path: refuse the reset

`backend/routes/admin.py:80–109` preserves access, confirmation and privileged-step-up checks, then refuses an otherwise eligible `/api/seed` request with **409 `starter_reset_unavailable`**. It never calls the claim runner or seeder. This implements the previously offered safe-refusal alternative rather than asserting a timestamp-based membership boundary.

Four independent real-Mongo cases covered presence/absence of an idempotency key and a healthy/unavailable audit store. All returned 409 on the original request and retry. No destructive delete method was called, no reset claim/intent/outcome was created, and both the original row and a later inserted row with a preallocated old ObjectId survived. Existing history survived. With a healthy audit store, two denied attempt rows with status 409 persisted. With an unavailable store, no attempt row persisted; refusal still held. Do not describe attempted denial logging as guaranteed persistence during an outage.

A separate real-router probe covered 11 gate cases without allowing domain-database access: production/default-off, missing or invalid credentials, customer role, bad confirmation, missing/stale privileged proof, eligible barn/platform admin and audit outage. The seeder, analytics action and claim runner were never reached. See `evidence/tests/` for the exact cases and measured results.

The removed reset-execution/retry tests are appropriately replaced by refusal, preservation and gating cases. **Re-enabling reset is future work requiring the writer-enforced boundary; this review does not approve a reset implementation.**

The opt-in startup auto-seed remains a separate, pre-existing path. `core/lifespan.py` and `core/config.py` are byte-identical to the PR base; auto-seed is disabled by default, disabled in production, and gated on an empty users collection. The plain clear is pre-existing relative to the base; the audit-history exclusion is retained. An empty users collection does not prove quiescence or that every collection is empty. This retained startup limitation is not presented as concurrent-reset safety or as a newly introduced API bypass.

### R-487-D07 — P2, still open: implement durable refusal recovery

The unchanged runtime still deletes a pending editor receipt in `backend/core/admin_editor_commands.py:42–60`. The previously established lost-acknowledgement/lost-response recovery gap remains. The builder correctly labels the fix as proposed, not implemented. This round does not claim another runtime reproduction of that unchanged path.

**Proposal v2 addresses the six prior concepts:** terminal no-effect evidence; distinct bound fingerprints; unknown acknowledgements; seal-before-receipt ordering and contradiction hold; current-authority/protected-protocol boundaries; durable recovery preservation before releasing the UI. It also names the existing Care/P01-E2 ownership and G3 coordination correctly. No new Founder policy choice is needed.

Before implementation, make these two sequencing details explicit in the agreed contract. They clarify the existing repair; they are not two new runtime findings:

1. **Seal inside the canonical runner before releasing ownership.** Current `admin_action_claims.run` calls `_release(..., OPEN, no_effect=True)` and rethrows at `577–581`; `_release` nulls the lease at `430–436`. The alias catch at `admin_editor_commands.py:129–132` therefore no longer owns that lease. The alias-specific canonical branch must attempt and confirm the seal under its existing ownership **before** generic OPEN release or exception escape, then supply the confirmed typed witness to the alias. Keep direct non-alias keyed refusal/retry behavior unchanged. An unconfirmed seal stays held; do not reacquire a released claim merely to infer non-effect from absent proof.
2. **Invalidate ownership atomically and protect terminal state everywhere.** The seal CAS must require the exact non-null owner, RUNNING state and no effect marker, and atomically write the terminal binding while clearing/invalidating `lease` and `lease_until`. Current `_cas` matches the lease (`395–405`), so changing state alone would not fence a later effect-marker write. All takeover/effect/cleanup/settlement paths must reject terminal claims; the sealed branch must bypass generic OPEN release. Readback must confirm both the binding and invalidated ownership. Uncertain or stale ownership stays held.

Suggested wording, ready for the shared contract:

> For a bound admin alias, the canonical runner handles an intent refusal by attempting and confirming the seal before any OPEN release or exception escapes; it returns or raises the confirmed typed witness to the alias. The existing direct-key path continues to release OPEN.
>
> The sealing CAS atomically writes `sealed_no_effect` and its immutable binding and clears or invalidates `lease` and `lease_until`; all subsequent transitions refuse terminal claims, and the sealed branch bypasses generic release and settlement cleanup. Readback verifies the same terminal binding and invalidated ownership.

Care still owns shared `register_editor_command`, receipt handling and `useRegisteredEditor`; P01-E2 owns canonical claims, binding and admin adapter integration. G3 serializes the overlap. The callable/witness schema needs those owners' agreement. This review did not message those chats or authorize another writer.

Implementation evidence must retain v2's listed cases, particularly lost terminal acknowledgements before/after landing; reload GET and same-request POST; both fingerprint bindings; current-authority refusal; stale-owner execution after sealing; completion/rejection races; contradiction hold; recovery-save failure and stale UI; unchanged direct-key behavior and unchanged legacy/protected registrations. **A proposal review does not close D07.** The detailed source/contract note is `evidence/policy/D07_PROPOSAL_V2_REVIEW.md`.

## Measured verification

| Independent check | Result |
|---|---|
| Four focused application suites, assembled routes and private Mongo | **48 passed** |
| Related isolated backend selection | **421 passed, 20 skipped, 1 live deselected** |
| Additional real-Mongo historical-term/refusal probes | **10 passed** |
| Separate real-router seed gate/no-domain-access probe | **11 passed** |
| Newly stored review packs | **50/50 and 43/43 checksums; all 95 members match resident originals** |
| Earlier manifests | Decisions 9/9; prior packs 34/34 and 51/51; build record 1/1 |
| Previously archived review members | **1,428 unchanged** |

Selections overlap; do not add these as a unique aggregate test count. The 421-pass selection blocks sockets and skips database-required cases. The 48-pass and ten-case runs used a private loopback Mongo, a fresh synthetic environment, disabled application lifespan/background jobs and blocked other network connections. The private Mongo was stopped after review. The builder checkout and shared Mongo were not modified. There was no new browser/Jest, provider, staging or production run.

The builder's full 71-file result and explanation for its nine failures are reported in its handoff; this review does not independently certify that entire run or its flake diagnosis. Current-head CI is recorded separately. Accepted policy, permissions, admin alias implementation, generic editor/hook, decision log, permission matrix, gate register and the approved classification table are unchanged from `37788f2`.

The GitHub head/base/main/CI observations are time-stamped in the pack; auto-merge remains null. The backend known-failure gate was still in progress at the recorded observation, while the other five reported checks were successful. Overall REWORK remains because D07 is unimplemented, regardless of eventual CI outcome.

## Small record correction for the next substantive touch

`seed_data.py:37–39` still describes the reset's own intent/outcome surrounding execution. The only remaining caller is startup auto-seed, which does not add those rows. Correct that comment when touching these records/source next; retain the accurate audit-history exclusion. No standalone wording or pack-only commit is requested.

**Next:** agree the two precise D07 sequencing details with the existing shared owner, implement and test the durable contract under the recorded ownership, retire the interim deletion, and return the exact head/base for review. D02 and D06 need no further rework on this evidence.
