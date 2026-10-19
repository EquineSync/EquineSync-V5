# PR420 8e12688 integrity, records, classification and branding review

Head: `8e126880f12f3cbfb1c3d40a558e48314940d497`; base: `5612d7ed27af3d08cdb01491d417361507cfd627`.

## New verified finding: [P2] Bound the machine-key exception to the whole machine key

`scripts/check_brand_spelling.py:79` adds an unanchored replacement for `equinesync:` followed by identifier characters or dynamic markers. It masks the prefix of a longer display string, not just a machine key. Moreover `machine=True` applies to all non-HTML Python strings and generic JS literals, including literals later rendered through React variables.

Independent source-only reproduction:

- Python heading: `heading = "equinesync:your barn is ready"`
- Python message: `return f"equinesync:{name} is ready"`
- React heading using a variable containing either of those equivalent strings
- Legitimate idempotency key: `f"equinesync:{action}:{operation_id}"`

The base guard flags all five files. The new head guard flags none: it properly unblocks the machine key but also loses all four genuine display-copy violations. The submitted new test checks only a colon followed immediately by a space, so does not cover either partial-match path.

Requested correction: constrain the exception to an entire recognized machine-key shape or a contextually identified machine-key use; do not substitute an identifier prefix out of arbitrary text. Add static and interpolated display-copy regressions whose text follows the colon without a space and/or follows a dynamic part. Preserve the legitimate stable idempotency-key format.

Evidence: `probe_brand_exception.py`, raw `brand_exception_repro.json`, derived `brand_exception_summary.json`, `brand_fixtures/`. The raw `count: 5` is files scanned; the derived summary records five base findings and zero head findings.

Submitted guard suite passes 14/14; current repository scan finds 0 violations across 731 files. Those green checks do not detect the reproduced regression. No product source or machine key was changed in this review.

## R-420-D09 RESOLVED: records correction and committed coverage

AD33 now exists at `backend/tests/test_admin_audit_durability_p01e.py:1295`, marked requires_mongo. It performs the claimed domain-proof recovery and receipt transitions: completed with known audit → force receipt pending → audit unreadable yields explicit null → another unreadable GET stays null → restored store verifies true/success and persists it → known status not re-read; domain stays suspended and no extra audit action runs. The domain/receipt stores use local Mongo, while the audit store is the deliberately failing in-memory test store. Do not interpret this as a live durable-audit verification.

AST inspection and independent pytest collection both find 43 tests. The packet/build record now explicitly identify the prior AD33 claim at b7d1026 as false and distinguish its new implementation. Root reviewer runs the full focused runtime suite, including AD33.

The attachment's introductory correction identifies8e12688, but its internal head row and final arming paragraph still name26460d5. This is a nonblocking handoff tidy-up; any review/merge must use the actual reviewed head, not that stale paragraph.

## Rebase preservation

- Binary diff6e6e18b→b7d1026 equals5612d7e→feba025 byte-for-byte.
- Both patches SHA256:11ac2afceeca381b0fe25cbb044897f23e349a24fcff95d9929a49f7e9ce29c0.
- Old-head→rebased-head equals base change exactly (37 inherited branding-related files).
- Late26460d5→8e12688 changes only the two brand scripts and one build-record row.
- `audit_policy.py` is byte-identical to b7d1026; R42004/05 classifications remain intact.

## Stored review-pack identity

42/42 stored checksums verify. All 43 stored files equal the preserved original review_pack directory under `/tmp/equinesync-pr420-b7d1026/`, and REVIEW.md equals the standalone reviewer source there. The delivered ZIP/MD under Documents are compressed,dataless; a fresh read did not complete, so the comparison uses the resident original pack folder rather than claiming a new ZIP rehydration.

Evidence: `rebase_proof.json`, `pack_integrity.json`, `audit_collection.txt`, `audit_collection_metadata.json`, `brand_suite.txt`, `current_brand_scan.txt`.
