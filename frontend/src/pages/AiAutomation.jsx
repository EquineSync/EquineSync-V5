import AiExtractionFailure, { extractionFailureMessage } from "../components/AiExtractionFailure";
import InventorySourceObservation from "../components/InventorySourceObservation";
import { hasCurrentQuantity, inventoryReviewFields, isObservedInventorySource, inventoryReviewEntries,
  savedInventoryRow, partName, MERGED_PREFIX, SPLIT_PREFIX } from "../lib/aiInventoryReview";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, ClipboardCheck, Edit3, FileSearch, FileUp, PackageCheck, RefreshCw, ShieldCheck, Sparkles, XCircle } from "lucide-react";
import { toast } from "sonner";
import { Link } from "react-router-dom";
import { activeBarn, api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import OfficialRecordsSection from "../components/OfficialRecordsSection";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { useAuth } from "../context/AuthContext";
import AiOriginalSource from "../components/AiOriginalSource";
import CertificateVetName, { asksVetName, isVetNameQuestion } from "../components/CertificateVetName";
import AiHistoricalDraftReview from "../components/AiHistoricalDraftReview";
import AiWorkflowPanel from "../components/AiWorkflowPanel";
import CareHandoffPanel from "../components/CareHandoffPanel";
import BarnWalkCarePanel from "../components/BarnWalkCarePanel";
import CareObservationQueue from "../components/CareObservationQueue";
import { FinancialObservationHandoff } from "../components/FinancialImportObservations";
import AiProviderPersistence, { AiPersistenceDisclosure } from "../components/AiProviderPersistence";
import InboxGmailEntry from "../components/InboxGmailEntry";
import DictationButton from "../components/DictationButton";
import { CAPTURE_ORIGIN } from "../native/dictation";

// G1 A15 (V5F-137): where a draft came from, without the filename or the text.
const provenanceLine = (source) => {
  if (!source) return null;
  const bits = [
    source.filename_extension ? `.${source.filename_extension}` : source.mime_type || null,
    source.byte_size ? `${Math.max(1, Math.round(source.byte_size / 1024))} KB` : null,
    source.sha256 ? `sha256 ${String(source.sha256).slice(0, 12)}…` : null,
    source.uploaded_at ? `uploaded ${fmtDate(source.uploaded_at)}` : null,
  ].filter(Boolean);
  return bits.length ? bits.join(" · ") : null;
};

const SOURCE_TYPES = [
  ["invoice", "Invoice"],
  ["service_invoice", "Service invoice"],
  ["photo_inventory", "Photo-to-inventory"],
  ["care_evidence", "Care photo evidence — observations only"],
  ["ride_data", "Ride data"],
  ["lesson_schedule", "Lesson schedule"],
  ["training_note", "Training note"],
  ["voice_transcript", "Voice-note transcript"],
  ["barn_walk", "Barn walk notes"],
  ["health_observation", "Health observation"],
];

const REVIEW_ACTION_LABEL = {
  approved_no_save: "Accept Draft, No Save",
  rejected: "Rejected",
};

const REVIEW_STATUS_LABEL = {
  pending_review: "Pending review",
  approved_no_save: "Reviewed, not saved",
  rejected: "Rejected",
  official_saved: "Official saved",
};

const STATUS_TONE = {
  draft_ready: "success",
  running: "info",
  extraction_failed: "critical",
  extraction_outcome_unknown: "warning",
  pending_review: "warning",
  approved_no_save: "success",
  rejected: "neutral",
  official_saved: "success",
};

const REVIEW_LANES = [
  "Invoices",
  "Service notes",
  "Ride data",
  "Scheduling notes",
  "Voice transcripts",
  "Photo inventory",
  "Health observations",
];

const REVIEW_CHECKLIST = [
  "Confirm the source belongs to the current barn or user context.",
  "Edit or reject uncertain line items, names, quantities, dates, and prices.",
  "Treat health scores and service suggestions as draft decision support only.",
  "Do not use AI health drafts as diagnosis, treatment, medication, emergency triage, or provider-message instructions.",
  "Use official save only for Founder-approved inventory and work-ticket lanes.",
];

const LANE_STATE_LABELS = { available: "Available", not_configured: "Not configured", not_activated: "Off here", budget_exhausted: "Today's limit used" };
const LANE_EFFECT_LABELS = {
  private_draft_only: "a private draft only", create_reviewed_inventory_records: "new inventory records after your review",
  create_open_work_tickets: "open work tickets after your review (not proof the work was done)",
  unsent_invoice_drafts_only: "unsent invoice drafts only", private_review_only: "a private proposal only",
  form_prefill_only: "a pre-filled form you review and save or send yourself",
  proposal_applied_by_trainer_after_recheck: "a proposed time the lesson's own trainer applies after a full recheck",
};

const OFFICIAL_SAVE_LANES = {
  inventory_supply: {
    label: "Save Official Inventory",
    collectionLabel: "Inventory",
    confirmTitle: "Confirm Inventory Save",
    description: "Creates reviewed inventory, feed, tack, supply, or equipment records.",
  },
  work_task_repair: {
    label: "Save Official Work Ticket",
    collectionLabel: "Work tickets",
    confirmTitle: "Confirm Work Tickets Save",
    description: "Creates reviewed work, task, repair, or barn-operations tickets.",
  },
};

// Mirrors backend core/ai_minor_names.INTAKE_REDACTED: these sources take no file.
const TEXT_ONLY_SOURCE_TYPES = ["barn_walk", "voice_transcript"];

const DESTINATION_BY_SOURCE_TYPE = {
  invoice: "Inventory, expenses, billing, or horse records",
  service_invoice: "Service history, expenses, billing, or horse records",
  photo_inventory: "Inventory or equipment records",
  ride_data: "Ride log, training note, or performance review",
  lesson_schedule: "Lesson calendar or training schedule",
  training_note: "Training plan or horse progress note",
  voice_transcript: "Tasks, notes, invoices, inventory, or schedule drafts",
  barn_walk: "Work tickets, inventory notes, or care observations for a care editor",
  health_observation: "Health log or care follow-up",
};

const defaultPromptFor = (sourceType) => {
  if (sourceType === "invoice" || sourceType === "service_invoice") {
    return "Extract draft vendor/provider, dates, line items, inventory candidates, service-history candidates, and review questions.";
  }
  if (sourceType === "photo_inventory") {
    return "Create draft inventory candidates from visible tack, feed, tools, hay, or barn supplies. Include uncertainty and review questions.";
  }
  if (sourceType === "ride_data") {
    return "Summarize draft ride metrics and training observations. Do not make medical or safety decisions.";
  }
  if (sourceType === "lesson_schedule") {
    return "Create draft lesson or training schedule candidates and conflicts for human review.";
  }
  if (sourceType === "voice_transcript") {
    return "Turn the voice note into draft tasks, inventory notes, lesson notes, invoice notes, or review questions.";
  }
  if (sourceType === "barn_walk") {
    return "List one item per thing from the walk: a work ticket for each fix, an inventory note for each supply, and a care observation for each horse, in my own words.";
  }
  if (sourceType === "health_observation") {
    return "Organize draft health observations and a review-only health score candidate from user-provided details. Do not diagnose, recommend treatment, change medication, triage emergencies, notify participants, or save an official health record.";
  }
  return "Extract draft records, review questions, and blocked actions. Keep all output review-required.";
};

const labelFor = (value) => {
  const pair = SOURCE_TYPES.find(([key]) => key === value);
  return pair ? pair[1] : String(value || "").replace(/_/g, " ");
};

const reviewLabelFor = (value) => REVIEW_STATUS_LABEL[value] || labelFor(value);

const formatConfidence = (value) => {
  if (value === null || value === undefined || value === "") return null;
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return null;
  return numeric <= 1 ? `${Math.round(numeric * 100)}%` : `${Math.round(numeric)}%`;
};

const arrayValue = (value) => Array.isArray(value) ? value.filter(Boolean) : [];

// Review metadata alone is not evidence of a proposed item. Keep meaningful
// zero/false values, source questions and incomplete rows with actual detail.
// The untouched extraction stays available in the raw-result inspector below.
const CANDIDATE_METADATA_FIELDS = new Set([
  "id", "record_type", "review_status", "candidate_status", "source_confidence", "confidence",
  "payment_status_candidate", "priority", "requires_human_confirmation", "draft_only", "review_required",
]);
const hasCandidateContent = (value) => {
  if (value === null || value === undefined) return false;
  if (typeof value === "string") return Boolean(value.trim());
  if (Array.isArray(value)) return value.some(hasCandidateContent);
  if (typeof value === "object") return Object.entries(value).some(
    ([key, entry]) => !CANDIDATE_METADATA_FIELDS.has(key) && hasCandidateContent(entry),
  );
  return typeof value === "boolean" || (typeof value === "number" && Number.isFinite(value));
};
const meaningfulCandidates = (value) => Array.isArray(value) ? value.filter((candidate) => (
  (typeof candidate === "string" || (candidate && typeof candidate === "object" && !Array.isArray(candidate)))
  && hasCandidateContent(candidate)
)) : [];
const draftResultFor = (job) => Object.fromEntries(Object.entries(job.draft_result || {}).map(([key, value]) => [
  key,
  (key.startsWith("draft_") && key.endsWith("_candidates")) || ["draft_tasks", "draft_records"].includes(key)
    ? meaningfulCandidates(value) : value,
]));

// A pending review marker can outlive a failed or unresolved extraction.
// Use the extraction outcome only to describe the current review surface.
const hasUsableReviewOutput = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job.status)
  && job.draft_result && typeof job.draft_result === "object" && !Array.isArray(job.draft_result)
  && Object.keys(job.draft_result).length > 0;

const inventoryCandidatesFor = (job) => meaningfulCandidates(draftResultFor(job).draft_inventory_candidates)
  .filter((candidate) => candidate && typeof candidate === "object");
const isInvoiceSource = (sourceType) => sourceType === "invoice" || sourceType === "service_invoice";
const paymentCandidateObject = (value) => (
  value && typeof value === "object" && !Array.isArray(value) ? value : null
);
// Historic drafts may contain model-authored permission claims. Project only
// review facts here; leave the original private payload in the labeled inspector.
const paymentReviewProjection = (value) => {
  const candidate = paymentCandidateObject(value);
  if (!candidate) return null;
  const status = candidate.candidate_status || candidate.status;
  return {
    candidate_status: typeof status === "string" ? status : "review_required",
    confidence: typeof candidate.confidence === "number" ? candidate.confidence : null,
    basis: Array.isArray(candidate.basis) ? candidate.basis.filter((item) => typeof item === "string")
      : typeof candidate.basis === "string" ? [candidate.basis] : [],
    requires_human_confirmation: true,
    official_payment_status_change_allowed: false,
    invoice_finalization_allowed: false,
    subscription_entitlement_change_allowed: false,
  };
};
const invoicePaymentReviewFor = (job) => {
  const result = draftResultFor(job);
  return paymentReviewProjection(paymentCandidateObject(result.draft_payment_review)
    || result.draft_payment_status_candidate);
};
const isScheduleSource = (sourceType) => sourceType === "lesson_schedule";
const scheduleReviewBoundaryFor = (job) => {
  const boundary = draftResultFor(job).calendar_review_boundary;
  return {
    ...(boundary && typeof boundary === "object" && !Array.isArray(boundary) ? boundary : {}),
    candidate_status: boundary?.candidate_status || "review_required",
    official_calendar_change_allowed: false,
    participant_notification_allowed: false,
    automated_send_allowed: false,
  };
};
const isVoiceSource = (sourceType) => sourceType === "voice_transcript";
const voiceCaptureContextFor = (job) => ({
  hands_free: "Not verified",
  screen_locked_or_multitasking: "Not verified",
  source_quality: draftResultFor(job).voice_capture_context?.source_quality,
});
const voiceReviewBoundaryFor = (job) => {
  const boundary = draftResultFor(job).voice_review_boundary;
  return {
    ...(boundary && typeof boundary === "object" && !Array.isArray(boundary) ? boundary : {}),
    candidate_status: boundary?.candidate_status || "review_required",
    hands_free_capture_supported: false,
    official_work_ticket_save_allowed_after_review: true,
    official_training_note_save_allowed: false,
    participant_notification_allowed: false,
    official_calendar_change_allowed: false,
    official_payment_status_change_allowed: false,
    medical_or_safety_decision_allowed: false,
    automated_send_allowed: false,
  };
};

const healthScoreCandidateFor = (job) => {
  const candidate = draftResultFor(job).draft_health_score_candidate;
  return candidate && typeof candidate === "object" ? candidate : null;
};

