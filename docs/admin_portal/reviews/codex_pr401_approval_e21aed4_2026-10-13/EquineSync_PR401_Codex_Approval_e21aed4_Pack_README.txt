PR401 e21aed4713e487fb20984214952c57a6521f4f62: TECHNICAL APPROVAL.
Read the review and next-steps prompt. Live staging remains unverified.
The ZIP contains reviewer test logs/XML, offline dry-run output and fault probes.

Probe programs are unchanged reviewer evidence. They use injected fake external
services and refer to the exact source through its original absolute local path.
The session evaluator reuses definitions from the prior evaluator_auth_probes.py;
that unchanged file is included as Prior_Probe_Definitions.py. To reproduce in
a different checkout, deliberately update SOURCE/SCRIPT and PRIOR references in
a scratch copy to the correct reviewed source and included definitions file.
Do not relabel results from changed source as evidence for the pinned head.
The probe programs write JSON beside themselves; preserve packaged results.
The prior definitions file's old standalone assertions are historical; the new
probe imports only its definitions preceding async main, not obsolete outcomes.
The 63-test run uses local isolated MongoDB; no deployed service was exercised.

SHA256SUMS.txt covers all other files; ZIP integrity and hashes verified.
