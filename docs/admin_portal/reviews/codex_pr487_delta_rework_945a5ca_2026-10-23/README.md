# PR #487 delta review pack

Reviewed head 945a5cafaf92a6c305540413a747f5f55f858500, base e19b538c7907c6d3d770d3162ea94e00f8db482b. Verdict REWORK. Read REVIEW.md then CLAUDE_FOLLOWUP.md.

SHA256SUMS covers every other pack member. The separately delivered Markdown is byte-identical to REVIEW.md. evidence contains exact Git/CI identity, source integrity, changed backend diff, run logs/JUnit, independent review notes and runnable fault probes. findings.json is a compact index; REVIEW.md controls scope and limitations.

Five reviewer pytest cases intentionally fail their expected-safety assertions on this head. Positive-reproduction scripts instead assert the observed defect and exit zero. Do not confuse those conventions. The normal 26-case real-Mongo run and separate 420-pass isolated run overlap; they are not a unique aggregate total.

Probes retain their measured absolute scratch paths. To reproduce elsewhere, archive the exact head into a new disposable source folder and adjust source/evidence paths in the copied launchers. The real-Mongo harness uses a dedicated loopback process on port 27187, suppresses application lifespan and blocks outside sockets; never point it at shared, staging or production data. The review's own Mongo process was stopped after verification. The lease-race probe uses actual claim/audit/Mongo functions and synthetic callbacks modeling KYC's generated ids. Handler and alias probes use actual routes with synthetic storage; provider/crypto operations are synthetic. No real .env or provider credentials are needed.

Synthetic JWT strings and token-bearing actor fixture representations in copied failure logs/XML are redacted. REDACTIONS.json records counts; originals stay in the resident scratch evidence. Diagnostic subreports can contain superseded hypotheses; the final REVIEW.md explicitly resolves the true-base alias comparison and governs the verdict.

The review does not approve, merge, arm auto-merge, accept packets, close gates or authorize staging/production.