const textFromValue = (value) => {
  if (value === null || value === undefined || value === "") return "";
  if (Array.isArray(value)) return value.map(textFromValue).filter((text) => text !== "").join("; ");
  if (typeof value === "object") {
    const primaryText = [
      value.title,
      value.name,
      value.task,
      value.summary,
      value.description,
      value.details,
      value.work_summary,
      value.note,
    ].filter(Boolean).map(textFromValue).join(" - ");
    if (primaryText) return primaryText;
    return Object.entries(value)
      .filter(([, entryValue]) => entryValue !== null && entryValue !== undefined && entryValue !== "" && !(Array.isArray(entryValue) && entryValue.length === 0))
      .map(([key, entryValue]) => `${labelFor(key)}: ${textFromValue(entryValue) || String(entryValue)}`)
      .filter(Boolean)
      .join("; ");
  }
  return String(value);
};

const workCandidatesFor = (job) => {
  const result = draftResultFor(job);
  const candidates = [
    ...arrayValue(result.draft_tasks),
    ...arrayValue(result.draft_work_ticket_candidates),
    ...arrayValue(result.draft_training_note?.follow_up_tasks),
    ...arrayValue(result.draft_records).filter((record) => {
      const type = String(record?.type || record?.category || "").toLowerCase();
      return type.includes("task") || type.includes("repair") || type.includes("work");
    }),
  ];
  return meaningfulCandidates(candidates).map((candidate, index) => {
    if (typeof candidate === "string") {
      return {
        id: `work-${index}`,
        name: candidate,
        title: candidate,
        category: "task",
        details: candidate,
        priority: "standard",
        source_confidence: null,
        review_status: "needs_review",
      };
    }
    return {
      id: candidate?.id || `work-${index}`,
      name: candidate?.name || candidate?.title || candidate?.task || candidate?.summary || `Work item ${index + 1}`,
      title: candidate?.title || candidate?.name || candidate?.task || candidate?.summary || `Work item ${index + 1}`,
      category: candidate?.category || candidate?.type || "task",
      details: candidate?.details || candidate?.description || candidate?.summary || textFromValue(candidate),
      priority: candidate?.priority || "standard",
      due_date: candidate?.due_date || candidate?.date || null,
      assigned_user_id: candidate?.assigned_user_id || null,
      assigned_role: candidate?.assigned_role || null,
      source_confidence: candidate?.source_confidence ?? candidate?.confidence ?? null,
      review_status: candidate?.review_status || "needs_review",
      notes: candidate?.notes || [],
    };
  });
};

const displayListValue = (value, fallback = "Needs review") => {
  const text = textFromValue(value);
  return text || fallback;
};

const sourceLanePreviewFor = (job) => {
  if (!hasUsableReviewOutput(job)) return null;
  const result = draftResultFor(job);
  if (job.source_type === "photo_inventory") {
    return {
      testId: `ai-draft-expanded-photo-inventory-${job.id}`,
      title: "Photo Inventory Draft",
      items: [
        ["Room or area", result.room_or_area],
        ["Storage state", result.visible_storage_state],
        ["Visible categories", result.visible_inventory_categories],
        ["Observed in photo — not total stock", result.visible_count_estimates],
        ["Uncertain or not counted", result.not_counted_or_uncertain],
        ["Reorder or organization cues", result.organization_or_reorder_suggestions],
      ],
    };
  }
  if (isInvoiceSource(job.source_type)) {
    return {
      testId: `ai-draft-expanded-invoice-service-${job.id}`,
      title: "Invoice and Service Draft",
      items: [
        ["Vendor or provider", result.vendor_or_provider],
        ["Document type", result.document_type],
        ["Order or service date", result.order_date],
        ["Inventory candidates", result.draft_inventory_candidates],
        ["Service-history candidates", result.draft_service_history_candidates],
        ["Invoice candidates", result.draft_invoice_candidates],
        ["Expense candidates", result.draft_expense_candidates],
        ["Payment status candidate", paymentReviewProjection(result.draft_payment_status_candidate)],
        ["Payment review", invoicePaymentReviewFor(job)],
        ["Reconciliation questions", result.draft_reconciliation_questions],
      ],
    };
  }
  if (job.source_type === "voice_transcript") {
    return {
      testId: `ai-draft-expanded-voice-capture-${job.id}`,
      title: "Voice Transcript Draft",
      items: [
        ["Capture context", voiceCaptureContextFor(job)],
        ["Action summary", result.voice_action_summary],
        ["Work-ticket candidates", result.draft_work_ticket_candidates],
        ["Inventory candidates", result.draft_inventory_candidates],
        ["Invoice candidates", result.draft_invoice_candidates],
        ["Schedule candidates", result.draft_schedule_candidates],
        ["Training notes", result.draft_training_notes],
        ["Voice boundary", voiceReviewBoundaryFor(job)],
      ],
    };
  }
  if (job.source_type === "ride_data") {
    return {
      testId: `ai-draft-expanded-ride-data-${job.id}`,
      title: "Ride Data Draft",
      items: [
        ["Ride summary", result.draft_ride_summary],
        ["Training candidates", result.draft_training_candidates],
      ],
    };
  }
  if (job.source_type === "lesson_schedule") {
    return {
      testId: `ai-draft-expanded-schedule-${job.id}`,
      title: "Schedule Draft",
      items: [
        ["Schedule candidates", result.draft_schedule_candidates],
        ["Itinerary candidates", result.draft_itinerary_candidates],
        ["Notification preview", result.draft_notification_preview],
        ["Calendar boundary", result.calendar_review_boundary],
      ],
    };
  }
  if (job.source_type === "training_note") {
    return {
      testId: `ai-draft-expanded-training-note-${job.id}`,
      title: "Training Note Draft",
      items: [["Training note", result.draft_training_note]],
    };
  }
  return null;
};

const candidateFieldValue = (candidate, field, fallback = "Needs review") => {
  const value = candidate?.[field];
  if (value === null || value === undefined || value === "") return fallback;
  if (Array.isArray(value)) return value.length ? value.join(", ") : fallback;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
};

// Notes and recovery controls belong to the exact suggestions being reviewed.
// A new output version must not inherit the previous version's private input.
const reviewKeyFor = (job) => `${job.id}:${job.output_version}`;

const saveCandidateKeyFor = (job, lane, index) => `${job.id}:${job.output_version}:${lane}:${index}`;

const structuredSummaryFor = (job) => {
  const result = draftResultFor(job);
  return result.review_summary || "Review required before saving to any workflow.";
};

const metadataRowsFor = (job) => {
  const result = draftResultFor(job);
  return [
    ["Destination", DESTINATION_BY_SOURCE_TYPE[job.source_type] || "Destination workflow review"],
    result.extraction_status ? ["Extraction", labelFor(result.extraction_status)] : null,
    result.fallback_used ? ["Fallback", labelFor(result.fallback_used)] : null,
    arrayValue(result.attempted_methods).length ? ["Methods", arrayValue(result.attempted_methods).map(labelFor).join(", ")] : null,
    formatConfidence(result.confidence) ? ["Confidence", formatConfidence(result.confidence)] : null,
  ].filter(Boolean);
};

const inferMimeType = (file) => {
  if (file.type) return file.type;
  const name = file.name.toLowerCase();
  if (name.endsWith(".pdf")) return "application/pdf";
  if (name.endsWith(".jpg") || name.endsWith(".jpeg")) return "image/jpeg";
  if (name.endsWith(".png")) return "image/png";
  if (name.endsWith(".webp")) return "image/webp";
  if (name.endsWith(".csv")) return "text/csv";
  if (name.endsWith(".json")) return "application/json";
  return "text/plain";
};

const sha256File = async (file) => {
  const bytes = await file.arrayBuffer();
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
};

const formatCount = (value) => Number.isFinite(Number(value)) ? Number(value).toLocaleString() : "Unmetered";

const formatBytes = (value) => {
  const size = Number(value);
  if (!Number.isFinite(size)) return "Unmetered";
  if (size >= 1024 * 1024) return `${Math.round(size / 1024 / 1024)} MB`;
  if (size >= 1024) return `${Math.round(size / 1024)} KB`;
  return `${size} B`;
};

const jsonPreview = (value) => JSON.stringify(value || {}, null, 2);

// A kept review copy with no note, edit, decision or held save has nothing to bring back (FF-05-R006).
const emptyReviewCopy = (saved) => !saved?.reviewNote && !saved?.pendingSave
  && !Object.keys(saved?.candidateEdits || {}).length && !Object.keys(saved?.candidateDisposition || {}).length;

function AiJobRecovery({ job, reviewNote, edits, dispositions, pendingSave, onRestore, onLock, controls }) {
  const value = useMemo(() => ({ reviewNote: reviewNote || "", candidateEdits: edits, candidateDisposition: dispositions, pendingSave: pendingSave || null }), [reviewNote, edits, dispositions, pendingSave]);
  const recovery = useProtectedDraft({
    adapter: "ai_review", recordId: job.id, sourceVersion: job.output_version,
    enabled: Boolean(job.output_version) && job.review_status === "pending_review" && !job.save_reconciliation,
    // FF-05-R006 (#1704): with this, a review taken back to how it opened (an undone split, a cleared decision) is
    // written over the copy kept before, so a reload does not bring the undone parts back.
    value, label: "AI draft review", onRestore, onLock, isEmptyCopy: emptyReviewCopy,
    onSubmit: () => { toast.error("Review this AI draft and use its explicit confirmation before saving official records."); return false; },
  });
  const reviewKey = reviewKeyFor(job);
  useEffect(() => { const current = controls.current; current[reviewKey] = recovery; return () => { delete current[reviewKey]; }; }, [controls, reviewKey, recovery]);
  return <RecoveryStatus recovery={recovery} className="mb-3" />;
}

export default function AiAutomation() {
  const recoveryUser = useAuth()?.user;
  const identity = JSON.stringify([recoveryUser?.id, activeBarn?.get?.() || recoveryUser?.barn_id || recoveryUser?.primary_barn_id, recoveryUser?.role]);
  return <AiWorkspace key={identity} recoveryUser={recoveryUser} />;
}

