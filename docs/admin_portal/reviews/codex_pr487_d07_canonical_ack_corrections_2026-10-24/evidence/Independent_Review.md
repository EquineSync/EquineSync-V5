# Independent canonical D07 ACK review

**Care’s conditional four-path implementation can proceed against its unchanged, default-off contract. The canonical ACK needs two corrections before joint acceptance or admin opt-in.** This review grants no lease; G3 retains preimage/collision checks and dispatch.

Reviewed full ACK SHA `9f229a58b5991acb077de923043d65735520be528d221352cfedd6eb0935a707` against Care amendment `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba` and exact v3 `6bd7ad9d9df9c8a803324c625074605cc83be453513d7fd74526dfa738d9226e`.

1. **D07-ACK-01 — validate before declaring no seal.** ACK59 returns `None` for any nonsealed row, while validation at61–66 is limited to sealed rows. Care37–41 requires malformed/mismatched evidence to hold. Validate recognized state, identity/mapping and any present binding before returning authoritative absence. A valid legacy nonsealed row may legitimately lack a terminal binding; a malformed present binding, unknown state or inconsistent identity may not become absence. A sealed row requires its complete binding.
2. **D07-ACK-02 — do not downgrade an unbound alias to a direct call.** ACK77 lets an alias without a confirmed stored row reach the canonical runner. Its refusal example does not prevent a healthy audit path from performing the action. Care107 explicitly prohibits reaching the canonical alias path without confirmed binding. Abort the alias before any canonical call/claim/effect; preserve direct-key behavior only for actual non-alias direct requests.

These are canonical-side semantic corrections, not new Founder decisions and not reasons to weaken or postpone independently safe default-off shared implementation. Canonical opt-in and D07 closure remain held until the corrections and integrated evidence are accepted.

The remaining terms are compatible design commitments:

- Exact callback, schema, dual fingerprint binding and compact proof are acknowledged. Canonical source/results must still substantiate the author’s fit assertions.
- Bounded duplicate detection is suitable after correction1.
- Seal-before-release, readback after raised writes and terminal fences match v3; exact transition/race evidence remains required.
- Strict positive observation is acknowledged. Implementation must distinguish missing keys from present null/false/malformed proofs or containers.
- The facility-disable `claims.run` seam is a necessary canonical integration dependency for all eleven aliases, not a Care file or a shared-interface blocker. G3 confirms its owner/preimage. Preserve existing authority/audit/preconditions and test direct-caller Idempotency-Key/428 compatibility; omitting the seam leaves that alias’s D07 case open.

No source was edited or executed. All planned tests remain **Not run**. No PR, runtime, merge or deployment acceptance follows. The JSON records exact clauses, corrections and finite evidence obligations.
