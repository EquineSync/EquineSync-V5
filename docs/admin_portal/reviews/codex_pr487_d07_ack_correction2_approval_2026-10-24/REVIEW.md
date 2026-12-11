# PR #487 — canonical ACK correction 2 accepted

24 October 2026. **APPROVED at the written-contract level. D07-ACK-01 and D07-ACK-02 are resolved in the agreement. No remaining blocking document finding.** D07 runtime closure and PR #487 implementation approval remain pending.

## Scope and identity

Reviewed the correction-2 text pasted by the user in this chat, against correction 1 (`29276d41108470b8e537a213a282d315ff3b0cea8513a4f9fe11405a00d9c05d`), the original canonical ACK (`9f229a58b5991acb077de923043d65735520be528d221352cfedd6eb0935a707`), the correction-1 review and follow-up, and Care's unchanged contract (`42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`). Those earlier files were rehashed; the prior review pack's 11 checksums verify.

Correction 2 arrived as a chat message, not a separately supplied file. The pack includes an identified local transcription with normalized Markdown whitespace. Its checksum identifies that transcription only; no original correction-2 file hash or byte identity is claimed. The substantive adopted paragraph matches the requested clarification. An independent narrow document check agreed with the dispositions below.

## Findings closed in writing

| Finding | Disposition |
|---|---|
| D07-ACK-01 | Resolved. Correction 1 validates the unique candidate before treating it as no seal. Correction 2 now defines the creation-time binding as the 16 association fields only, excluding schema/reason/sealed_at. Terminal reason/time remain on the claim. The seal compares the existing association without replacing it; the conflicting original item-6 wording is explicitly superseded. Full witness construction follows confirmed readback and uses the exact persisted terminal fields. |
| D07-ACK-02 | Resolved, unchanged. Failed or unconfirmed alias receipt admission stops before any canonical call, claim, action intent or effect. There is no direct-call fallback. Genuine direct-key behavior and ContextVar cleanup retain their separate agreed handling. |

The corrected contract is internally consistent: an unsealed claim can have a valid immutable association without claiming a refusal, while the full Care witness exists only after a confirmed seal. Care's closed witness schema, strict types, bounds, missing-versus-null rules and public response remain unchanged. No new Founder decision is needed.

## Required implementation evidence

The new planned controls cover a valid running bound claim without terminal fields; unchanged association across sealing and refusal of a changed association; and exact persisted seal timestamps after lost acknowledgements. Keep all prior obligations: strict absence/malformed distinctions, duplicate/read-failure holds, healthy-backend zero canonical calls/effects on admission failure, ContextVar cleanup, all eleven aliases including facility disable, genuine direct/no-op behavior, terminal fences, concurrent stale owners, positive-proof contradictions, receipt/reload recovery and unchanged protocol controls.

These are test commitments only. No product tests were collected or run in this document review, and no implementation was supplied by correction 2. The words "tests exactly as committed" are understood as retained obligations, consistent with the message's explicit "Nothing is implemented" and planned-test heading; this review does not certify code commits or passing tests.

## Next step and boundaries

Care can continue its released default-off shared implementation. Qualify and publish that shared change to main through its reviewed path. The existing Claude builder then integrates the published main change and implements the agreed canonical seal, binding, fences, observers, all-eleven-alias opt-in and removal of the interim receipt deletion. Return the exact integrated head/base, source pins, collected test inventory, commands/environment and raw results for implementation review. Shared fake tests do not establish real-driver terminal exclusion.

No further written ACK correction is requested. This document approval neither performs the opt-in nor approves a future implementation, merge, packet acceptance or gate closure.

A fresh read-only check confirms PR #487 remains open at `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce`, base/current main `e19b538c7907c6d3d770d3162ea94e00f8db482b`, with auto-merge off. Six reported checks succeeded for that existing published head. They do not test this future change. Timestamped status evidence is included.

No product source, builder file, decision register, PR approval/merge setting, staging/production service or deployment was changed. No message was sent to another chat. **D07 remains open until the integrated implementation is reviewed and its evidence supports closure.**
