# PR #1868 signed-in payer verification

December 6, 2026 at approximately 11:21 p.m. Central. The Gate D website and healthy API both served `dfdffb3166205fa869e0d87a7ea44b289b0eb1f6` before and after the walk.

The two #1849 synthetic accounts recovered access through their dedicated inboxes. Their signed-in identities and roles matched the prior records in Synthetic Test Barn. The trainer created one adult synthetic rider, linked it to the designated payer through the supported app route, and verified the link on reread. The trainer recorded three separate proposals through the supported agreement API.

| Case | Source reference | Agreement version | Observed on the payer card before and after reload |
| --- | --- | --- | --- |
| Half | SYNTHETIC-QA-1868-HALF | Version 1, source qa-v1 | Each covered group lesson uses one half of a lesson unit. |
| Quarter | SYNTHETIC-QA-1868-QUARTER | Version 1, source qa-v1 | Each covered group lesson uses one quarter of a lesson unit. |
| Pending comparison | SYNTHETIC-QA-1868-PENDING | Version 1, source qa-v1 | Terms displayed and status pending. The group-rate sentence was absent. |

The designated adult payer accepted the half and quarter versions through the ordinary payer screen, with two successful acceptance responses. On both reads, each accepted version matched the specific payer and rider, and its nonempty source hash matched the accepted source hash. The comparison remained pending. A fresh read confirmed all four #1849 offers were still pending.

The walkthrough performed zero checkout or payment actions. Both sessions signed out with HTTP 200. The temporary profiles and credential files were removed and the shared sign-in slot was released.

[Signed-in trace](staging-1868-walk-dfdffb31.jsonl) · [Half](staging-1868-payer-half-dfdffb31.png) · [Quarter](staging-1868-payer-quarter-dfdffb31.png) · [Pending](staging-1868-payer-pending-dfdffb31.png)
