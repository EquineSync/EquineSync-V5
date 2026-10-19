# Independent records review: D-08b and P01-E3 through P01-E6

Reviewed head: `1bf21f315d3119eee8a512bfa3a4b1b59ff371d0`.
Base: `f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0`.
Scope: the guardian decision record, four planned packets, parent P01-E addendum, and related decision-log/backlog/handoff state. Records review only; no runtime implementation or live behavior is certified.

## Result

No blocking finding in this scope. The new controlling record's normative message, from “I approve the following guardian-domain failure policy” through the end of its policy/recording directions, is byte-identical to the suggested message in the supplied Codex draft. This is a fidelity comparison; the draft is not itself evidence of Founder approval. The new record attributes acceptance to the Founder in the builder session.

- D-08b retains current active-guardian authority at the exact mutation boundary and expressly disallows a Founder/platform/barn-role override.
- Creation requires one confirmed durable atomic restriction-plus-audit-outbox commit; central delivery may remain pending without removing confirmed protection. Withdrawal requires confirmed central sanitized intent first and does not inherit the creation exception.
- Lost acknowledgements, delayed visibility, replay after withdrawal, payload-bound operation identity, reconciliation, private reasons, and unavailable restriction lookups remain in the controlling policy. E6 references that full policy and repeats its material failure-path acceptance requirements.
- E3/E4/E5/E6 map exactly to provider invoice run, Pulse visibility policy, trainer purchase resync, and the two guardian mutations. All four remain NOT STARTED, under ADM-005/APG-01, with no new backlog task or implied acceptance. The unchanged gate register therefore requires no new task membership.
- E3 and E5 depend on privileged-session/step-up and role/procedure enforcement; E4 and E6 preserve customer-domain authority. The common scope explicitly prevents automatically applying a manual operator's permissions to a scheduler or another customer's flow.
- F -> D -> E2 -> H remains the accepted sequence, and the reviewed permission-matrix reconciliation remains an entry condition before E2. New packet IDs do not reprioritize that sequence.
- The old 18 October decision pack, gate register, backend and frontend have no diff against base. D-08b supersedes the older open-policy statement by a dated record while preserving history.

## Nonblocking wording notes

1. `docs/admin_portal/PACKET_P01-E4_ADM-005-outside.md:40` says “a platform role is refused.” Its controlling scope at lines 25-27 correctly says that a platform role is not a substitute for active facility-manager authority. On the next records touch, use “a platform role alone, without the required facility-manager authority, is refused.” Do not turn this shorthand into denial of an otherwise-authorized facility manager who also has a platform role.
2. `docs/admin_portal/HANDOFF.md:94` says E4 and E6 “need only the merged P01-E core.” E6's explicit prerequisites at lines 34-39 also require demonstrated durable atomic commit on the supported topology. The handoff already says to follow the packet prerequisites, so this does not erase the controlling requirement, but remove “only” or mention the E6 topology demonstration when next editing the summary.

No tests were run by this subreviewer; the parent review owns checks, archive verification, final-head identity and final verdict.
