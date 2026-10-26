# AI review provenance and stock truth (FF-38-R003, R005, R006)

Code: `backend/core/ai_review_provenance.py`, with hooks in `backend/core/ai_workflows.py` (`add_candidates`, `validate_unit`, `write_unit`, `projection`) and `frontend/src/components/AiWorkflowPanel.jsx`. Switch: `AI_FEATURES` must name `review_provenance` (comma list, unset by default). Off, workflows behave as before.

With the switch on:

- **Provenance (R003).** Each proposed unit records `provenance`: an AI inference (not a recorded fact), the source type, the source's as-of time, and the model's own source reference and observed date where it gave them. The panel shows this on each item. A saved record carries `ai_provenance` (`basis: ai_inferred_human_reviewed`, reviewer, review time).
- **Clarification before save (R003, R005).** A counted quantity without a unit, or a work due date that is not a real `YYYY-MM-DD` date, is listed under `clarifications`. Such an item cannot be selected, and a confirm that includes it is refused (`workflow_clarification_required`). Confidence never replaces it.
- **Stock truth (R005).** For observed inventory sources (photo, purchase invoice, service invoice), a unit starts with quantity and storage unknown, so only the reviewer can enter them. The observation stays readable on the source output. Saved inventory records `quantity_basis`: `unknown` or `reviewer_confirmed`. A save never updates an existing record's on-hand quantity.
- **Planned work (R006).** Work tickets record `work_timing: planned` and `performance_recorded: false`. A ticket is never evidence that work was done. Per-item authority is rechecked at review, confirm and write, as before. Native voice capture is FF-48 future device work.
