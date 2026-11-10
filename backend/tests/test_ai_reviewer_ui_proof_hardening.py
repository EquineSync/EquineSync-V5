from pathlib import Path


AI_AUTOMATION = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "AiAutomation.jsx"
PRIMITIVES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Primitives.jsx"


def _source() -> str:
    return AI_AUTOMATION.read_text()


def test_ai_reviewer_lanes_have_stable_test_ids():
    source = _source()

    assert "data-testid={`ai-draft-review-lane-${lane.toLowerCase().replace(/[^a-z]+/g, \"-\")}`}" in source
    for lane in [
        "Invoices",
        "Service notes",
        "Ride data",
        "Scheduling notes",
        "Voice transcripts",
        "Photo inventory",
        "Health observations",
    ]:
        assert f'"{lane}"' in source


def test_ai_reviewer_checklist_has_stable_test_ids():
    source = _source()

    assert 'data-testid="ai-draft-review-checklist"' in source
    assert "data-testid={`ai-draft-review-check-${item.toLowerCase()" in source
    for checklist_item in [
        "Confirm the source belongs to the current barn or user context.",
        "Edit or reject uncertain line items, names, quantities, dates, and prices.",
        "Treat health scores and service suggestions as draft decision support only.",
        "Do not use AI health drafts as diagnosis, treatment, medication, emergency triage, or provider-message instructions.",
        "Use official save only for Founder-approved inventory and work-ticket lanes.",
    ]:
        assert f'"{checklist_item}"' in source


def test_health_observation_reviewer_has_draft_only_clinical_boundary_hooks():
    source = _source()

    assert '["health_observation", "Health observation"]' in source
    assert "Organize draft health observations and a review-only health score candidate" in source
    assert 'data-testid={`ai-health-draft-only-boundary-${job.id}`}' in source
    assert 'data-testid={`ai-health-no-diagnosis-boundary-${job.id}`}' in source
    assert 'data-testid={`ai-health-score-candidate-${job.id}`}' in source
    assert 'data-testid={`ai-health-score-save-gated-${job.id}`}' in source
    assert 'data-testid={`ai-health-boundary-checklist-${job.id}`}' in source
    assert 'data-testid={`ai-health-candidate-only-${job.id}`}' in source
    assert 'data-testid={`ai-health-reviewer-decides-escalation-${job.id}`}' in source
    assert 'data-testid={`ai-health-do-not-notify-save-${job.id}`}' in source
    assert 'data-testid={`ai-health-no-clinical-action-${job.id}`}' in source
    assert "not a diagnosis, treatment plan, medication instruction, emergency triage decision" in source
    assert "official health-score save remains separately gated" in source
    assert '"health_score"' not in source


def test_ai_reviewer_surfaces_expanded_pilot_extraction_lane_previews():
    source = _source()

    assert "sourceLanePreviewFor" in source
    assert "Object.entries(value)" in source
    assert '`${labelFor(key)}: ${textFromValue(entryValue) || String(entryValue)}`' in source
    assert 'testId: `ai-draft-expanded-photo-inventory-${job.id}`' in source
    assert 'testId: `ai-draft-expanded-invoice-service-${job.id}`' in source
    assert 'testId: `ai-draft-expanded-voice-capture-${job.id}`' in source
    assert 'testId: `ai-draft-expanded-ride-data-${job.id}`' in source
    assert 'testId: `ai-draft-expanded-schedule-${job.id}`' in source
    assert 'testId: `ai-draft-expanded-training-note-${job.id}`' in source
    for visible_label in [
        "Room or area",
        "Storage state",
        "Payment status",
        "Payment review",
        "Reconciliation questions",
        "Action summary",
        "Expense candidates",
        "Work-ticket candidates",
        "Schedule candidates",
        "Itinerary candidates",
        "Notification preview",
        "Calendar boundary",
        "Training notes",
        "Voice boundary",
    ]:
        assert visible_label in source


def test_ai_voice_reviewer_has_hands_free_work_task_training_boundaries():
    source = _source()

    assert "isVoiceSource" in source
    assert "voiceReviewBoundaryFor" in source
    assert 'data-testid={`ai-voice-review-boundary-${job.id}`}' in source
    assert 'data-testid={`ai-voice-hands-free-copy-${job.id}`}' in source
    assert 'data-testid={`ai-voice-no-send-mutation-copy-${job.id}`}' in source
    assert 'data-testid={`ai-voice-work-ticket-review-save-allowed-${job.id}`}' in source
    assert 'data-testid={`ai-voice-training-note-draft-only-${job.id}`}' in source
    assert 'data-testid={`ai-voice-no-participant-send-${job.id}`}' in source
    assert 'data-testid={`ai-voice-no-payment-calendar-medical-${job.id}`}' in source
    assert 'data-testid={`ai-voice-review-candidate-${job.id}`}' in source
    assert "Paste a transcript to create draft work tickets, task notes, inventory notes, training notes" in source
    assert "Audio recording is not available here." in source
    assert "Voice drafts cannot send participant messages, change calendars, mark payment status" in source
    assert "make medical or safety decisions" in source


