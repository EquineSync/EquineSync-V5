# AI review provenance and stock truth (FF-38-R003, R005, R006)

Code: `backend/core/ai_review_provenance.py`, with hooks in `backend/core/ai_workflows.py` (`add_candidates`, `validate_unit`, `write_unit`, `projection`) and `frontend/src/components/AiWorkflowPanel.jsx`. Switch: `AI_FEATURES` must name `review_provenance` (comma list, unset by default). Off, workflows behave as before.

With the switch on:

- **Provenance (R003).** Each proposed unit records `provenance`: an AI inference, not a recorded fact. It also records the source type, `draft_generated_at` (when the model ran, not when the photo was taken or the invoice was dated), the model's own `model_reported_date` (unverified), and its `source_reference`. The panel shows this on each item. A saved record carries `ai_provenance`, which adds the reviewer and the review time.
- **Clarification before save (R003, R005).** These items are listed under `clarifications`:
  - a counted quantity without a unit;
  - a work due date that is not a real `YYYY-MM-DD` string (untyped model values included).

  Such an item cannot be selected, and a confirm that includes it is refused (`workflow_clarification_required`). Confidence never replaces it. If the switch is turned on while a reviewed item needs clarification, that item becomes a `conflict` in its plan, and a fresh review recovers it.
- **Stock truth (R005).** Units from observed inventory sources (photo, purchase invoice, service invoice) start with quantity and storage unknown. The observation stays readable on the source output. This is a starting value plus the existing review screen, which asks the reviewer to verify any quantity. The server cannot tell a typed quantity from one a client copied back from the draft. Saved inventory therefore records only what is known in `quantity_basis`:
  - `unknown`: no quantity;
  - `entered_in_review`: the unit started unknown, so only review set it;
  - `ai_proposed_reviewed`: for example a voice transcript, which is not an observed source;
  - `not_tracked`: units created before the switch.

  A save never updates an existing record's on-hand quantity. The legacy single-draft official-save route (`/api/ai/draft-jobs/{id}/official-save`) is unchanged by this switch.
- **Planned work (R006).** Work tickets record `work_timing: planned` and `performance_recorded: false`. A ticket is never evidence that work was done. Per-item authority is rechecked at review, confirm and write, as before. Native voice capture is FF-48 future device work.
