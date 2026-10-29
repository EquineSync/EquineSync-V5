# Shared editor recovery: case matrix (FF-39-R013)

Source: `main` at `229570d1`, 25 October 2026. Each case required by
FF-39-R013, the mechanism that provides it, and the test that proves it.
Mechanism files belong to their existing owners (shared editor and Care:
`useRegisteredEditor.js`, `useProtectedDraft.js`, `protectedDraftJournal.js`;
private files: `privateAttachments.js`, `recovery_attachments.py`). This
change adds tests only.

| # | Case | Mechanism | Proof |
| --- | --- | --- | --- |
| 1 | Drafts separate by author, barn, subject and record | Client identity `useProtectedDraft.js:29`; server `scope_key` and unique active index `input_recovery.py:692-698` | `test_recovery_draft_separation.py` (new): same author, two horses, separate drafts; saving one never fills another; another author or barn gets 404 `recovery_not_found`. Existing: `test_input_recovery.py::test_daily_check_types_are_distinct_and_experience_revocation_is_rechecked` (per check type), `protectedDraftJournal.test.js` binding rejection. Per `record_id` separation of one subject is not separately tested |
| 2 | A newer official version is detected and not overwritten | `base_version` sent on every command; preflight `editor_source_changed` and in-execution `care_source_conflict` (`care_editor_commands.py:83, 110`), the preflight refusal reaching the client as `editor_command_rejected` (`editor_commands.py`) | `useRegisteredEditor.staleBase.test.jsx` (new): preflight refusal keeps input and applies nothing; an in-execution conflict is read back by receipt, never re-posted. Existing server CAS: `test_care_editor_recovery.py::test_actual_care_write_cas_holds_race_between_preflight_and_update` |
| 3 | A stale or foreign response cannot overwrite or publish | `api.js:100-165` session and barn barrier; editor capture guard `useRegisteredEditor.js:71-74`; receipt identity `:116-131` | Existing: `useRegisteredEditor.test.jsx` identity and late-response cases; `useRegisteredEditor.originalScope.test.jsx`; `api.recovery.test.js` |
| 4 | Account switch hides the previous person's drafts | Identity includes user and barn; seal clears the form; server scopes per user and barn | Hide is proven: `useRegisteredEditor.test.jsx::identity change prevents previous actor response from applying`, `AuthContext.resume.test.jsx`. Round trip: `EditorRecovery.accountBoot.test.jsx` (new). One mounted editor: A signs out through the Save dialog, B (same barn) signs in to an empty form and B's own scope, B signs out, A signs in and A's draft is restored. No request opens, reads or writes the other person's draft; B's journal does ask the disposition endpoint about every draft on the device, and a discard receipt returned for A's draft is ignored, leaving A's local copy. The same round trip also holds across cold remounts |
| 5 | A broken attachment reference stays pending | `InvoiceDraftAttachments.jsx:47, 61`; checksum on restore `privateAttachments.js:116` | `Billing.attachments.test.jsx` (added cases): a selected file with no preserved bytes, or from another recovery, is flagged and kept. Task evidence restore has no pending indicator (`TaskCard.jsx:39-40`) |
| 6 | Submit requires valid assets | Client `Billing.jsx:366-368`, `TaskCard.jsx:60-67`; server `prepare_reference` and `validate_task_references` (`recovery_attachments.py:191-211`) before the completion insert | `test_task_evidence_reference_integrity.py` (new): changed metadata or link (409), unknown draft (404) or another task's file (403) refused before any completion or evidence row; untampered evidence completes; unfinished bytes cannot be attached. `TaskCard.evidenceRefusal.test.jsx` (new): a file that cannot be referenced blocks submission and keeps the evidence |
| 7 | No draft is restored or submitted before identity is validated | `api.js:75-81, 113`; `AuthContext.jsx:41-69` seal then `/auth/me` | `AuthContext.resume.test.jsx`, `api.recovery.test.js`. Integrated: `EditorRecovery.accountBoot.test.jsx` (new), with the editor mounted and no test-side gate. On a cold start with `/auth/me` pending, the editor stays empty and no recovery request is made; once it confirms, the draft restores. When the session changes under a running tab (storage event), the previous draft is sealed away and nothing reopens until `/auth/me` names the new account, which then opens only its own scope. When `/auth/me` fails, no recovery request is made at all. No request other than `/auth/*` is made before the account is confirmed, so nothing can be submitted either. The api module is mocked there, so its own session barrier stays proven by `api.recovery.test.js` |
| 8 | A retry after a lost response keeps the original identity | Attempt preserved with `request_id` before POST; check reads by the same id | Existing: `useRegisteredEditor.test.jsx::lost response is reconciled by original scoped GET, never another POST` and related |

Cases 4 (round trip) and 7 (integrated boot) are proven by
`EditorRecovery.accountBoot.test.jsx`: the real `AuthProvider`,
`InputRecoveryProvider`, `ProfileMenu`, `useProtectedDraft` and protected
draft journal (on the shared test IndexedDB), against a fake recovery server
that scopes each draft to the signed-in account. The editor is always
mounted, so only product code keeps it from opening a draft early. Tests
only; no mechanism file changed.