def test_ai_schedule_reviewer_has_calendar_notification_no_send_hooks():
    source = _source()

    assert "isScheduleSource" in source
    assert "scheduleReviewBoundaryFor" in source
    assert 'data-testid={`ai-schedule-calendar-boundary-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-no-calendar-mutation-copy-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-participant-notification-gate-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-no-calendar-mutation-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-no-participant-notification-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-human-confirmation-required-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-privacy-review-required-${job.id}`}' in source
    assert 'data-testid={`ai-schedule-review-candidate-${job.id}`}' in source
    assert "AI cannot create, update, delete, or publish calendar events" in source
    assert "Participant notifications require separate human approval" in source
    assert "recipient opt-in review" in source
    assert "privacy-safe copy review" in source


def test_ai_invoice_payment_review_boundary_has_stable_no_mutation_hooks():
    source = _source()

    assert "isInvoiceSource" in source
    assert "invoicePaymentReviewFor" in source
    # The mounted paymentBoundary tests exercise hostile candidate claims;
    # this source-level check only verifies the review projection is connected.
    assert "return paymentReviewProjection(" in source
    assert 'data-testid={`ai-invoice-payment-boundary-${job.id}`}' in source
    assert 'data-testid={`ai-invoice-no-payment-mutation-${job.id}`}' in source
    assert 'data-testid={`ai-invoice-no-finalization-${job.id}`}' in source
    assert 'data-testid={`ai-invoice-subscription-separation-${job.id}`}' in source
    assert 'data-testid={`ai-invoice-payment-review-candidate-${job.id}`}' in source
    assert 'data-testid={`ai-invoice-reconciliation-questions-${job.id}`}' in source
    assert "Payment status is draft review only" in source
    assert "AI cannot finalize invoices, mark paid or unpaid, charge, refund, issue credits" in source
    assert "change EquineSync subscription entitlements" in source
    assert "Trainer and facility receivables stay separate from EquineSync subscription billing" in source


def test_ai_work_candidates_include_voice_work_ticket_candidates():
    source = _source()

    assert "...arrayValue(result.draft_work_ticket_candidates)," in source


def test_status_pill_forwards_test_hook_props():
    source = PRIMITIVES.read_text()

    assert 'dot, surface, ...rest }' in source
    assert '<span className={`status-label${backing}`} data-tone={known} {...rest}>' in source


def test_ai_reviewer_structured_review_sections_have_stable_test_ids():
    source = _source()

    assert 'data-testid={`ai-draft-structured-review-${job.id}`}' in source
    assert 'data-testid={`ai-draft-review-summary-${job.id}`}' in source
    assert 'data-testid={`ai-draft-missing-info-${job.id}`}' in source
    assert 'data-testid={`ai-draft-blocked-actions-${job.id}`}' in source
    assert "Draft Review Summary" in source
    assert "Missing Information" in source
    assert "Blocked Actions" in source


def test_ai_inventory_candidate_reviewer_has_human_confirmed_lane_save_hooks_and_local_actions():
    source = _source()

    assert 'data-testid={`ai-draft-inventory-candidates-${job.id}`}' in source
    assert 'data-testid={`ai-draft-inventory-no-save-${job.id}`}' in source
    assert 'data-testid={`ai-draft-inventory-candidate-${job.id}-${index}`}' in source
    assert 'data-testid={`ai-draft-inventory-candidate-name-${job.id}-${index}`}' in source
    assert 'data-testid={`ai-draft-inventory-candidate-confidence-${job.id}-${index}`}' in source
    assert 'data-testid={`ai-draft-inventory-candidate-disposition-${job.id}-${index}`}' in source
    assert 'data-testid={`ai-draft-inventory-mark-reviewed-${job.id}-${index}`}' in source
    assert 'data-testid={`ai-draft-inventory-mark-duplicate-${job.id}-${index}`}' in source
    assert 'data-testid={`ai-draft-inventory-mark-rejected-${job.id}-${index}`}' in source
    assert "use the explicit official-save confirmation when this lane is appropriate" in source
    assert "api.post(`/inventory" not in source


def test_ai_official_save_ui_has_explicit_human_confirmation_boundary():
    source = _source()

    assert "OFFICIAL_SAVE_LANES" in source
    assert "inventory_supply" in source
    assert "work_task_repair" in source
    assert "api.post(`/ai/draft-jobs/${job.id}/official-save`" in source
    assert 'data-testid={`ai-draft-official-save-panel-${job.id}`}' in source
    assert 'data-testid={`ai-draft-official-save-open-inventory-${job.id}`}' in source
    assert 'data-testid={`ai-draft-official-save-open-work-${job.id}`}' in source
    assert 'data-testid={`ai-draft-official-save-confirm-${job.id}`}' in source
    assert 'data-testid={`ai-draft-official-save-checkbox-${job.id}`}' in source
    assert 'data-testid={`ai-draft-official-save-confirm-submit-${job.id}`}' in source
    assert "I reviewed this AI draft, confirmed the barn context" in source
    assert "Health, billing, legal, notifications, and calendar changes remain blocked" in source
    assert "disabled={!officialSaveChecked" in source


def test_ai_reviewer_surfaces_budget_guardrail_without_private_source_details():
    source = _source()

    assert 'api.get("/ai/draft-jobs/usage-policy")' in source
    assert 'data-testid="ai-draft-budget-guardrail"' in source
    assert 'data-testid="ai-draft-budget-policy"' in source
    assert 'data-testid="ai-draft-budget-enforcement"' in source
    assert 'data-testid="ai-draft-budget-jobs"' in source
    assert 'data-testid="ai-draft-budget-tokens"' in source
    assert 'data-testid="ai-draft-budget-source-bytes"' in source
    assert "Draft extraction remains review-required, human-confirmed, and budget-gated for pilot use." in source
