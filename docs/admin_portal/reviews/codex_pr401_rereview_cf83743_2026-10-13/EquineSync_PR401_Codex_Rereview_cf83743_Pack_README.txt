PR #401 re-review at cf8374326a5ef2f1918389fae56186e164d2bc76 — REWORK

Read the review first; send the companion follow-up prompt and this pack to Claude Code.
Do not run the reviewed staging script with --apply yet.

The two probe programs are unchanged diagnostic reproductions. They import the
reviewed script from its original absolute source path. Reproduction requires
that exact source revision at that path (or deliberate adjustment of SCRIPT).
The security probe replaces Motor and HTTP with fakes before invoking _apply;
the evaluator probe calls only pure helpers. Each writes a JSON result beside
itself. Run only in a separate directory if preserving this immutable pack.
The scripts' output names are their original security_probes.json and
evaluator_probes.json; the packaged recorded outputs use the package prefix.
Neither is a live staging instruction or a substitute for maintained tests.

Dry_Run is the CLI's actual output using a fake URI/database and no --apply.
Checks are the reviewer's 38-test local run. Evidence JSON records commands,
source hashes, limits and GitHub state at the time of packaging.
SHA256SUMS.txt covers all other files; the ZIP was checked for integrity.