function AiWorkspace({ recoveryUser }) {
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  const [jobs, setJobs] = useState([]);
  const [sourceAccessLocks, setSourceAccessLocks] = useState({});
  const [workflowRecordRevision, setWorkflowRecordRevision] = useState(0);
  const [historicalDrafts, setHistoricalDrafts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [sourceType, setSourceType] = useState("invoice");
  const [sourceText, setSourceText] = useState("");
  // FF-48-R002: set when on-device dictation filled the box; sent as provenance only.
  const [captureOrigin, setCaptureOrigin] = useState(null);
  useEffect(() => { if (!sourceText) setCaptureOrigin(null); }, [sourceText]);
  const [dictating, setDictating] = useState(false);
  const [prompt, setPrompt] = useState(defaultPromptFor("invoice"));
  const [file, setFile] = useState(null);
  const [attachment, setAttachment] = useState(null);
  const [pendingCreate, setPendingCreate] = useState(null);
  const creatingRequest = useRef(false);
  const [createCheckMessage, setCreateCheckMessage] = useState("");
  const [intakeReset, setIntakeReset] = useState(0);
  const reviewRecovery = useRef({});
  const [creating, setCreating] = useState(false);
  const [reviewingId, setReviewingId] = useState(null);
  const [reviewNotes, setReviewNotes] = useState({});
  const [candidateEdits, setCandidateEdits] = useState({});
  const [quantityAcknowledged, setQuantityAcknowledged] = useState({});
  const [candidateDisposition, setCandidateDisposition] = useState({});
  const [officialSaveConfirm, setOfficialSaveConfirm] = useState(null);
  const [officialSaveChecked, setOfficialSaveChecked] = useState(false);
  const [savingOfficialId, setSavingOfficialId] = useState(null);
  const pendingSaves = useRef({});
  const savingRequests = useRef(new Set());
  const [saveErrors, setSaveErrors] = useState({});
  const [usagePolicy, setUsagePolicy] = useState(null);
  // FF-38-R001: null means the lane registry is off; the page then keeps its
  // static presentation. An array is the server's list of eligible lanes.
  const [laneRegistry, setLaneRegistry] = useState(null);

  const sourceSnapshot = useMemo(() => ({ sourceType, sourceText, prompt, attachment, pendingCreate }), [sourceType, sourceText, prompt, attachment, pendingCreate]);
  const intakeRecovery = useProtectedDraft({
    adapter: "ai_intake", value: sourceSnapshot, resetToken: intakeReset, label: "AI source intake",
    onRestore: (saved) => {
      setSourceType(saved.sourceType || "invoice"); setSourceText(saved.sourceText || "");
      setPrompt(saved.prompt || ""); setAttachment(saved.attachment || null); setFile(null);
      setPendingCreate(saved.pendingCreate || null); setCreateCheckMessage(""); setOfficialSaveChecked(false); setOfficialSaveConfirm(null);
    },
    onLock: () => {
      generation.current += 1; creatingRequest.current = false; setCreating(false);
      setSourceText(""); setPrompt(""); setAttachment(null); setFile(null); setPendingCreate(null); setCreateCheckMessage("");
      setOfficialSaveChecked(false); setOfficialSaveConfirm(null); setJobs([]); setHistoricalDrafts([]); setReviewNotes({}); setCandidateEdits({}); setCandidateDisposition({});
      pendingSaves.current = {}; savingRequests.current.clear(); setSaveErrors({}); setSavingOfficialId(null); setReviewingId(null);
    },
    onSubmit: () => createDraft(),
    onDiscard: () => { setSourceText(""); setFile(null); setAttachment(null); setPendingCreate(null); },
  });

  const loadJobs = useCallback(async () => {
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    setLoading(true);
    setError(null);
    try {
      const [jobsResponse, usageResponse, lanesResponse] = await Promise.all([
        api.get("/ai/draft-jobs?limit=25"),
        api.get("/ai/draft-jobs/usage-policy").catch(() => null),
        api.get("/ai/lanes").catch(() => null),
      ]);
      if (!current()) return;
      const nextJobs = [...(jobsResponse.data.jobs || [])];
      const history = [];
      if (recoveryUser?.id) {
        try {
          let after = null;
          do {
            const discovered = await api.get("/recovery-drafts", { params: { adapter: "ai_review", ...(after ? { after } : {}) } });
            if (!current()) return;
            for (const draft of discovered.data.drafts || []) {
              if (draft.historical === true && draft.read_only === true && draft.unconfirmed === true) history.push(draft);
              if (!draft.record_id || nextJobs.some((item) => item.id === draft.record_id)) continue;
              try { const recoveredJob = await api.get(`/ai/draft-jobs/${draft.record_id}`); const item = recoveredJob.data.job || recoveredJob.data; if (item?.id) nextJobs.push(item); } catch { /* revoked or stale source stays withheld */ }
            }
            after = discovered.data.has_more ? discovered.data.next_after : null;
          } while (after);
        } catch { /* recovery being unavailable does not hide existing server jobs */ }
      }
      if (!current()) return;
      nextJobs.forEach((job) => {
        setOfficialSaveConfirm((confirmation) => confirmation?.jobId === job.id && confirmation.payload?.expected_output_version !== job.output_version ? null : confirmation);
        const pending = pendingSaves.current[job.id];
        if (!pending) return;
        if (job.save_receipt || job.review_status !== "pending_review" || pending.expected_output_version !== job.output_version) {
          delete pendingSaves.current[job.id];
          setOfficialSaveConfirm((current) => current?.jobId === job.id ? null : current);
          setOfficialSaveChecked(false);
          setSaveErrors((current) => ({ ...current, [job.id]: job.save_receipt ? null : "The draft changed. Review its current values before confirming again." }));
        }
      });
      setJobs(nextJobs);
      setHistoricalDrafts(history);
      setUsagePolicy(usageResponse?.data?.usage || null);
      setLaneRegistry(Array.isArray(lanesResponse?.data?.lanes) ? lanesResponse.data.lanes : null);
    } catch (err) {
      if (current()) setError(err?.response?.data?.detail || "Could not load AI draft queue.");
    } finally {
      if (current()) setLoading(false);
    }
  }, [recoveryUser?.id]);

  useEffect(() => { loadJobs(); }, [loadJobs]);

  const stats = useMemo(() => ({
    pending: jobs.filter((job) => job.review_status === "pending_review" && hasUsableReviewOutput(job)).length,
    reviewed: jobs.filter((job) => job.review_status === "approved_no_save").length,
    rejected: jobs.filter((job) => job.review_status === "rejected").length,
    failed: jobs.filter((job) => job.status === "extraction_failed").length,
  }), [jobs]);

  const onSourceTypeChange = (nextType) => {
    setSourceType(nextType);
    setPrompt(defaultPromptFor(nextType));
    // Barn walk notes and voice transcripts are typed or dictated text only, so young riders' names can be
    // withheld before anything is kept: a file chosen earlier is dropped, never uploaded.
    if (TEXT_ONLY_SOURCE_TYPES.includes(nextType)) { setFile(null); setAttachment(null); }
  };

  // FF-38-R013: an enforced, fully used job allowance is a known refusal.
  // Token and volume limits depend on the request, so the server decides those.
  // A policy read before the daily (UTC) reset is stale; let the server decide.
  const jobBudgetSpent = Boolean(usagePolicy?.enforcement_enabled && usagePolicy?.daily_job_limit && usagePolicy?.remaining_jobs === 0
    && usagePolicy?.date === new Date().toISOString().slice(0, 10));
  const laneById = laneRegistry ? Object.fromEntries(laneRegistry.map((lane) => [lane.id, lane])) : null;
  const draftLane = laneById?.draft_extraction || null;
  const draftLaneBlocked = Boolean(laneById && (!draftLane || draftLane.state !== "available"));
  // Barn walk notes (B2) are offered only while the registry lists them: the switch decides.
  const offeredSourceTypes = laneById ? SOURCE_TYPES.filter(([key]) => draftLane?.source_types?.includes(key)) : SOURCE_TYPES.filter(([key]) => key !== "barn_walk");
  const barnWalkOffered = Boolean(draftLane?.source_types?.includes("barn_walk"));
  const saveLaneOffered = (lane) => !laneById || Boolean(laneById[lane]);
  const createDraft = async () => {
    if (dictating) {
      setCreateCheckMessage("Stop or cancel dictation first, then check the words in the box.");
      return;
    }
    if (creatingRequest.current) return false;
    if (pendingCreate) return checkExtraction();
    if (attachment && !file && attachment.status !== "confirmed") { toast.error("Reattach the file before creating this extraction; its bytes were not saved with the private draft."); return false; }
    if (!file && !sourceText.trim() && !attachment?.source_id) {
      toast.error("Add a file or source text first.");
      return false;
    }
    creatingRequest.current = true;
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    setCreating(true); setCreateCheckMessage("");
    let jobAttempted = false;
    let acknowledged = false;
    try {
      await intakeRecovery.preserve(sourceSnapshot);
      if (!current()) return false;
      let sourceId = attachment?.status === "confirmed" ? attachment.source_id : null;
      let currentAttachment = attachment;
      if (file) {
        const mimeType = inferMimeType(file);
        const intent = await api.post("/ai/draft-jobs/upload-intents", {
          source_type: sourceType,
          filename: file.name,
          mime_type: mimeType,
          byte_size: file.size,
          prompt_hint: prompt,
        });
        if (!current()) return false;
        currentAttachment = { name: file.name, size: file.size, type: mimeType, source_id: intent.data.source.id, status: "uploading" };
        setAttachment(currentAttachment);
        await intakeRecovery.update({ ...sourceSnapshot, attachment: currentAttachment }).catch(() => {});
        if (!current()) return false;
        await fetch(intent.data.upload.url, {
          method: "PUT",
          headers: intent.data.upload.headers || { "Content-Type": mimeType },
          body: file,
        }).then((response) => {
          if (!response.ok) throw new Error(`Private upload failed with ${response.status}`);
        });
        if (!current()) return false;
        sourceId = intent.data.source.id;
        const digest = await sha256File(file);
        if (!current()) return false;
        await api.post(`/ai/draft-jobs/upload-intents/${sourceId}/confirm`, {
          source_id: sourceId,
          sha256: digest,
          byte_size: file.size,
        });
        if (!current()) return false;
        currentAttachment = { ...currentAttachment, sha256: digest, status: "confirmed" };
        setAttachment(currentAttachment);
      }

      const pending = { state: "unknown", source_id: sourceId, started_at: new Date().toISOString(),
        request_id: globalThis.crypto?.randomUUID?.() || `extract-${Date.now()}-${Math.random().toString(36).slice(2)}` };
      setPendingCreate(pending);
      await intakeRecovery.preserve({ ...sourceSnapshot, attachment: currentAttachment, pendingCreate: pending });
      if (!current()) return false;
      jobAttempted = true;
      const created = await api.post("/ai/draft-jobs", {
        idempotency_key: pending.request_id,
        source_type: sourceType,
        requested_output: "draft_extraction",
        prompt,
        ...(sourceId ? { source_id: sourceId } : { source_text: sourceText }),
        ...(captureOrigin && !sourceId && sourceType === "voice_transcript" ? { capture_origin: captureOrigin } : {}),
      });
      if (!current()) return false;
      if (!["draft_ready", "draft_needs_manual_review"].includes(created.data?.job?.status)) {
        setCreateCheckMessage("This request is recorded. Check its receipt to reconcile the result; no additional extraction will be requested.");
        return false;
      }
      acknowledged = true;
      await intakeRecovery.complete();
      if (!current()) return false;
      toast.success("Draft extraction created for review");
      setFile(null); setAttachment(null); setPendingCreate(null);
      setSourceText(""); setIntakeReset((value) => value + 1);
      await loadJobs();
      return true;
    } catch (err) {
      if (!current()) return false;
      // A conflict can name a durable command. Image admission also cannot prove
      // no concurrent same-key winner merely from an absent receipt read.
      const detail = err?.response?.data?.detail;
      const heldImageAdmission = jobAttempted && [400, 429].includes(err?.response?.status)
        && detail?.code === "image_admission_requires_reconciliation";
      // A server that says it called no provider is a definite refusal at any status.
      const definiteRefusal = detail?.provider_called === false && !heldImageAdmission;
      if (!jobAttempted || definiteRefusal || ([400, 401, 403, 404, 422, 429].includes(err?.response?.status) && !heldImageAdmission)) setPendingCreate(null);
      if (heldImageAdmission) setCreateCheckMessage(detail.message);
      toast.error(acknowledged ? "The extraction was created. Refresh the review list; do not create it again." : (typeof detail === "string" ? detail : detail?.message) || err?.message || "Could not create draft extraction.");
      return acknowledged;
    } finally {
      if (current()) { setCreating(false); creatingRequest.current = false; }
    }
  };

  const checkExtraction = async () => {
    if (creatingRequest.current) return false;
    if (!pendingCreate?.request_id) {
      setCreateCheckMessage("This older request has no receipt identifier. Keep its source and reconcile the review list before requesting another extraction.");
      return false;
    }
    creatingRequest.current = true; setCreating(true); setCreateCheckMessage("");
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    try {
      // Read only. A missing/running receipt never sends the source again or
      // authorizes paid extraction, official save, or a notification.
      const { data } = await api.get(`/ai/draft-jobs/create-receipts/${encodeURIComponent(pendingCreate.request_id)}`);
      if (!current()) return false;
      const found = data?.job;
      if (found?.id && found.status === "extraction_outcome_unknown") {
        setCreateCheckMessage("The provider may have accepted this request, but its outcome is unknown. Your source and original request remain held. Checking this receipt does not request another extraction.");
        return false;
      }
      if (!found?.id || !["draft_ready", "draft_needs_manual_review", "extraction_failed"].includes(found.status)) {
        setCreateCheckMessage("The request is recorded, but its final result is not available. Keep this source and check again; no new extraction was requested.");
        return false;
      }
      if (found.status === "extraction_failed") {
        // Retain source on failure; a new paid request still requires the user
        // to choose Create explicitly after seeing this recorded outcome.
        await intakeRecovery.preserve({ ...sourceSnapshot, pendingCreate: null });
        if (!current()) return false;
        setPendingCreate(null);
        setCreateCheckMessage(`${extractionFailureMessage(found)} Your source is retained. Creating another extraction is a new request and may use additional AI allowance.`);
      } else {
        await intakeRecovery.complete();
        if (!current()) return false;
        setFile(null); setAttachment(null); setPendingCreate(null); setSourceText(""); setIntakeReset((value) => value + 1);
        toast.success("The existing extraction is available for review. No new extraction was requested.");
      }
      await loadJobs();
      return found.status !== "extraction_failed";
    } catch (err) {
      if (!current()) return false;
      setCreateCheckMessage(err?.response?.status === 404
        ? "No receipt is available yet. The original request may still arrive; your source remains held. No new extraction was requested."
        : "The extraction receipt could not be checked. Your source remains held. Try checking again when access is available.");
      return false;
    } finally { if (current()) { creatingRequest.current = false; setCreating(false); } }
  };

  const reviewDraft = async (job, action) => {
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    if (!job.output_version || pendingSaves.current[job.id]) {
      toast.error("Refresh and review the current draft before changing its review status.");
      return;
    }
    setReviewingId(job.id);
    try {
      await api.post(`/ai/draft-jobs/${job.id}/review`, {
        action,
        note: reviewNotes[reviewKeyFor(job)] || null,
        expected_output_version: job.output_version,
      });
      if (!current()) return;
      await reviewRecovery.current[reviewKeyFor(job)]?.complete();
      if (!current()) return;
      toast.success(action === "rejected" ? "Draft rejected" : "Draft marked reviewed without saving");
      await loadJobs();
    } catch (err) {
      if (!current()) return;
      const detail = err?.response?.data?.detail;
      toast.error((typeof detail === "string" ? detail : detail?.message) || "Could not update draft review.");
      if (err?.response?.status === 409) await loadJobs();
    } finally {
      if (current()) setReviewingId(null);
    }
  };

  const buildOfficialSaveItems = (job, lane) => {
    if (lane === "inventory_supply") {
      return inventoryRowsFor(job).map((row) => {
        const disposition = candidateDisposition[row.key];
        const edits = candidateEdits[row.key] || {};
        const display = inventoryReviewFields(job.source_type, row.candidate, edits, retainedProposalOnly(job));
        if (!savedInventoryRow(row, disposition)) return null;
        return {
          name: candidateFieldValue(display, "item_name", ""),
          category: candidateFieldValue(display, "category", "uncategorized"),
          quantity: display.quantity === null || display.quantity === undefined || String(display.quantity).trim() === "" ? null : Number(display.quantity),
          unit: display.unit || null,
          storage_location: display.storage_location || null,
          horse_or_barn_assignment: display.horse_or_barn_assignment || null,
          source_confidence: display.source_confidence ?? display.confidence ?? null,
          review_status: Object.keys(edits).length || display.review_status === "corrected" ? "corrected" : "reviewed",
          notes: arrayValue(display.notes),
          // FF-05-R007: the server keeps a current quantity from a receipt, photo or walk only when this is true.
          ...(isObservedInventorySource(job.source_type) ? { current_quantity_verified: Boolean(quantityAcknowledged[row.key]) } : {}),
        };
      }).filter(Boolean);
    }
    return workCandidatesFor(job).map((candidate, index) => {
      const disposition = candidateDisposition[saveCandidateKeyFor(job, lane, index)];
      if (disposition === "rejected" || disposition === "duplicate") return null;
      return {
        name: candidate.name || candidate.title || `Work item ${index + 1}`,
        title: candidate.title || candidate.name || `Work item ${index + 1}`,
        category: candidate.category || "task",
        details: candidate.details || candidate.name || candidate.title || `Work item ${index + 1}`,
        priority: ["critical", "standard", "informational"].includes(candidate.priority) ? candidate.priority : "standard",
        due_date: candidate.due_date || null,
        assigned_user_id: candidate.assigned_user_id || null,
        assigned_role: candidate.assigned_role || null,
        source_confidence: candidate.source_confidence ?? null,
        review_status: disposition === "locally_reviewed" ? "reviewed" : (candidate.review_status === "corrected" ? "corrected" : "reviewed"),
        notes: arrayValue(candidate.notes),
      };
    }).filter(Boolean);
  };

  const openOfficialSaveConfirm = (job, lane) => {
    if (!job.output_version) {
      toast.error("Refresh the draft before reviewing and saving it.");
      return;
    }
    if (!pendingSaves.current[job.id] && lane === "inventory_supply" && isObservedInventorySource(job.source_type)
      && inventoryRowsFor(job).some((row) => {
        const key = row.key;
        if (!savedInventoryRow(row, candidateDisposition[key])) return false;
        const fields = inventoryReviewFields(job.source_type, row.candidate, candidateEdits[key]);
        return hasCurrentQuantity(fields.quantity) && !quantityAcknowledged[key];
      })) {
      toast.error("Verify each entered current quantity before confirming. Leave unknown stock blank.");
      return;
    }
    if (!pendingSaves.current[job.id] && lane === "inventory_supply") {
      // Split parts saved under one name would be skipped as duplicates of each other.
      const seen = new Set();
      const clash = inventoryRowsFor(job).filter((row) => row.splitPart && savedInventoryRow(row, candidateDisposition[row.key]))
        .some((row) => {
          const fields = inventoryReviewFields(job.source_type, row.candidate, candidateEdits[row.key]);
          const name = `${row.sourceIndex}|${String(fields.item_name || "").trim().toLowerCase()}|${fields.category || ""}|${fields.storage_location || ""}`;
          if (seen.has(name)) return true;
          seen.add(name);
          return false;
        });
      if (clash) {
        toast.error("Give each split part its own name before saving, or they will be saved as one item.");
        return;
      }
    }
    const payload = pendingSaves.current[job.id] || {
      lane,
      items: buildOfficialSaveItems(job, lane),
      reviewer_note: reviewNotes[reviewKeyFor(job)] || `Confirmed ${OFFICIAL_SAVE_LANES[lane].collectionLabel} save from AI draft review.`,
      expected_output_version: job.output_version,
      idempotency_key: globalThis.crypto?.randomUUID?.() || `save-${Date.now()}-${Math.random().toString(36).slice(2)}`,
    };
    if (!payload.items.length) {
      toast.error("No reviewed items are available for official save.");
      return;
    }
    if (payload.items.some((item) => !String(item.name || "").trim() || (item.quantity != null && (!Number.isFinite(item.quantity) || item.quantity < 0)))) {
      toast.error("Review each item name and quantity before saving. Leave an unknown quantity blank.");
      return;
    }
    setOfficialSaveConfirm({ jobId: job.id, lane: payload.lane, payload });
    setOfficialSaveChecked(false);
  };

  const cancelOfficialSaveConfirm = () => {
    setOfficialSaveConfirm(null);
    setOfficialSaveChecked(false);
  };

  const officialSaveDraft = async (job, lane) => {
    const attempt = generation.current;
    const current = () => attempt === generation.current;
    const payload = officialSaveConfirm?.payload;
    if (!officialSaveChecked || officialSaveConfirm?.jobId !== job.id || !payload || savingRequests.current.has(job.id)) return;
    if (payload.expected_output_version !== job.output_version) {
      delete pendingSaves.current[job.id];
      cancelOfficialSaveConfirm();
      toast.error("This draft changed. Review it again before saving.");
      return;
    }
    const hadPendingSave = Boolean(pendingSaves.current[job.id]);
    let saveStarted = false;
    savingRequests.current.add(job.id);
    pendingSaves.current[job.id] = payload;
    setSavingOfficialId(`${job.id}:${lane}`);
    setSaveErrors((current) => ({ ...current, [job.id]: null }));
    try {
      const existing = reviewRecovery.current[reviewKeyFor(job)];
      const prefix = `${job.id}:${job.output_version}:`;
      if (!existing) throw new Error("Private recovery is not ready. The official save has not been submitted.");
      await existing.preserve({ reviewNote: reviewNotes[reviewKeyFor(job)] || "", candidateEdits: Object.fromEntries(Object.entries(candidateEdits).filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key.slice(prefix.length), value])), candidateDisposition: Object.fromEntries(Object.entries(candidateDisposition).filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key.slice(prefix.length), value])), pendingSave: payload });
      if (!current()) return;
      saveStarted = true;
      await api.post(`/ai/draft-jobs/${job.id}/official-save`, payload);
      if (!current()) return;
      await existing?.complete();
      if (!current()) return;
      delete pendingSaves.current[job.id];
      toast.success(`${OFFICIAL_SAVE_LANES[lane].collectionLabel} saved after human confirmation`);
      cancelOfficialSaveConfirm();
      await loadJobs();
    } catch (err) {
      if (!current()) return;
      if (!saveStarted && !hadPendingSave) {
        delete pendingSaves.current[job.id]; cancelOfficialSaveConfirm();
        setSaveErrors((current) => ({ ...current, [job.id]: `The official save was not submitted. ${err?.message || "Private recovery needs attention."}` }));
        return;
      }
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      const message = typeof detail === "string" ? detail : detail?.message;
      if (status >= 400 && status < 500) {
        delete pendingSaves.current[job.id];
        cancelOfficialSaveConfirm();
        setSaveErrors((current) => ({ ...current, [job.id]: message || "The save was refused. Refresh and review the current draft before trying again." }));
        if (status === 409) await loadJobs();
      } else {
        setSaveErrors((current) => ({ ...current, [job.id]: "The save could not be confirmed. Retry this same request to recover its result safely; do not create another draft." }));
      }
    } finally {
      if (current()) { savingRequests.current.delete(job.id); setSavingOfficialId(null); }
    }
  };

  // Review rows: one per candidate, or per part of a split one (FF-05-R006).
  const inventoryRowsFor = (job) => inventoryReviewEntries(inventoryCandidatesFor(job),
    (suffix) => candidateDisposition[`${job.id}:${job.output_version}:${suffix}`])
    .map((row) => ({ ...row, key: `${job.id}:${job.output_version}:${row.suffix}` }));

  const updateCandidateEdit = (job, key, field, value) => {
    if (pendingSaves.current[job.id]) return;
    if (officialSaveConfirm?.jobId === job.id) cancelOfficialSaveConfirm();
    setCandidateDisposition((current) => {
      if (current[key] !== "locally_reviewed") return current;
      const next = { ...current };
      delete next[key];
      return next;
    });
    setCandidateEdits((current) => ({
      ...current,
      [key]: {
        ...(current[key] || {}),
        [field]: value,
      },
    }));
  };

  const markCandidateDisposition = (job, key, disposition) => {
    if (pendingSaves.current[job.id]) return;
    if (officialSaveConfirm?.jobId === job.id) cancelOfficialSaveConfirm();
    setCandidateDisposition((current) => ({
      ...current,
      [key]: disposition,
    }));
  };

  // Split a candidate into two parts that start from what was already edited
  // on it, each with its own name and an unknown count. A candidate that
  // others were merged into must have those merges undone first.
  const splitCandidate = (job, row) => {
    if (pendingSaves.current[job.id]) return;
    if (officialSaveConfirm?.jobId === job.id) cancelOfficialSaveConfirm();
    const parent = candidateEdits[row.key] || {};
    const name = parent.item_name || row.candidate.item_name || row.candidate.name;
    setCandidateEdits((current) => ({
      ...current,
      [`${row.key}.1`]: { ...parent, item_name: partName(name, 1), quantity: "" },
      [`${row.key}.2`]: { ...parent, item_name: partName(name, 2), quantity: "" },
    }));
    setCandidateDisposition((current) => ({ ...current, [row.key]: `${SPLIT_PREFIX}2` }));
  };

  // Undo a split: the parts' own edits and decisions go with them.
  const undoSplit = (job, row) => {
    if (pendingSaves.current[job.id]) return;
    if (officialSaveConfirm?.jobId === job.id) cancelOfficialSaveConfirm();
    const prefix = `${job.id}:${job.output_version}:`;
    const parentKey = `${prefix}${row.sourceIndex}`;
    const partPrefix = `${parentKey}.`;
    const keep = (entries) => Object.fromEntries(Object.entries(entries).filter(([key]) => !key.startsWith(partPrefix)));
    setCandidateEdits((current) => keep(current));
    setQuantityAcknowledged((current) => keep(current));
    setCandidateDisposition((current) => {
      const next = keep(current);
      delete next[parentKey];
      // Anything merged into a part that no longer exists is unmerged.
      return Object.fromEntries(Object.entries(next).filter(([, value]) =>
        !(typeof value === "string" && value.startsWith(`${MERGED_PREFIX}${row.sourceIndex}.`))));
    });
  };

  const clearDisposition = (job, key) => {
    if (pendingSaves.current[job.id]) return;
    if (officialSaveConfirm?.jobId === job.id) cancelOfficialSaveConfirm();
    setCandidateDisposition((current) => {
      const next = { ...current };
      delete next[key];
      return next;
    });
  };

  const retainedProposalOnly = (job) => job.review_status !== "pending_review" || Boolean(job.save_reconciliation);
  const reviewLocked = (job) => job.review_status !== "pending_review" || Boolean(job.save_reconciliation) || Boolean(pendingSaves.current[job.id]) || reviewingId === job.id;

  return (
    <div data-testid="ai-draft-review-page">
      <PageHeader
        eyebrow="AI & Automation"
        title="AI Assistant"
        subtitle="Upload invoices, feed-room and tack-room photos, ride data, schedules, training notes, or voice transcripts. Each extraction is a review-first automation item that must be reviewed before anything is approved and before any official record is saved."
        action={
          <button onClick={loadJobs} className="btn-secondary inline-flex items-center gap-2" data-testid="ai-draft-refresh">
            <RefreshCw className="w-4 h-4" /> Refresh
          </button>
        }
      />
      <InboxGmailEntry />

      {barnWalkOffered && <CareObservationQueue />}
      <AiWorkflowPanel enabled={Boolean(recoveryUser?.id)} barnWalk={barnWalkOffered} onRecordsChanged={() => { setWorkflowRecordRevision((value) => value + 1); loadJobs(); }} />

      <Card hover={false} className="mb-6 border-equine-icy/30 bg-equine-icy/5">
        <div className="flex items-start gap-3">
          <ShieldCheck className="w-5 h-5 text-equine-lilac mt-0.5 flex-shrink-0" />
          <div>
            <div className="text-equine-ink font-display text-2xl mb-1">Draft-Only Guardrail</div>
            <div className="text-sm text-equine-inkMuted leading-relaxed">
              This lane can extract and summarize. It cannot diagnose, charge, message, alter access, or write official horse, inventory, billing, schedule, or service records.
            </div>
          </div>
        </div>
      </Card>

      {usagePolicy && (
        <Card hover={false} className="mb-6 border-equine-hairline bg-equine-surface/75" data-testid="ai-draft-budget-guardrail">
          <div className="flex items-start gap-3">
            <ShieldCheck className="w-5 h-5 text-equine-sage mt-0.5 flex-shrink-0" />
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-start justify-between gap-3 mb-3">
                <div>
                  <div className="label-eyebrow-muted mb-1">AI Budget Guardrail</div>
                  <div className="text-sm text-equine-inkMuted leading-relaxed" data-testid="ai-draft-budget-policy">
                    Draft extraction remains review-required, human-confirmed, and budget-gated for pilot use.
                  </div>
                </div>
                <StatusPill tone={usagePolicy.enforcement_enabled ? "success" : "warning"} data-testid="ai-draft-budget-enforcement">
                  {usagePolicy.enforcement_enabled ? "Enforced" : "Monitor only"}
                </StatusPill>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="rounded-lg border border-equine-hairline p-3" data-testid="ai-draft-budget-jobs">
                  <div className="label-eyebrow-muted mb-1">Jobs Today</div>
                  <div className="text-equine-ink font-semibold">{formatCount(usagePolicy.draft_jobs_created)} / {formatCount(usagePolicy.daily_job_limit)}</div>
                  <div className="text-sm text-equine-inkMuted">Remaining {formatCount(usagePolicy.remaining_jobs)}</div>
                </div>
                <div className="rounded-lg border border-equine-hairline p-3" data-testid="ai-draft-budget-tokens">
                  <div className="label-eyebrow-muted mb-1">Estimated Tokens</div>
                  <div className="text-equine-ink font-semibold">{formatCount(usagePolicy.estimated_tokens_used)} / {formatCount(usagePolicy.daily_estimated_token_limit)}</div>
                  <div className="text-sm text-equine-inkMuted">Remaining {formatCount(usagePolicy.remaining_estimated_tokens)}</div>
                </div>
                <div className="rounded-lg border border-equine-hairline p-3" data-testid="ai-draft-budget-source-bytes">
                  <div className="label-eyebrow-muted mb-1">Source Volume</div>
                  <div className="text-equine-ink font-semibold">{formatBytes(usagePolicy.source_bytes_processed)} / {formatBytes(usagePolicy.daily_source_byte_limit)}</div>
                  <div className="text-sm text-equine-inkMuted">Remaining {formatBytes(usagePolicy.remaining_source_bytes)}</div>
                </div>
              </div>
            </div>
          </div>
        </Card>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-[1.1fr_0.9fr] gap-5 mb-6">
        <Card hover={false}>
          <div className="flex items-start gap-3">
            <FileSearch className="w-5 h-5 text-equine-icyLight mt-0.5 flex-shrink-0" />
            <div className="min-w-0">
              <div className="label-eyebrow-muted mb-3">{laneRegistry ? "Your AI Lanes" : "Pilot Review Lanes"}</div>
              {laneRegistry ? (
                <ul className="space-y-2" data-testid="ai-lane-registry">
                  {laneRegistry.map((lane) => (
                    <li key={lane.id} data-testid={`ai-lane-${lane.id}`} className="text-sm text-equine-inkMuted">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-equine-ink font-semibold">{lane.label}</span>
                        <StatusPill tone={lane.state === "available" ? "success" : "warning"} data-testid={`ai-lane-state-${lane.id}`}>
                          {LANE_STATE_LABELS[lane.state] || "Unavailable"}
                        </StatusPill>
                      </div>
                      <div>{lane.task} Effect: {LANE_EFFECT_LABELS[lane.effect] || lane.effect}. Reviewer: {lane.reviewer}.</div>
                      {lane.reason && <div data-testid={`ai-lane-reason-${lane.id}`}>{lane.reason}{lane.manual_path ? <> <Link to={lane.manual_path}>Manual Path</Link></> : null}</div>}
                    </li>
                  ))}
                </ul>
              ) : (
              <div className="flex flex-wrap gap-2">
                {REVIEW_LANES.map((lane) => (
                  <StatusPill
                    key={lane}
                    tone="neutral"
                    data-testid={`ai-draft-review-lane-${lane.toLowerCase().replace(/[^a-z]+/g, "-")}`}
                  >
                    {lane}
                  </StatusPill>
                ))}
              </div>
              )}
            </div>
          </div>
        </Card>
        <Card hover={false}>
          <div className="flex items-start gap-3">
            <ClipboardCheck className="w-5 h-5 text-equine-sage mt-0.5 flex-shrink-0" />
            <div>
              <div className="label-eyebrow-muted mb-3">Reviewer Checklist</div>
              <ul className="space-y-1.5 text-sm text-equine-inkMuted leading-relaxed" data-testid="ai-draft-review-checklist">
                {REVIEW_CHECKLIST.map((item) => (
                  <li key={item} data-testid={`ai-draft-review-check-${item.toLowerCase().replace(/[^a-z]+/g, "-").replace(/-$/, "")}`}>
                    {item}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </Card>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
        <div className="rounded-lg border border-equine-hairline bg-equine-surface/70 p-4" data-testid="ai-draft-stat-pending">
          <div className="label-eyebrow-muted mb-2">Pending Review</div>
          <div className="font-display text-4xl text-equine-ink leading-none">{stats.pending}</div>
        </div>
        <div className="rounded-lg border border-equine-hairline bg-equine-surface/70 p-4" data-testid="ai-draft-stat-reviewed">
          <div className="label-eyebrow-muted mb-2">Reviewed</div>
          <div className="font-display text-4xl text-equine-ink leading-none">{stats.reviewed}</div>
        </div>
        <div className="rounded-lg border border-equine-hairline bg-equine-surface/70 p-4" data-testid="ai-draft-stat-rejected">
          <div className="label-eyebrow-muted mb-2">Rejected</div>
          <div className="font-display text-4xl text-equine-ink leading-none">{stats.rejected}</div>
        </div>
        <div className="rounded-lg border border-equine-hairline bg-equine-surface/70 p-4" data-testid="ai-draft-stat-failed">
          <div className="label-eyebrow-muted mb-2">Failed</div>
          <div className="font-display text-4xl text-equine-ink leading-none">{stats.failed}</div>
        </div>
      </div>

      <Card hover={false} className="mb-7" data-testid="ai-draft-create-card">
        <RecoveryStatus recovery={intakeRecovery} className="mb-3" />
        {pendingCreate && <div role="alert" className="mb-3 text-sm text-equine-clay">The previous extraction request has an unknown outcome. Check its receipt before requesting another extraction.</div>}
        {createCheckMessage && <p role="status" className="mb-3 text-sm">{createCheckMessage}</p>}
        {attachment && !file && attachment.status !== "confirmed" && <div role="status" className="mb-3 text-sm">Reattach {attachment.name || "the file"}; its bytes are not preserved in this private draft.</div>}
        <div className="grid grid-cols-1 xl:grid-cols-[0.95fr_1.35fr] gap-5">
          <div>
            <div className="font-display text-2xl text-equine-ink mb-2">Create Review Draft</div>
            <p className="text-[15px] text-equine-inkMuted leading-relaxed mb-4">
              Generate drafts from private PDFs and photos, or paste text from ride data, scheduling notes, or voice transcripts.
            </p>
            <AiPersistenceDisclosure />
            <label className="block text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-2">Source type</label>
            <select
              className="w-full rounded-lg border border-equine-hairline bg-equine-surface px-3 py-2.5 text-[15px] text-equine-ink"
              data-testid="ai-draft-source-type"
              disabled={creating || Boolean(pendingCreate)}
              onChange={(event) => onSourceTypeChange(event.target.value)}
              value={sourceType}
            >
              {offeredSourceTypes.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </div>

          <div className="space-y-4">
            <div>
              <label className="block text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-2">Prompt</label>
              <textarea
                className="w-full min-h-[84px] rounded-lg border border-equine-hairline bg-equine-surface px-3 py-2.5 text-[15px] text-equine-ink"
                data-testid="ai-draft-prompt"
                disabled={creating || Boolean(pendingCreate)}
                onChange={(event) => setPrompt(event.target.value)}
                value={prompt}
              />
            </div>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {!TEXT_ONLY_SOURCE_TYPES.includes(sourceType) && <div>
                <label className="block text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-2">Private file source</label>
                <input
                  className="block w-full text-sm text-equine-ink"
                  data-testid="ai-draft-file"
                  disabled={creating || Boolean(pendingCreate)}
                  onChange={(event) => { const selected = event.target.files?.[0] || null; setFile(selected); setAttachment(selected ? { name: selected.name, size: selected.size, type: inferMimeType(selected), status: "selected" } : null); }}
                  type="file"
                />
                {file && <div className="mt-2 text-sm text-equine-inkMuted">{file.name} · {Math.round(file.size / 1024)} KB</div>}
              </div>}
              <div>
                <label className="block text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-2">Inline source text</label>
                <textarea
                  className="w-full min-h-[110px] rounded-lg border border-equine-hairline bg-equine-surface px-3 py-2.5 text-[15px] text-equine-ink placeholder:text-equine-inkMuted"
                  data-testid="ai-draft-source-text"
                  disabled={creating || Boolean(pendingCreate)}
                  onChange={(event) => setSourceText(event.target.value)}
                  placeholder="Paste a voice-note transcript, ride summary, lesson schedule, or short invoice text."
                  value={sourceText}
                />
                {(sourceType === "voice_transcript" || sourceType === "barn_walk") && (
                  <DictationButton
                    disabled={creating || Boolean(pendingCreate)}
                    onActiveChange={setDictating}
                    onText={(text) => { setSourceText((now) => (now.trim() ? `${now.trim()} ${text}` : text)); setCaptureOrigin(CAPTURE_ORIGIN); }}
                  />
                )}
                {TEXT_ONLY_SOURCE_TYPES.includes(sourceType) && (
                  <p className="mt-1 text-sm text-equine-inkMuted" data-testid="ai-draft-name-hint">Young riders' names are withheld from this text. If this draft is restored later, they show as “the rider”.</p>
                )}
              </div>
            </div>
            <button
              className="btn-primary inline-flex items-center gap-2 disabled:opacity-50"
              data-testid="ai-draft-create"
              disabled={creating || (!pendingCreate && (jobBudgetSpent || draftLaneBlocked))}
              onClick={createDraft}
              type="button"
            >
              <FileUp className="w-4 h-4" /> {creating ? (pendingCreate ? "Checking Extraction..." : "Creating Draft...") : pendingCreate ? "Check Extraction" : "Create Draft Extraction"}
            </button>
            {!pendingCreate && jobBudgetSpent && (
              <p className="text-sm text-equine-inkMuted mt-2" data-testid="ai-draft-budget-spent">
                Today's AI draft limit is used. Nothing more is sent to the AI provider today; enter verified details manually in the usual record screen.
              </p>
            )}
          </div>
        </div>
      </Card>

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading draft queue...</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Draft queue unavailable</div>
            <div className="text-sm text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : jobs.length === 0 ? (
        <Empty>
          <Sparkles strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ink mb-1">No AI draft extractions yet</div>
          <div className="text-sm text-equine-inkMuted">Create the first draft from a file or source text. Drafts stay review-required and do not save official records.</div>
        </Empty>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-5">
          {jobs.map((job) => (
            <Card key={job.id} hover={false} data-testid={`ai-draft-job-${job.id}`}>
              {historicalDrafts.filter((draft) => draft.record_id === job.id).map((draft) =>
                <AiHistoricalDraftReview key={`${draft.draft_id}:${draft.current_source_version}`} draft={draft} />)}
              <AiJobRecovery job={job} controls={reviewRecovery} reviewNote={reviewNotes[reviewKeyFor(job)]}
                edits={Object.fromEntries(Object.entries(candidateEdits).filter(([key]) => key.startsWith(`${job.id}:${job.output_version}:`)).map(([key, value]) => [key.slice(`${job.id}:${job.output_version}:`.length), value]))}
                dispositions={Object.fromEntries(Object.entries(candidateDisposition).filter(([key]) => key.startsWith(`${job.id}:${job.output_version}:`)).map(([key, value]) => [key.slice(`${job.id}:${job.output_version}:`.length), value]))}
                pendingSave={pendingSaves.current[job.id]}
                onRestore={(saved) => {
                  setQuantityAcknowledged((old) => Object.fromEntries(Object.entries(old).filter(([key]) => !key.startsWith(`${job.id}:${job.output_version}:`))));
                  setOfficialSaveChecked(false); setOfficialSaveConfirm(null);
                  setReviewNotes((old) => ({ ...old, [reviewKeyFor(job)]: saved.reviewNote || "" }));
                  const prefix = `${job.id}:${job.output_version}:`;
                  // The kept copy replaces this draft's edits and decisions; it is not laid over them, so a part the
                  // copy does not hold (a split undone since) does not stay on screen beside it (FF-05-R006).
                  const others = (old) => Object.fromEntries(Object.entries(old).filter(([key]) => !key.startsWith(prefix)));
                  setCandidateEdits((old) => ({ ...others(old), ...Object.fromEntries(Object.entries(saved.candidateEdits || {}).map(([index, value]) => [prefix + index, value])) }));
                  setCandidateDisposition((old) => ({ ...others(old), ...Object.fromEntries(Object.entries(saved.candidateDisposition || {}).map(([index, value]) => [prefix + index, value])) }));
                  if (saved.pendingSave && saved.pendingSave.expected_output_version === job.output_version && !job.save_receipt) {
                    pendingSaves.current[job.id] = saved.pendingSave;
                    setSaveErrors((old) => ({ ...old, [job.id]: "An earlier save needs reconciliation. Open its confirmation to retry the exact request; confirmation must be checked again." }));
                  }
                }}
                onLock={() => {
                  generation.current += 1;
                  setSourceAccessLocks((old) => ({ ...old, [job.id]: true }));
                  creatingRequest.current = false; setCreating(false);
                  savingRequests.current.clear(); setSavingOfficialId(null); setReviewingId(null);
                  const prefix = `${job.id}:`;
                  setCandidateEdits((old) => Object.fromEntries(Object.entries(old).filter(([key]) => !key.startsWith(prefix))));
                  setCandidateDisposition((old) => Object.fromEntries(Object.entries(old).filter(([key]) => !key.startsWith(prefix))));
                  setReviewNotes((old) => Object.fromEntries(Object.entries(old).filter(([key]) => !key.startsWith(prefix))));
                  delete pendingSaves.current[job.id]; setOfficialSaveChecked(false); setOfficialSaveConfirm(null);
                }} />
              <div className="flex items-start justify-between gap-3 mb-4">
                <div className="min-w-0">
                  <div className="font-display text-2xl text-equine-ink truncate">{labelFor(job.source_type)}</div>
                  <div className="text-sm text-equine-inkMuted">{job.id}</div>
                  {provenanceLine(job.source) && (
                    <div className="text-sm text-equine-inkMuted mt-0.5" data-testid={`ai-draft-provenance-${job.id}`}>
                      Source: {provenanceLine(job.source)}
                    </div>
                  )}
                </div>
                <div className="flex items-center gap-2 flex-wrap justify-end">
                  <StatusPill tone={STATUS_TONE[job.status] || "neutral"}>{labelFor(job.status)}</StatusPill>
                  {(job.review_status !== "pending_review" || hasUsableReviewOutput(job)) &&
                    <StatusPill tone={STATUS_TONE[job.review_status] || "neutral"}>{reviewLabelFor(job.review_status)}</StatusPill>}
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 mb-4 text-sm text-equine-inkMuted">
                <div>Source: <span className="text-equine-ink font-semibold">AI draft</span></div>
                <div>Review: <span className="text-equine-ink font-semibold">{job.save_reconciliation ? "Reconciliation needed" : job.review_status === "pending_review" ? hasUsableReviewOutput(job) ? "Required" : ["running", "extraction_outcome_unknown"].includes(job.status) ? "Awaiting outcome" : "Unavailable" : job.review_status === "rejected" ? "Rejected" : ["official_saved", "approved_no_save"].includes(job.review_status) ? "Completed" : "Unavailable"}</span></div>
              </div>
              <AiOriginalSource jobId={job.id} source={job.source} sourceType={job.source_type}
                authorized={Boolean(recoveryUser?.id)} locked={Boolean(sourceAccessLocks[job.id])}
                contextKey={JSON.stringify([recoveryUser?.id, activeBarn?.get?.() || recoveryUser?.barn_id || recoveryUser?.primary_barn_id, recoveryUser?.role, job.output_version])} />
              <AiExtractionFailure job={job} />
              <AiProviderPersistence job={job} onUpdated={(current) => setJobs((previous) => previous.map((item) => item.id === current.id ? current : item))} />
              {saveErrors[job.id] && (
                <div role="alert" className="mb-4 rounded-lg border border-equine-clay/30 p-3 text-sm text-equine-clay" data-testid={`ai-save-error-${job.id}`}>
                  {saveErrors[job.id]}
                </div>
              )}
              {job.save_receipt && (
                <div role="status" className="mb-4 rounded-lg border border-equine-sage/30 p-3 text-sm" data-testid={`ai-save-receipt-${job.id}`}>
                  Official save confirmed. Review the saved records below for the recorded values and source.
                  <ul className="mt-2">
                    {arrayValue(job.save_receipt.saved_records).map((record) => <li key={record.id}><a className="underline" href={`#ai-official-record-${record.id}`}>{record.name || record.id}</a></li>)}
                  </ul>
                </div>
              )}
              {job.save_reconciliation && (
                <div role="alert" className="mb-4 rounded-lg border border-equine-clay/30 p-3 text-sm" data-testid={`ai-save-reconciliation-${job.id}`}>
                  {job.save_reconciliation.message}
                  <ul>{arrayValue(job.save_reconciliation.existing_records).map((record) => <li key={record.id}>{record.name || record.title || record.id}</li>)}</ul>
                </div>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 mb-4">
                {metadataRowsFor(job).map(([label, value]) => (
                  <div key={label} className="rounded-lg border border-equine-hairline px-3 py-2">
                    <div className="label-eyebrow-muted mb-1">{label}</div>
                    <div className="text-sm text-equine-ink truncate">{value}</div>
                  </div>
                ))}
              </div>
              {job.source_type === "health_observation" && (
                <div
                  className="mb-4 rounded-lg border border-equine-clay/30 bg-equine-clay/5 p-3"
                  data-testid={`ai-health-draft-only-boundary-${job.id}`}
                >
                  <div className="flex items-start gap-3">
                    <AlertTriangle className="w-5 h-5 text-equine-clay mt-0.5 flex-shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="label-eyebrow-muted mb-1">Health Draft Review Boundary</div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed" data-testid={`ai-health-no-diagnosis-boundary-${job.id}`}>
                        This health score is a review-only candidate. It is not a diagnosis, treatment plan, medication instruction, emergency triage decision, provider message, notification, or official horse-health record.
                      </div>
                      <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-2" data-testid={`ai-health-boundary-checklist-${job.id}`}>
                        <StatusPill tone="warning" data-testid={`ai-health-candidate-only-${job.id}`}>Candidate Only</StatusPill>
                        <StatusPill tone="warning" data-testid={`ai-health-reviewer-decides-escalation-${job.id}`}>Reviewer Decides Escalation</StatusPill>
                        <StatusPill tone="critical" data-testid={`ai-health-do-not-notify-save-${job.id}`}>Do Not Notify or Save</StatusPill>
                        <StatusPill tone="critical" data-testid={`ai-health-no-clinical-action-${job.id}`}>No Clinical Action</StatusPill>
                      </div>
                      {healthScoreCandidateFor(job) && (
                        <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-surface/75 px-3 py-2" data-testid={`ai-health-score-candidate-${job.id}`}>
                          <div className="label-eyebrow-muted mb-1">Draft Health Score Candidate</div>
                          <div className="text-sm text-equine-ink">
                            {candidateFieldValue(healthScoreCandidateFor(job), "score", "Score needs review")}
                            {healthScoreCandidateFor(job)?.scale ? ` / ${healthScoreCandidateFor(job).scale}` : ""}
                          </div>
                          <div className="text-sm text-equine-inkMuted mt-1" data-testid={`ai-health-score-save-gated-${job.id}`}>
                            Human review required; official health-score save remains separately gated.
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              )}
              <CareHandoffPanel job={job} />
              {job.source_type === "barn_walk" && ["draft_ready", "draft_needs_manual_review"].includes(job.status) && <BarnWalkCarePanel jobId={job.id} />}
              {isInvoiceSource(job.source_type) && (
                <div
                  className="mb-4 rounded-lg border border-equine-icy/30 bg-equine-icy/5 p-3"
                  data-testid={`ai-invoice-payment-boundary-${job.id}`}
                >
                  <div className="flex items-start gap-3">
                    <ShieldCheck className="w-5 h-5 text-equine-lilac mt-0.5 flex-shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="label-eyebrow-muted mb-1">Invoice Payment Review Boundary</div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed">
                        Payment status is draft review only. AI cannot finalize invoices, mark paid or unpaid, charge, refund, issue credits, or change EquineSync subscription entitlements.
                      </div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed mt-2" data-testid={`ai-invoice-subscription-separation-${job.id}`}>
                        Trainer and facility receivables stay separate from EquineSync subscription billing and require human-confirmed workflow authority.
                      </div>
                      <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-2">
                        <StatusPill tone="critical" data-testid={`ai-invoice-no-payment-mutation-${job.id}`}>No Payment Mutation</StatusPill>
                        <StatusPill tone="critical" data-testid={`ai-invoice-no-finalization-${job.id}`}>No Invoice Finalization</StatusPill>
                      </div>
                      {invoicePaymentReviewFor(job) && (
                        <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-surface/75 px-3 py-2" data-testid={`ai-invoice-payment-review-candidate-${job.id}`}>
                          <div className="label-eyebrow-muted mb-1">Draft Payment Review Candidate</div>
                          <div className="text-sm text-equine-ink">
                            {candidateFieldValue(invoicePaymentReviewFor(job), "candidate_status", "Review required")}
                          </div>
                          <div className="text-sm text-equine-inkMuted mt-1">
                            {candidateFieldValue(invoicePaymentReviewFor(job), "confidence", "Confidence needs review")} · {displayListValue(invoicePaymentReviewFor(job)?.basis, "Basis needs review")}
                          </div>
                          {arrayValue(draftResultFor(job).draft_reconciliation_questions).length > 0 && (
                            <div className="mt-2 text-sm text-equine-inkMuted" data-testid={`ai-invoice-reconciliation-questions-${job.id}`}>
                              {arrayValue(draftResultFor(job).draft_reconciliation_questions).join(" ")}
                            </div>
                          )}
                        </div>
                      )}
                      {invoicePaymentReviewFor(job) && !sourceAccessLocks[job.id] && <FinancialObservationHandoff job={job} />}
                    </div>
                  </div>
                </div>
              )}
              {isScheduleSource(job.source_type) && (
                <div
                  className="mb-4 rounded-lg border border-equine-icy/30 bg-equine-icy/5 p-3"
                  data-testid={`ai-schedule-calendar-boundary-${job.id}`}
                >
                  <div className="flex items-start gap-3">
                    <ShieldCheck className="w-5 h-5 text-equine-lilac mt-0.5 flex-shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="label-eyebrow-muted mb-1">Schedule Review Boundary</div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed" data-testid={`ai-schedule-no-calendar-mutation-copy-${job.id}`}>
                        Lesson and training schedule AI can draft schedule options, itineraries, conflict notes, and notification copy for human review. AI cannot create, update, delete, or publish calendar events.
                      </div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed mt-2" data-testid={`ai-schedule-participant-notification-gate-${job.id}`}>
                        Participant notifications require separate human approval, recipient opt-in review, privacy-safe copy review, and an explicit send workflow.
                      </div>
                      <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-2">
                        <StatusPill tone="critical" data-testid={`ai-schedule-no-calendar-mutation-${job.id}`}>No Calendar Mutation</StatusPill>
                        <StatusPill tone="critical" data-testid={`ai-schedule-no-participant-notification-${job.id}`}>No Participant Notification</StatusPill>
                        <StatusPill tone="warning" data-testid={`ai-schedule-human-confirmation-required-${job.id}`}>Human Confirmation Required</StatusPill>
                        <StatusPill tone="warning" data-testid={`ai-schedule-privacy-review-required-${job.id}`}>Privacy Review Required</StatusPill>
                      </div>
                      <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-surface/75 px-3 py-2" data-testid={`ai-schedule-review-candidate-${job.id}`}>
                        <div className="label-eyebrow-muted mb-1">Draft Schedule Review Candidate</div>
                        <div className="text-sm text-equine-ink">
                          {candidateFieldValue(scheduleReviewBoundaryFor(job), "candidate_status", "Review required")}
                        </div>
                        <div className="text-sm text-equine-inkMuted mt-1">
                          Calendar change allowed: {candidateFieldValue(scheduleReviewBoundaryFor(job), "official_calendar_change_allowed", "No")} · Notification allowed: {candidateFieldValue(scheduleReviewBoundaryFor(job), "participant_notification_allowed", "No")}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              )}
              {isVoiceSource(job.source_type) && (
                <div
                  className="mb-4 rounded-lg border border-equine-icy/30 bg-equine-icy/5 p-3"
                  data-testid={`ai-voice-review-boundary-${job.id}`}
                >
                  <div className="flex items-start gap-3">
                    <ShieldCheck className="w-5 h-5 text-equine-lilac mt-0.5 flex-shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="label-eyebrow-muted mb-1">Voice Review Boundary</div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed" data-testid={`ai-voice-hands-free-copy-${job.id}`}>
                        Paste a transcript to create draft work tickets, task notes, inventory notes, training notes, invoice notes, and schedule ideas for human review. Audio recording is not available here.
                      </div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed mt-2" data-testid={`ai-voice-no-send-mutation-copy-${job.id}`}>
                        Voice drafts cannot send participant messages, change calendars, mark payment status, finalize invoices, or make medical or safety decisions.
                      </div>
                      <div className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-2">
                        <StatusPill tone="success" data-testid={`ai-voice-work-ticket-review-save-allowed-${job.id}`}>Work Ticket After Review</StatusPill>
                        <StatusPill tone="warning" data-testid={`ai-voice-training-note-draft-only-${job.id}`}>Training Note Draft Only</StatusPill>
                        <StatusPill tone="critical" data-testid={`ai-voice-no-participant-send-${job.id}`}>No Participant Send</StatusPill>
                        <StatusPill tone="critical" data-testid={`ai-voice-no-payment-calendar-medical-${job.id}`}>No Payment, Calendar, Or Medical Action</StatusPill>
                      </div>
                      <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-surface/75 px-3 py-2" data-testid={`ai-voice-review-candidate-${job.id}`}>
                        <div className="label-eyebrow-muted mb-1">Draft Voice Review Candidate</div>
                        <div className="text-sm text-equine-ink">
                          {candidateFieldValue(voiceReviewBoundaryFor(job), "candidate_status", "Review required")}
                        </div>
                        <div className="text-sm text-equine-inkMuted mt-1">
                          Work ticket save after review: {candidateFieldValue(voiceReviewBoundaryFor(job), "official_work_ticket_save_allowed_after_review", "Yes")} · Training note official save: {candidateFieldValue(voiceReviewBoundaryFor(job), "official_training_note_save_allowed", "No")}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              )}
              {sourceLanePreviewFor(job) && (
                <div
                  className="mb-4 rounded-lg border border-equine-hairline bg-equine-surface/75 p-3"
                  data-testid={sourceLanePreviewFor(job).testId}
                >
                  <div className="label-eyebrow-muted mb-2">{sourceLanePreviewFor(job).title}</div>
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-2">
                    {sourceLanePreviewFor(job).items
                      .filter(([label, value]) => !label.toLowerCase().includes("candidates") || !Array.isArray(value) || value.length > 0)
                      .map(([label, value]) => (
                      <div key={label} className="rounded-lg border border-equine-hairline px-3 py-2">
                        <div className="label-eyebrow-muted mb-1">{label}</div>
                        <div className="text-sm text-equine-inkMuted leading-relaxed">
                          {displayListValue(value)}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {arrayValue(draftResultFor(job).review_questions).filter((question) => !(asksVetName(job) && isVetNameQuestion(question))).length > 0 && (
                <div className="mb-4 rounded-lg border border-equine-icy/25 bg-equine-icy/5 p-3">
                  <div className="label-eyebrow-muted mb-2">Questions Before Saving Elsewhere</div>
                  <ul className="space-y-1.5 text-sm text-equine-inkMuted leading-relaxed">
                    {arrayValue(draftResultFor(job).review_questions).filter((question) => !(asksVetName(job) && isVetNameQuestion(question))).map((question) => <li key={question}>{question}</li>)}
                  </ul>
                </div>
              )}
              <CertificateVetName key={job.id} job={job} />
              {(inventoryCandidatesFor(job).length > 0 || workCandidatesFor(job).length > 0) && !job.save_reconciliation && job.review_status === "pending_review" && job.status === "draft_ready" ? (
                <div
                  className="mb-4 rounded-lg border border-equine-icy/35 bg-equine-icy/5 p-3"
                  data-testid={`ai-draft-official-save-panel-${job.id}`}
                >
                  <div className="flex items-start gap-3">
                    <ShieldCheck className="w-5 h-5 text-equine-lilac mt-0.5 flex-shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="label-eyebrow-muted mb-1">Official Save Requires Human Confirmation</div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed mb-3">
                        Only Lane 1 inventory/supply and Lane 2 work-ticket records can be saved here. Health, billing, legal, notifications, and calendar changes remain blocked from this action.
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {inventoryCandidatesFor(job).length > 0 && saveLaneOffered("inventory_supply") && (
                          <button
                            className="btn-secondary inline-flex items-center gap-1.5 disabled:opacity-50"
                            data-testid={`ai-draft-official-save-open-inventory-${job.id}`}
                            disabled={Boolean(savingOfficialId) || reviewingId === job.id}
                            onClick={() => openOfficialSaveConfirm(job, "inventory_supply")}
                            type="button"
                          >
                            <PackageCheck className="w-3.5 h-3.5" /> {OFFICIAL_SAVE_LANES.inventory_supply.label}
                          </button>
                        )}
                        {workCandidatesFor(job).length > 0 && saveLaneOffered("work_task_repair") && (
                          <button
                            className="btn-secondary inline-flex items-center gap-1.5 disabled:opacity-50"
                            data-testid={`ai-draft-official-save-open-work-${job.id}`}
                            disabled={Boolean(savingOfficialId) || reviewingId === job.id}
                            onClick={() => openOfficialSaveConfirm(job, "work_task_repair")}
                            type="button"
                          >
                            <ClipboardCheck className="w-3.5 h-3.5" /> {OFFICIAL_SAVE_LANES.work_task_repair.label}
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                  {officialSaveConfirm?.jobId === job.id ? (
                    <div
                      className="mt-4 rounded-lg border border-equine-hairline bg-equine-surface/85 p-3"
                      data-testid={`ai-draft-official-save-confirm-${job.id}`}
                    >
                      <div className="font-semibold text-equine-ink mb-1">
                        {OFFICIAL_SAVE_LANES[officialSaveConfirm.lane].confirmTitle}
                      </div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed mb-3">
                        {OFFICIAL_SAVE_LANES[officialSaveConfirm.lane].description} This will write official records for this barn context and create audit evidence.
                      </div>
                      <ul className="mb-3 text-sm" data-testid={`ai-save-confirm-items-${job.id}`}>
                        {officialSaveConfirm.payload.items.map((item, index) => (
                          <li key={index}>{item.name || item.title}{item.quantity != null ? ` · ${item.quantity} ${item.unit || ""}` : ""}{item.storage_location ? ` · ${item.storage_location}` : ""}</li>
                        ))}
                      </ul>
                      <label className="flex items-start gap-2 text-sm text-equine-ink" data-testid={`ai-draft-official-save-checkbox-label-${job.id}`}>
                        <input
                          checked={officialSaveChecked}
                          disabled={Boolean(savingOfficialId)}
                          className="mt-1"
                          data-testid={`ai-draft-official-save-checkbox-${job.id}`}
                          onChange={(event) => setOfficialSaveChecked(event.target.checked)}
                          type="checkbox"
                        />
                        <span>I reviewed this AI draft, confirmed the barn context, and approve official save for this lane only.</span>
                      </label>
                      <div className="mt-3 flex flex-wrap gap-2">
                        <button
                          className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
                          data-testid={`ai-draft-official-save-confirm-submit-${job.id}`}
                          disabled={!officialSaveChecked || savingOfficialId === `${job.id}:${officialSaveConfirm.lane}`}
                          onClick={() => officialSaveDraft(job, officialSaveConfirm.lane)}
                          type="button"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          {savingOfficialId === `${job.id}:${officialSaveConfirm.lane}` ? "Saving..." : "Confirm Official Save"}
                        </button>
                        <button
                          className="btn-secondary"
                          data-testid={`ai-draft-official-save-cancel-${job.id}`}
                          disabled={Boolean(savingOfficialId)}
                          onClick={cancelOfficialSaveConfirm}
                          type="button"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
              {hasUsableReviewOutput(job) && inventoryCandidatesFor(job).length > 0 && (
                <div
                  className="mb-4 rounded-lg border border-equine-sage/25 bg-equine-sage/5 p-3"
                  data-testid={`ai-draft-inventory-candidates-${job.id}`}
                >
                  <div className="flex items-start justify-between gap-3 mb-3">
                    <div>
                      <div className="label-eyebrow-muted mb-1">Inventory Candidates</div>
                      <div className="text-sm text-equine-inkMuted leading-relaxed">
                        Review and correct these candidate items here, then use the explicit official-save confirmation when this lane is appropriate.
                      </div>
                    </div>
                    <StatusPill tone={job.save_receipt ? "success" : "warning"} data-testid={`ai-draft-inventory-no-save-${job.id}`}>
                      {job.save_receipt ? "Reviewed records saved" : job.save_reconciliation ? "Save needs reconciliation" : "Not Saved"}
                    </StatusPill>
                  </div>
                  <div className="space-y-3">
                    {inventoryRowsFor(job).map((row, index, rows) => {
                      const { candidate } = row;
                      const editKey = row.key;
                      const edits = candidateEdits[editKey] || {};
                      const disposition = candidateDisposition[editKey] || "needs_review";
                      const display = inventoryReviewFields(job.source_type, candidate, edits, retainedProposalOnly(job));
                      if (row.mergedInto) {
                        const target = rows.find((other) => other.suffix === row.mergedInto);
                        return (
                          <div key={editKey} className="rounded-lg border border-equine-hairline bg-equine-surface/60 p-3 text-sm text-equine-inkMuted"
                            data-testid={`ai-draft-inventory-candidate-${job.id}-${index}`}>
                            <span data-testid={`ai-draft-inventory-merged-${job.id}-${index}`}>
                              {candidateFieldValue(display, "item_name", "Unnamed candidate")} is merged into {candidateFieldValue(target?.candidate || {}, "item_name", "another candidate")} as the same item.
                            </span>{" "}
                            <button type="button" className="underline" disabled={reviewLocked(job)}
                              data-testid={`ai-draft-inventory-unmerge-${job.id}-${index}`}
                              onClick={() => clearDisposition(job, editKey)}>Undo Merge</button>
                          </div>
                        );
                      }
                      return (
                        <div
                          key={editKey}
                          className="rounded-lg border border-equine-hairline bg-equine-surface/80 p-3"
                          data-testid={`ai-draft-inventory-candidate-${job.id}-${index}`}
                        >
                          <div className="flex flex-wrap items-start justify-between gap-3 mb-3">
                            <div className="min-w-0">
                              <div className="flex items-center gap-2 text-equine-ink font-display text-xl">
                                <PackageCheck className="w-4 h-4 text-equine-sage flex-shrink-0" />
                                <span className="truncate" data-testid={`ai-draft-inventory-candidate-name-${job.id}-${index}`}>
                                  {candidateFieldValue(display, "item_name", "Unnamed candidate")}
                                </span>
                              </div>
                              <div className="text-sm text-equine-inkMuted mt-1">
                                {candidateFieldValue(display, "category")} · {candidateFieldValue(display, "quantity", "Qty needs review")} {candidateFieldValue(display, "unit", "")}
                              </div>
                            </div>
                            <div className="flex flex-wrap gap-2 justify-end">
                              <StatusPill tone={disposition === "rejected" ? "critical" : disposition === "duplicate" ? "warning" : "neutral"} data-testid={`ai-draft-inventory-candidate-disposition-${job.id}-${index}`}>
                                {job.save_receipt ? "Source candidate" : disposition === "duplicate" ? "Possible duplicate" : disposition === "rejected" ? "Rejected locally" : disposition === "locally_reviewed" ? "Reviewed locally" : reviewLabelFor(display.review_status || "needs_review")}
                              </StatusPill>
                              <StatusPill tone="neutral" data-testid={`ai-draft-inventory-candidate-confidence-${job.id}-${index}`}>
                                {candidateFieldValue(display, "source_confidence", "Confidence needed")}
                              </StatusPill>
                            </div>
                          </div>
                          <InventorySourceObservation sourceType={job.source_type} candidate={candidate} testId={`ai-inventory-observation-${job.id}-${index}`} />
                          {retainedProposalOnly(job) && <p className="text-sm">Retained draft values are shown here. Review the official records below for saved values.</p>}
                          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3 mb-3">
                            {[
                              ["item_name", "Item"],
                              ["category", "Category"],
                              ["quantity", retainedProposalOnly(job) ? "Retained draft quantity" : "Current quantity (blank means unknown)"],
                              ["storage_location", retainedProposalOnly(job) ? "Retained draft storage" : "Confirmed storage (blank means unknown)"],
                            ].map(([field, label]) => (
                              <label key={field} className="block">
                                <span className="block text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-1">{label}</span>
                                <input
                                  className="w-full rounded-lg border border-equine-hairline bg-equine-surface px-3 py-2 text-sm text-equine-ink"
                                  data-testid={`ai-draft-inventory-edit-${field}-${job.id}-${index}`}
                                  disabled={reviewLocked(job)}
                                  onChange={(event) => {
                                    if (field === "quantity") setQuantityAcknowledged((old) => ({ ...old, [editKey]: false }));
                                    updateCandidateEdit(job, editKey, field, event.target.value);
                                  }}
                                  value={candidateFieldValue(display, field, "")}
                                />
                              </label>
                            ))}
                          </div>
                          {!reviewLocked(job) && isObservedInventorySource(job.source_type) && hasCurrentQuantity(display.quantity) && <label className="flex gap-2 mb-3 text-sm">
                            <input type="checkbox" data-testid={`ai-current-quantity-ack-${job.id}-${index}`} checked={Boolean(quantityAcknowledged[editKey])}
                              onChange={(event) => { setQuantityAcknowledged((old) => ({ ...old, [editKey]: event.target.checked })); cancelOfficialSaveConfirm(); }} />
                            I verified this current quantity; it is not inferred from the source.
                          </label>}
                          <div className="grid grid-cols-1 md:grid-cols-3 gap-2 mb-3 text-sm text-equine-inkMuted">
                            <div><span className="font-semibold text-equine-ink">Assign:</span> {candidateFieldValue(display, "horse_or_barn_assignment")}</div>
                            <div><span className="font-semibold text-equine-ink">Reorder:</span> {candidateFieldValue(display, "reorder_candidate", "Needs review")}</div>
                            <div><span className="font-semibold text-equine-ink">Unit:</span> {candidateFieldValue(display, "unit", "Needs review")}</div>
                          </div>
                          {arrayValue(display.notes).length > 0 && (
                            <div className="mb-3 text-sm text-equine-inkMuted" data-testid={`ai-draft-inventory-candidate-notes-${job.id}-${index}`}>
                              <span className="font-semibold text-equine-ink">Notes:</span> {arrayValue(display.notes).join(" ")}
                            </div>
                          )}
                          <div className="flex flex-wrap gap-2">
                            <button
                              className="btn-secondary inline-flex items-center gap-1.5 !py-1.5 !px-3 text-sm"
                              data-testid={`ai-draft-inventory-mark-reviewed-${job.id}-${index}`}
                              disabled={reviewLocked(job)}
                              onClick={() => markCandidateDisposition(job, editKey, "locally_reviewed")}
                              type="button"
                            >
                              <CheckCircle2 className="w-3.5 h-3.5" /> Mark Reviewed
                            </button>
                            <button
                              className="btn-secondary inline-flex items-center gap-1.5 !py-1.5 !px-3 text-sm"
                              data-testid={`ai-draft-inventory-mark-duplicate-${job.id}-${index}`}
                              disabled={reviewLocked(job)}
                              onClick={() => markCandidateDisposition(job, editKey, "duplicate")}
                              type="button"
                            >
                              <Edit3 className="w-3.5 h-3.5" /> Mark Duplicate
                            </button>
                            <button
                              className="btn-secondary inline-flex items-center gap-1.5 !py-1.5 !px-3 text-sm"
                              data-testid={`ai-draft-inventory-mark-rejected-${job.id}-${index}`}
                              disabled={reviewLocked(job)}
                              onClick={() => markCandidateDisposition(job, editKey, "rejected")}
                              type="button"
                            >
                              <XCircle className="w-3.5 h-3.5" /> Reject Candidate
                            </button>
                            {job.source_type === "photo_inventory" && !row.splitPart && !row.mergedFrom.length && (
                              <button
                                className="btn-secondary inline-flex items-center gap-1.5 !py-1.5 !px-3 text-sm"
                                data-testid={`ai-draft-inventory-split-${job.id}-${index}`}
                                disabled={reviewLocked(job)}
                                onClick={() => splitCandidate(job, row)}
                                type="button"
                              >
                                Split Into Two Items
                              </button>
                            )}
                            {row.splitPart && row.splitPart.part === 1 && (
                              <button
                                className="btn-secondary inline-flex items-center gap-1.5 !py-1.5 !px-3 text-sm"
                                data-testid={`ai-draft-inventory-unsplit-${job.id}-${index}`}
                                disabled={reviewLocked(job)}
                                onClick={() => undoSplit(job, row)}
                                type="button"
                              >
                                Undo Split
                              </button>
                            )}
                            {job.source_type === "photo_inventory" && !row.mergedFrom.length
                              && rows.some((other) => other.suffix !== row.suffix && !other.mergedInto
                                && !["rejected", "duplicate"].includes(candidateDisposition[other.key])) && (
                              <select
                                className="rounded-lg border border-equine-hairline bg-equine-surface px-2 py-1.5 text-sm text-equine-ink"
                                aria-label={`Merge ${candidateFieldValue(display, "item_name", "this candidate")} into another candidate`}
                                data-testid={`ai-draft-inventory-merge-${job.id}-${index}`}
                                disabled={reviewLocked(job)}
                                value=""
                                onChange={(event) => event.target.value && markCandidateDisposition(job, editKey, `${MERGED_PREFIX}${event.target.value}`)}
                              >
                                <option value="">Same item as…</option>
                                {rows.map((other, position) => ({ other, position })).filter(({ other }) => other.suffix !== row.suffix
                                  && !other.mergedInto && !["rejected", "duplicate"].includes(candidateDisposition[other.key])).map(({ other, position }) => (
                                  <option key={other.suffix} value={other.suffix}>
                                    {`${position + 1}. ${candidateFieldValue(inventoryReviewFields(job.source_type, other.candidate, candidateEdits[other.key] || {}, retainedProposalOnly(job)), "item_name", "Unnamed candidate")}`}
                                  </option>
                                ))}
                              </select>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
              {hasUsableReviewOutput(job) && <div
                className="mb-4 rounded-lg border border-equine-hairline bg-equine-surface/70 p-3"
                data-testid={`ai-draft-structured-review-${job.id}`}
              >
                <div className="label-eyebrow-muted mb-2">Draft Review Summary</div>
                <div
                  className="text-sm text-equine-inkMuted leading-relaxed mb-3"
                  data-testid={`ai-draft-review-summary-${job.id}`}
                >
                  {structuredSummaryFor(job)}
                </div>
                {formatConfidence(draftResultFor(job).confidence) && (
                  <div className="mb-3 rounded-lg border border-equine-hairline px-3 py-2">
                    <div className="label-eyebrow-muted mb-1">Confidence</div>
                    <div className="text-sm text-equine-ink">{formatConfidence(draftResultFor(job).confidence)}</div>
                  </div>
                )}
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                  <div data-testid={`ai-draft-missing-info-${job.id}`}>
                    <div className="label-eyebrow-muted mb-1.5">Missing Information</div>
                    {arrayValue(draftResultFor(job).missing_information).length > 0 ? (
                      <ul className="space-y-1 text-sm text-equine-inkMuted leading-relaxed">
                        {arrayValue(draftResultFor(job).missing_information).map((item) => <li key={item}>{item}</li>)}
                      </ul>
                    ) : (
                      <div className="text-sm text-equine-inkMuted">None listed by draft extractor.</div>
                    )}
                  </div>
                  <div data-testid={`ai-draft-blocked-actions-${job.id}`}>
                    <div className="label-eyebrow-muted mb-1.5">Blocked Actions</div>
                    {arrayValue(draftResultFor(job).blocked_actions).length > 0 ? (
                      <ul className="space-y-1 text-sm text-equine-inkMuted leading-relaxed">
                        {arrayValue(draftResultFor(job).blocked_actions).map((item) => <li key={item}>{labelFor(item)}</li>)}
                      </ul>
                    ) : (
                      <div className="text-sm text-equine-inkMuted">Official saves remain blocked by reviewer workflow.</div>
                    )}
                  </div>
                </div>
              </div>}
              {job.capture_origin === "ios_on_device_dictation" && (
                <p className="mt-4 mb-1 text-sm text-equine-inkMuted" data-testid={`ai-voice-capture-origin-${job.id}`}>
                  Dictated on an iPhone and turned into text on the phone, then reviewed before this draft was made.
                </p>
              )}
              {isVoiceSource(job.source_type) && (
                <p className="mt-4 mb-2 text-sm text-equine-inkMuted" data-testid={`ai-voice-original-draft-warning-${job.id}`}>
                  Original AI draft. Capture claims below are unverified; this transcript does not establish that hands-free or screen-locked recording occurred.
                </p>
              )}
              <p className="mt-4 mb-2 text-sm text-equine-inkMuted" data-testid={`ai-draft-untrusted-output-${job.id}`}>
                Original AI output is untrusted data. Any permission or action claims do not authorize changes; use the current review controls and authorized workflows.
              </p>
              <pre className="max-h-[320px] overflow-auto rounded-lg bg-equine-soft text-equine-ink p-4 text-sm leading-relaxed whitespace-pre-wrap" data-testid={`ai-draft-result-${job.id}`}>
                {jsonPreview(job.draft_result || { error_code: job.error_code || "pending" })}
              </pre>
              {!job.save_reconciliation && job.review_status === "pending_review" && job.status === "draft_ready" ? (
                <div className="mt-4 space-y-3">
                  <textarea
                    className="w-full min-h-[76px] rounded-lg border border-equine-hairline bg-equine-surface px-3 py-2.5 text-sm text-equine-ink placeholder:text-equine-inkMuted"
                    data-testid={`ai-draft-review-note-${job.id}`}
                    disabled={reviewLocked(job)}
                    onChange={(event) => {
                      if (officialSaveConfirm?.jobId === job.id) cancelOfficialSaveConfirm();
                      setReviewNotes((current) => ({ ...current, [reviewKeyFor(job)]: event.target.value }));
                    }}
                    placeholder="Optional review note. This marks the draft only; save final records from the correct workflow."
                    value={reviewNotes[reviewKeyFor(job)] || ""}
                  />
                  <div className="flex flex-wrap gap-2">
                    <button
                      className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
                      data-testid={`ai-draft-reviewed-${job.id}`}
                      disabled={reviewLocked(job)}
                      onClick={() => reviewDraft(job, "approved_no_save")}
                      type="button"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" /> {REVIEW_ACTION_LABEL.approved_no_save}
                    </button>
                    <button
                      className="btn-secondary inline-flex items-center gap-1.5 disabled:opacity-50"
                      data-testid={`ai-draft-reject-${job.id}`}
                      disabled={reviewLocked(job)}
                      onClick={() => reviewDraft(job, "rejected")}
                      type="button"
                    >
                      <XCircle className="w-3.5 h-3.5" /> Reject
                    </button>
                  </div>
                </div>
              ) : null}
            </Card>
          ))}
        </div>
      )}

      {/* G1 A15 (V5F-143, AI-012): what the official saves wrote, with provenance. */}
      <OfficialRecordsSection refreshKey={`${workflowRecordRevision}:${jobs.map((job) => `${job.id}:${job.review_status}`).join("|")}`} />
    </div>
  );
}
