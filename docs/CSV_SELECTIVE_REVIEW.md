# Selective CSV review

The CSV panel retains every original row and lets the user select only rows
classified as ready by the fresh preview. Nothing starts selected. Duplicate,
held, invalid and unselected rows remain itemized; an invalid unselected row
does not prevent a valid selected row from being imported. Editing, restoring,
locking or previewing again clears selection and requires a new review.

`selected_indexes` identifies zero-based positions in the full reviewed row
array. It must be nonempty, unique, in range and contain strict integers. Null
is rejected. The command fingerprint binds the original rows, source version
and selection. Current authority and row eligibility are checked before the
command claim, then rows are rebuilt against current context before effects.
The API's existing `commit_allowed` field remains the historical all-row hint;
it is not the selective editor's authorization rule.

The original file retains its deterministic actor/barn/kind batch identity.
Selection is immutable batch metadata and command-claim metadata. An exact
batch/request replays its receipt without recreating or rolling back later
user edits. Changing a file's selection requires its existing unresolved-row
retry workflow; it cannot open a new effect batch that repeats a renamed
successful horse. Retry receipts retain original source row indexes.

Requests that omit `selected_indexes` retain historical all-row behavior and
receipt shape. Those requests still skip duplicates and never insert invalid
or held rows. No existing stored receipt is migrated or retroactively changed.
An explicit selection cannot reinterpret a legacy batch's selection mode.

Unknown post-claim outcomes remain held. In particular, if concurrent commands
with different selections race for one file, the losing command cannot use
the winning selection's batch as its success receipt. It stays pending rather
than implying a retry is safe. Recovery checks that exact request with GET; it
does not automatically resubmit or select rows. Result GETs retain the existing
receipt-bookkeeping/reconciliation behavior but do not insert domain records.

No quota, model, email, payment, activation or deployment behavior changes.
Focused route/Mongo and mounted UI tests are implementation evidence. The full
FF-05-AC003 normal-login/browser acceptance remains Not run until separately
executed on the final source and isolated acceptance environment.
