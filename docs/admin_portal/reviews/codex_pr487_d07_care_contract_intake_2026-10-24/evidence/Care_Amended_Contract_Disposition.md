# D07 amended-interface disposition

**Accepted as an interface proposal, pending P01-E2 confirmation and implementation.** Care’s amended callable, witness schema and acceptance plan close D07-C01–06. The retained Care reviewer independently accepted the same exact bytes with no blocking metadata findings. All 16 manifest entries match their byte counts and SHA-256 pins; the final checkpoint and handoff are consistent.

The proposal preserves the exact v3 design: a fenced canonical seal before release, separate editor/canonical fingerprints, authority before recovery, explicit unknown evidence, and a default-off shared branch. `integrity_review` remains a held response, not a new stored lifecycle state. The shared hook retains the attempted baseline and checks the same attempt and generation before and after recovery save.

There is **no remaining identified semantic incompatibility or new Founder policy choice** in the shared proposal. Four concrete engineering dependencies remain:

1. P01-E2 confirms or amends the canonical field representations, bounds/nullability and callback/positive-proof-reader semantics.
2. P01-E2 binds a unique claim lookup, the acknowledged stored editor row and ContextVar cleanup; then proves the terminal seal fences all effect/release paths, including lost acknowledgements.
3. Care qualifies protected recovery-save ordering against stale attempts; any additional source seam is reported before an unlisted-file edit.
4. G3 confirms the four proposed shared paths/test reservations and serializes Care implementation before the canonical opt-in and retirement of interim deletion. The finite and integrated evidence then determines implementation acceptance.

Care remains the shared writer; the existing Claude P01-E2 builder remains the canonical/alias writer. The existing reviewers remain in place. This disposition grants no source lease, execution or activation. D07 remains open. The 15 backend, 10 frontend and 7 canonical entries are authored scenario groups, not collected tests; all remain **Not run**.

Exact packet: `/tmp/equinesync-care-d07-shared-agreement-20261024`.

- Amendment: `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`
- Retained review: `12cd059464c19503e1cd177e3776033363b766d867e3b0f59007ddb1089eb730`
- Handoff: `358f8219bdaf73d7926ee924877fef4a071bdda8845cfb0bca7ec3913d26fdc2`
- Manifest: `a1d2b7986b3a5e8ac1fe42bba6171266a16ca8446e94dbec773ace2abe01b5b1`
- Exact v3: `6bd7ad9d9df9c8a803324c625074605cc83be453513d7fd74526dfa738d9226e`

The companion JSON records each six-point closure, line references and full manifest verification. No product or runtime actions were performed.
