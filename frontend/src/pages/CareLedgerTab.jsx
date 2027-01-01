import useCareRead from "../hooks/useCareRead";
import HorseEquipmentLinks from "../components/HorseEquipmentLinks";
/**
 * CareLedgerTab — Phase HorseOps-1A/1B Care Ledger surface.
 *
 * Compact UI label: "Care Ledger" (billing-safe).
 *
 * Read:  GET /api/horse-ledger/{horse_id}
 * Write (manager only, Phase HorseOps-1B):
 *   PATCH /api/horse-ledger/{horse_id}/care-profile
 *   PUT   /api/horse-ledger/{horse_id}/owner-visibility-policy
 *   PUT   /api/horse-ledger/templates/owner-visibility
 *   POST  /api/horse-ledger/templates/owner-visibility/apply
 *   POST  /api/horse-ledger/{horse_id}/equipment
 *   PATCH /api/horse-ledger/{horse_id}/equipment/{equipment_id}
 *   POST  /api/horse-ledger/{horse_id}/service-providers
 *   POST  /api/horse-ledger/{horse_id}/provider-assignments
 *   PATCH /api/horse-ledger/{horse_id}/provider-assignments/{assignment_id}
 *
 * Privacy stays backend-authoritative — the UI never decides what the
 * owner can see. We only show edit affordances when the current user's
 * role is `admin` or `barn_manager`. Owners never see edit controls;
 * the read view is unchanged from 1-A.
 */
import useCareEditor from "../hooks/useCareEditor";
import useHashLanding from "../hooks/useHashLanding";
import CareEditorStatus from "../components/CareEditorStatus";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { api, fmtDate, fmtDateTime } from "../lib/api";
import { enqueue as enqueueWrite, subscribe as subscribeWriteQueue, retired as queueRetired, SUBMISSION_RETIRED,
  prepareDailyCheckKey } from "../lib/writeQueue";
import { toast } from "sonner";
import PendingWrites from "../components/PendingWrites";
import SyncConflictsCard from "../components/SyncConflictsCard";
import HorseDocumentsSection from "../components/HorseDocumentsSection";
import CarePlanChangesPanel from "../components/CarePlanChangesPanel";
import StaffNotesPanel from "../components/StaffNotesPanel";
import OwnerReadsHint from "../components/OwnerReadsHint";
import CareChecklistPanel from "../components/CareChecklistPanel";
import CarePlanSnapshot from "../components/CarePlanSnapshot";
import ProviderDocumentsList from "../components/ProviderDocumentsList";
import DocumentHandoffsReceived from "../components/DocumentHandoffsReceived";
import { useAuth } from "../context/AuthContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { visitBy } from "../lib/visitAttribution";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import CareOwnerRequestDetails, { CARE_MESSAGE_REMOVED, END_REVIEW_OUTCOMES, RequestMessages, answeredOff, careRequestsPath, isRequestFor, listFor,
  newRequestId, refused, requestPath, serverText, useRequestMessages } from "../components/CareOwnerRequestDetails";

const SECTION_LABELS = {
  feeding:           "Feeding",
  hay_access:        "Hay & Hay Nets",
  stall_bedding:     "Stall & Bedding",
  turnout:           "Turnout",
  handling_behavior: "Behavior & Handling",
  riding_training:   "Riding & Training",
};

// FF-09-R009: the sections a link to this tab can name (#care-plan, #care-history).
const LEDGER_SECTIONS = ["care-plan", "care-history"];
const MUTATOR_ROLES = new Set(["admin", "barn_manager"]);
// Barn management (barn_scope.is_barn_management): amends another person's check, reopens an alert and bypasses the
// experience gate. Care-profile edits stay with MUTATOR_ROLES.
const MANAGEMENT_ROLES = new Set(["admin", "barn_owner", "barn_manager"]);

// Phase HorseOps-1C — any same-barn staff role may create a daily check (a barn owner and a working student too,
// as the backend's barn staff set). PATCH is further restricted (author or manager) by the backend.
const STAFF_ROLES = new Set(["admin", "barn_owner", "barn_manager", "groom", "trainer", "working_student",
                              "vet", "staff"]);

const CHECK_TYPE_LABELS = {
  feed:    "Feed",
  hay:     "Hay",
  hay_net: "Hay net",
  water:   "Water",
  bedding: "Bedding",
  general: "General",
};

const STATUS_LABELS = {
  ok:              "OK",
  needs_attention: "Needs attention",
  missed:          "Missed",
  not_applicable:  "N/A",
};

const KV = ({ label, value }) => (
  <div className="py-1.5 flex gap-3 text-sm">
    <div className="text-equine-inkMuted min-w-[140px]">{label}</div>
    <div className="text-equine-inkMuted">{value ?? "—"}</div>
  </div>
);

const EditButton = ({ section, onClick }) => (
  <button
    type="button"
    onClick={onClick}
    data-testid={`horse-ledger-edit-${section}`}
    className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink border border-equine-inkMuted/15 px-2.5 py-1 rounded transition-colors"
  >
    Edit
  </button>
);

const SectionShell = ({ id, title, canEdit, onEdit, children }) => (
  <section
    data-testid={`horse-ledger-section-${id}`}
    className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4"
  >
    <div className="flex items-center justify-between mb-2">
      <div className="label-eyebrow">{title}</div>
      {canEdit && onEdit ? <EditButton section={id} onClick={onEdit} /> : null}
    </div>
    {children}
  </section>
);

const StructuredLegacyEnvelope = ({ envelope, renderStructured }) => {
  if (envelope === null || envelope === undefined) return <KV label="Status" value="No data" />;
  const { structured, legacy } = envelope;
  return (
    <>
      {structured && renderStructured ? renderStructured(structured) : null}
      {legacy && (
        <div className="mt-3 pt-3 border-t border-equine-inkMuted/10">
          <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted mb-1">
            Legacy value (from existing record)
          </div>
          <div className="text-sm text-equine-inkMuted/70 whitespace-pre-wrap">
            {Array.isArray(legacy) ? legacy.join(", ") : String(legacy)}
          </div>
        </div>
      )}
      {!structured && !legacy && <KV label="Status" value="No data" />}
    </>
  );
};

// Hoisted structured-section renderers — declared outside the component
// so React reconciliation stays stable on every parent render.
const renderFeedingStructured = (s) => (
  <>
    {s.grain_feed_type && <KV label="Grain / feed" value={s.grain_feed_type} />}
    {s.amount_value != null && <KV label="Amount" value={`${s.amount_value} ${s.amount_unit || ""}`} />}
    {Array.isArray(s.supplements) && s.supplements.length > 0 && (
      <KV label="Supplements" value={s.supplements.map((x) => x?.name || x).join(", ")} />
    )}
  </>
);

// C72: a turnout group or stall the Care Ledger held before the horse record became their one source, kept by the
// switch-on migration where it differed (or for a moved horse). The server sends it to barn management only, at the
// barn it was made at, with C72 on, while it differs from the horse record. It clears when the field's value changes
// (a resent value keeps it), or when barn management dismisses it (lead, 3 Nov).
const hasNote = (value) => value != null && value !== "";

export function LedgerHadNote({ field, value, onDismiss }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  if (!hasNote(value)) return null;
  const dismiss = async () => {
    setBusy(true); setFailed(false);
    try { await onDismiss(); } catch (e) { setFailed(true); } finally { setBusy(false); }
  };
  return (
    <div className="pb-1.5 sm:pl-[152px] text-sm text-equine-inkMuted break-words" data-testid={`ledger-had-${field}`}>
      Care Ledger had: <span className="text-equine-inkMuted">{String(value)}</span>
      <span className="block text-equine-inkMuted">Kept from before the horse record held this field. It clears when the field's value changes, or when you dismiss it.</span>
      {onDismiss && (
        <button type="button" disabled={busy} onClick={dismiss} data-testid={`ledger-had-dismiss-${field}`}
                className="mt-1 min-h-10 text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink disabled:opacity-40">
          Dismiss Note
        </button>
      )}
      {failed && <span className="block text-equine-clay" role="alert">The note could not be dismissed. Try again.</span>}
    </div>
  );
}

export const renderTurnoutStructured = (s, onDismiss) => (
  <>
    {s.pasture_paddock_assignment && <KV label="Paddock" value={s.pasture_paddock_assignment} />}
    {s.turnout_group && <KV label="Group" value={s.turnout_group} />}
    {hasNote(s.ledger_had?.turnout_group) && !s.turnout_group && <KV label="Group" value={null} />}
    <LedgerHadNote field="turnout_group" value={s.ledger_had?.turnout_group}
                   onDismiss={onDismiss && (() => onDismiss("turnout", "turnout_group"))} />
  </>
);

export const renderStallStructured = (s, onDismiss) => (
  <>
    <KV label="Stall" value={s.stall_number} />
    <LedgerHadNote field="stall_number" value={s.ledger_had?.stall_number}
                   onDismiss={onDismiss && (() => onDismiss("stall_bedding", "stall_number"))} />
    <KV label="Bedding type" value={s.bedding_type} />
    <KV label="Depth" value={s.bedding_depth_preference} />
    <KV label="Banked" value={s.banked_bedding_required ? "Required" : "—"} />
  </>
);

const renderRidingTrainingStructured = (s) => (
  <>
    {s.discipline && <KV label="Discipline" value={s.discipline} />}
    {s.current_level && <KV label="Level" value={s.current_level} />}
    {s.goals_short_term && <KV label="Short-term goals" value={s.goals_short_term} />}
  </>
);

// ---------------------------------------------------------------------
// Drawer primitive — right-side slide-in. Matches QuickAddSheet vocab
// (max-w-md, ESC close, backdrop click close, sticky header + footer).
// ---------------------------------------------------------------------
const Drawer = ({ open, title, eyebrow, onClose, onSave, saving, error, children, saveLabel = "Save" }) => {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-stretch justify-end" data-testid="horse-ledger-drawer">
      <div
        className="flex-1 bg-equine-black/70 backdrop-blur-sm"
        onClick={onClose}
        data-testid="horse-ledger-drawer-backdrop"
      />
      <div className="h-full max-h-dvh w-full max-w-md bg-equine-black border-l border-equine-inkMuted/15 shadow-2xl flex flex-col">
        <header className="shrink-0 px-5 py-4 border-b border-equine-inkMuted/10 sticky top-0 bg-equine-black z-10 flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="label-eyebrow text-sm text-equine-inkMuted">{eyebrow}</div>
            <div className="text-[18px] font-serif text-equine-inkMuted mt-1 truncate">{title}</div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            aria-label="Close"
            data-testid="horse-ledger-drawer-close"
            className="min-h-11 min-w-11 rounded border border-equine-inkMuted/15 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-inkMuted/10 disabled:opacity-40"
          >
            ×
          </button>
        </header>
        <form
          className="min-h-0 flex-1 overflow-y-auto px-5 py-4 pb-6 space-y-3"
          onSubmit={(e) => { e.preventDefault(); onSave(); }}
          data-testid="horse-ledger-drawer-form"
        >
          {children}
          {error ? (
            <div
              className="text-sm text-equine-inkMuted border border-equine-inkMuted/30 bg-equine-inkMuted/5 px-3 py-2 rounded"
              data-testid="horse-ledger-drawer-error"
            >
              {error}
            </div>
          ) : null}
          {/* hidden submit so Enter works */}
          <button type="submit" hidden />
        </form>
        <footer className="shrink-0 px-5 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] border-t border-equine-inkMuted/10 flex justify-end gap-2 sticky bottom-0 bg-equine-black">
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            data-testid="horse-ledger-drawer-cancel"
            className="min-h-11 text-sm tracking-[0.06em] uppercase text-equine-inkMuted px-4 py-2 hover:text-equine-ink"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onSave}
            disabled={saving}
            data-testid="horse-ledger-drawer-save"
            className="min-h-11 text-sm tracking-[0.06em] uppercase bg-equine-inkMuted/15 hover:bg-equine-inkMuted/25 text-equine-inkMuted border border-equine-inkMuted/25 px-5 py-2 rounded disabled:opacity-40"
          >
            {saving ? "Saving…" : saveLabel}
          </button>
        </footer>
      </div>
    </div>
  );
};

// ownerReads: a care-note input whose text the horse's owner reads (owner transparency T3); horseId powers its
// staff-note link. The hint sits after the label, outside the field's accessible name.
const withOwnerHint = (field, ownerReads, horseId) => (ownerReads ? <div>{field}<OwnerReadsHint horseId={horseId} /></div> : field);

const Field = ({ label, name, value, onChange, type = "text", placeholder, testid, ownerReads = false, horseId = null }) => withOwnerHint(
  <label className="block">
    <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">{label}</span>
    <input
      type={type === "number" ? "text" : type}
      inputMode={type === "number" ? "decimal" : undefined}
      value={value ?? ""}
      placeholder={placeholder}
      onChange={(e) => onChange(name, e.target.value)}
      data-testid={testid}
      className="min-h-11 w-full bg-equine-black/60 border border-equine-inkMuted/15 rounded px-3 py-2 text-sm text-equine-inkMuted focus:border-equine-inkMuted/35 outline-none"
    />
  </label>, ownerReads, horseId);

const TextArea = ({ label, name, value, onChange, placeholder, testid, rows = 3, ownerReads = false, horseId = null }) => withOwnerHint(
  <label className="block">
    <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">{label}</span>
    <textarea
      rows={rows}
      value={value ?? ""}
      placeholder={placeholder}
      onChange={(e) => onChange(name, e.target.value)}
      data-testid={testid}
      className="min-h-11 w-full bg-equine-black/60 border border-equine-inkMuted/15 rounded px-3 py-2 text-sm text-equine-inkMuted focus:border-equine-inkMuted/35 outline-none resize-y"
    />
  </label>, ownerReads, horseId);

const Select = ({ label, name, value, onChange, options, testid }) => (
  <label className="block">
    <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">{label}</span>
    <select
      value={value ?? ""}
      onChange={(e) => onChange(name, e.target.value)}
      data-testid={testid}
      className="min-h-11 w-full bg-equine-black/60 border border-equine-inkMuted/15 rounded px-3 py-2 text-sm text-equine-inkMuted focus:border-equine-inkMuted/35 outline-none"
    >
      <option value="">—</option>
      {options.map((o) => (
        <option key={o} value={o}>{o}</option>
      ))}
    </select>
  </label>
);

const Toggle = ({ label, name, value, onChange, testid }) => (
  <label className="flex min-h-11 items-center justify-between gap-3 py-2">
    <span className="text-sm text-equine-inkMuted">{label}</span>
    <button
      type="button"
      onClick={() => onChange(name, !value)}
      data-testid={testid}
      className={`min-h-11 min-w-11 rounded-full transition-colors flex items-center justify-center ${value ? "bg-equine-inkMuted/20" : "bg-equine-inkMuted/5"}`}
    >
      <span className={`block w-8 h-5 rounded-full border border-equine-inkMuted/20 relative ${value ? "bg-equine-inkMuted/60" : "bg-equine-inkMuted/15"}`}>
        <span className={`absolute top-0.5 block w-4 h-4 rounded-full bg-equine-black transition-transform ${value ? "translate-x-3.5" : "translate-x-0.5"}`} />
      </span>
    </button>
  </label>
);

const SchedulePresetPicker = ({ section, value, onPreset, testid }) => {
  const rows = Array.isArray(value) ? value : [];
  const presets = SCHEDULE_PRESETS[section] || [];
  return (
    <div data-testid={testid} className="border border-equine-inkMuted/10 rounded p-3 bg-equine-black/35">
      <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted mb-2">
        Schedule
      </div>
      <div className="flex flex-wrap gap-2 mb-3">
        {presets.map((preset) => (
          <button
            key={preset.label}
            type="button"
            onClick={() => onPreset(preset.rows)}
            data-testid={`${testid}-preset-${preset.label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`}
            className="min-h-10 text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink border border-equine-inkMuted/15 px-3 py-2 rounded"
          >
            {preset.label}
          </button>
        ))}
      </div>
      <div className="text-sm text-equine-inkMuted leading-relaxed">
        Safe owner-facing shape:{" "}
        {section === "feeding"
          ? "{time, label, amount}"
          : "{time, label, duration, paddock}"}
      </div>
      {rows.length > 0 ? (
        <div className="mt-3 space-y-1" data-testid={`${testid}-preview`}>
          {rows.map((row, idx) => (
            <div key={`${idx}-${row.time || row.label}`} className="text-sm text-equine-inkMuted/85">
              {Object.entries(row).map(([k, v]) => `${k}: ${v}`).join(" · ")}
            </div>
          ))}
        </div>
      ) : (
        <div className="mt-3 text-sm text-equine-inkMuted">No schedule preset selected.</div>
      )}
    </div>
  );
};

// ---------------------------------------------------------------------
// Section editors. Each one shapes the PATCH body for /care-profile.
// ---------------------------------------------------------------------
const PROVIDER_CATEGORIES = ["vet", "farrier", "body_worker", "chiropractor", "massage", "acupuncturist", "saddle_fitter", "nutritionist", "dentist", "trainer", "other"];

// Allowlist keys we expose in the visibility policy UI per section. The
// backend rejects forbidden keys; this list is purely for ergonomics.
const POLICY_KEYS = {
  feeding:         ["grain_feed_type", "amount_value", "amount_unit", "schedule", "supplements"],
  hay_access:      ["access_type", "hay_type", "quantity_per_feeding"],
  turnout:         ["schedule", "pasture_paddock_assignment", "turnout_group"],
  riding_training: ["discipline", "current_level", "goals_short_term", "goals_long_term", "competition_goals"],
  equipment:       ["category", "label"],
};

const SCHEDULE_PRESETS = {
  feeding: [
    {
      label: "AM / PM Feed",
      rows: [
        { time: "AM", label: "Morning feed", amount: "standard" },
        { time: "PM", label: "Evening feed", amount: "standard" },
      ],
    },
    {
      label: "Three Meals",
      rows: [
        { time: "AM", label: "Breakfast", amount: "light" },
        { time: "Midday", label: "Lunch", amount: "light" },
        { time: "PM", label: "Dinner", amount: "standard" },
      ],
    },
  ],
  turnout: [
    {
      label: "AM Turnout",
      rows: [
        { time: "AM", label: "Morning turnout", duration: "4h", paddock: "assigned" },
      ],
    },
    {
      label: "Split Turnout",
      rows: [
        { time: "AM", label: "Morning turnout", duration: "3h", paddock: "assigned" },
        { time: "PM", label: "Afternoon turnout", duration: "2h", paddock: "assigned" },
      ],
    },
  ],
};

export default function CareLedgerTab({ horseId }) {
  const { user } = useAuth();
  const role = (user?.role || "").toLowerCase();
  const canEdit = MUTATOR_ROLES.has(role);

  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(true);
  const [drawer, setDrawer] = useState(null); // {kind: string, ...payload}
  const read=useCareRead(()=>{setData(null);setDrawer(null);},horseId);
  const location = useLocation();
  const openedRecovery = useRef(null);
  useEffect(() => {
    if (!data || !canEdit) return;
    const query = new URLSearchParams(location.search);
    const name = query.get("careDraft"), record = query.get("record");
    const target = `${horseId}:${name}:${record}`;
    if (!name || openedRecovery.current === target) return;
    const sectionNames = Object.keys(SECTION_LABELS);
    if (name === "profile" && sectionNames.includes(record)) setDrawer({ kind: record });
    else if (name === "provider") setDrawer({ kind: "provider_new" });
    else if (name === "visibility") setDrawer({ kind: "visibility_policy" });
    else if (name === "visibility_template") setDrawer({ kind: "visibility_template" });
    else if (name === "equipment") {
      const equipment = (data.equipment || []).find(item => item.id === record);
      if (!record || equipment) setDrawer({ kind: equipment ? "equipment_edit" : "equipment_new", equipment });
    } else if (name === "assignment") {
      const assignment = (data.service_providers || []).find(item => item.id === record);
      if (!record || assignment) setDrawer({ kind: assignment ? "assignment_edit" : "assignment_new", assignment });
    } else if (name === "alert_close") {
      const alert = (data.alerts_open || []).find(item => item.id === record);
      if (alert) setDrawer({ kind: "alert_close", alert });
    }
    openedRecovery.current = target;
  }, [data, canEdit, horseId, location.search]);

  const refetch = () => {
    setLoading(true);
    return read(`/horse-ledger/${horseId}`)
      .then((r) => { setData(r.data); setErr(null); })
      .catch((e) => setErr(e?.response?.data?.detail || "Could not load Care Ledger."))
      .finally(() => setLoading(false));
  };
  // C72: the server sends a "Care Ledger had" note only to barn management, who may dismiss it.
  const dismissLedgerNote = async (section, field) => {
    await api.post(`/horse-ledger/${horseId}/ledger-had/dismiss`, { section, field });
    // A quiet reload: the page keeps its place instead of showing the loading state. The dismiss is done either
    // way; a reload that fails falls back to the full one, never to "could not be dismissed".
    try {
      const r = await read(`/horse-ledger/${horseId}`);
      setData(r.data);
    } catch (e) {
      refetch();
    }
  };
  const renderTurnoutWithDismiss = (s) => renderTurnoutStructured(s, dismissLedgerNote);

  // WS-D4: when a queued daily check for this horse finishes sending, refetch
  // so the recent list shows it and the pending chip retires. Subscribed once
  // per horse; the count resets with the subscription.
  useEffect(() => {
    let synced = 0;
    return subscribeWriteQueue((q) => {
      const n = q.filter((x) => x.meta?.horse_id === horseId && x.state === "synced").length;
      if (n > synced) { synced = n; refetch(); }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [horseId]);

  useEffect(() => {
    let cancelled = false;
    read(`/horse-ledger/${horseId}`)
      .then((r) => { if (!cancelled) { setData(r.data); setErr(null); } })
      .catch((e) => { if (!cancelled) setErr(e?.response?.data?.detail || "Could not load Care Ledger."); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [horseId,read]);

  // FF-09-R009 / FF-08-R009: a link to this horse's care plan or care history lands on it once the ledger is first
  // shown, and stays on it while the sections above finish loading (hooks/useHashLanding.js). The sections are hidden
  // until `loading` ends, and React may draw between the data arriving and that. `shownOnce` stays true after that
  // first time: a later reload shows "Loading" again, and must not land again and move the reader.
  const ledgerShown = !!data && !loading;
  const [shownOnce, setShownOnce] = useState(false);
  useEffect(() => { if (ledgerShown) setShownOnce(true); }, [ledgerShown]);
  useHashLanding(shownOnce, LEDGER_SECTIONS);

  if (loading) return <div className="text-equine-inkMuted" data-testid="horse-ledger-loading">Loading Care Ledger…</div>;
  if (err) return <div className="text-equine-inkMuted" data-testid="horse-ledger-error">{err}</div>;
  if (!data) return null;

  const isOwner = data.view === "owner";
  // FF-08-R002 (QR-094): someone with turnout plan authority who is not a barn manager changes only the fields the
  // server names for this horse (today the turnout group and turnout location).
  const planOnly = !canEdit && !isOwner && data.plan_fields_editor === true;
  const planEdits = (section) => planOnly && (data.plan_fields?.[section] || []).length > 0;

  const openDrawer = (kind, extra = {}) => setDrawer({ kind, ...extra });
  const closeDrawer = () => setDrawer(null);

  return (
    <div id="care-plan" data-testid="horse-ledger-tab" className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <div className="label-eyebrow">Care Ledger</div>
          <div className="text-sm text-equine-inkMuted mt-1">
            {isOwner
              ? "Owner view — the full ledger. Everything recorded about your horse is here (FD-2026-09-09-28)."
              : canEdit
                ? "Staff view — full operational profile. Tap Edit on any section."
                : "Staff view — full operational profile."}
          </div>
        </div>
        {canEdit && !isOwner ? (
          <div className="flex flex-wrap items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => openDrawer("visibility_policy")}
              data-testid="horse-ledger-edit-visibility_policy"
              className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink border border-equine-inkMuted/15 px-3 py-1.5 rounded"
            >
              Owner Visibility
            </button>
            <button
              type="button"
              onClick={() => openDrawer("visibility_template")}
              data-testid="horse-ledger-edit-visibility_template"
              className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink border border-equine-inkMuted/15 px-3 py-1.5 rounded"
            >
              Barn Template
            </button>
          </div>
        ) : null}
      </div>

      {canEdit && !isOwner ? <ManagerPulse /> : null}

      {/* Feeding */}
      <SectionShell id="feeding" title={SECTION_LABELS.feeding}
                    canEdit={canEdit && !isOwner}
                    onEdit={() => openDrawer("feeding")}>
        <StructuredLegacyEnvelope envelope={data.feeding} renderStructured={renderFeedingStructured} />
      </SectionShell>

      {/* Hay & Hay Nets */}
      <SectionShell id="hay_access" title={SECTION_LABELS.hay_access}
                    canEdit={canEdit && !isOwner}
                    onEdit={() => openDrawer("hay_access")}>
        {data.hay_access?.structured ? (
          <>
            <KV label="Access type" value={data.hay_access.structured.access_type} />
            <KV label="Hay type" value={data.hay_access.structured.hay_type} />
            <KV label="Per feeding" value={data.hay_access.structured.quantity_per_feeding} />
            {Array.isArray(data.hay_access.structured.hay_nets) && (
              <KV label="Hay nets" value={`${data.hay_access.structured.hay_nets.length} configured`} />
            )}
          </>
        ) : (
          <KV label="Status" value="No structured hay profile yet." />
        )}
      </SectionShell>

      {/* Stall & Bedding — owners never see this section */}
      <SectionShell id="stall_bedding" title={SECTION_LABELS.stall_bedding}
                    canEdit={(canEdit && !isOwner) || planEdits("stall_bedding")}
                    onEdit={() => openDrawer("stall_bedding")}>
        {data.stall_bedding?.structured ? renderStallStructured(data.stall_bedding.structured, dismissLedgerNote) : (
          <KV label="Status" value="No structured bedding profile yet." />
        )}
      </SectionShell>

      {/* Turnout */}
      <SectionShell id="turnout" title={SECTION_LABELS.turnout}
                    canEdit={(canEdit && !isOwner) || planEdits("turnout")}
                    onEdit={() => openDrawer("turnout")}>
        <StructuredLegacyEnvelope envelope={data.turnout} renderStructured={renderTurnoutWithDismiss} />
      </SectionShell>

      {/* Handling & Behavior — owners never see this section */}
      <SectionShell id="handling_behavior" title={SECTION_LABELS.handling_behavior}
                    canEdit={canEdit && !isOwner}
                    onEdit={() => openDrawer("handling_behavior")}>
        {(
          <StructuredLegacyEnvelope envelope={data.handling_behavior} />
        )}
      </SectionShell>

      {/* Riding & Training */}
      <SectionShell id="riding_training" title={SECTION_LABELS.riding_training}
                    canEdit={canEdit && !isOwner}
                    onEdit={() => openDrawer("riding_training")}>
        <StructuredLegacyEnvelope envelope={data.riding_training} renderStructured={renderRidingTrainingStructured} />
      </SectionShell>

      {/* Equipment */}
      <SectionShell id="equipment" title="Equipment"
                    canEdit={canEdit && !isOwner}
                    onEdit={() => openDrawer("equipment_new")}>
        {Array.isArray(data.equipment) && data.equipment.length > 0 ? (
          <ul className="space-y-1.5">
            {data.equipment.map((eq) => (
              <li key={eq.id} className="flex items-center justify-between text-sm">
                <span className="text-equine-inkMuted">
                  {eq.category}{eq.label ? ` — ${eq.label}` : ""}
                  {eq.status && eq.status !== "active" ? (
                    <span className="ml-2 text-sm uppercase tracking-[0.06em] text-equine-inkMuted">
                      ({eq.status})
                    </span>
                  ) : null}
                </span>
                {canEdit && !isOwner ? (
                  <button
                    type="button"
                    onClick={() => openDrawer("equipment_edit", { equipment: eq })}
                    data-testid={`horse-ledger-equipment-edit-${eq.id}`}
                    className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink"
                  >
                    Edit
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <KV label="Status" value="No equipment recorded." />
        )}
        <HorseEquipmentLinks horseId={horseId} equipment={Array.isArray(data.equipment) ? data.equipment : []} />
      </SectionShell>

      {/* Service providers — staff and, under FD-2026-09-09-28, the owner see the same list */}
      <SectionShell id="service_providers" title="Service Providers"
                    canEdit={canEdit && !isOwner}
                    onEdit={() => openDrawer("provider_new")}>
        {Array.isArray(data.service_providers) && data.service_providers.length === 0 ? (
          <KV label="Status" value="No providers assigned yet." />
        ) : (
          <ul className="space-y-1.5">
            {(data.service_providers || []).map((sp, idx) => (
              <li key={sp.id || idx} className="text-sm text-equine-inkMuted/80 flex items-center justify-between">
                <span>{sp.category}{sp.name ? ` — ${sp.name}` : ""}</span>
                {canEdit && !isOwner && sp.id ? (
                  <button
                    type="button"
                    onClick={() => openDrawer("assignment_edit", { assignment: sp })}
                    data-testid={`horse-ledger-assignment-edit-${sp.id}`}
                    className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink"
                  >
                    Edit
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        )}
        {canEdit && !isOwner ? (
          <button
            type="button"
            onClick={() => openDrawer("assignment_new")}
            data-testid="horse-ledger-assignment-new"
            className="mt-3 text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink"
          >
            + Assign Provider to Horse
          </button>
        ) : null}
      </SectionShell>

      {/* Daily Checks — Phase HorseOps-1C. The owner reads them too (founder, 31 Oct 2026 15:21Z). */}
      {STAFF_ROLES.has(role) && !isOwner ? (
        <>
        {/* G1 A9 (D-V11): the horse's certificates; staff read, the owner or a provider adds */}
        <HorseDocumentsSection horseId={horseId} testid="staff-horse-documents" />
        <ProviderDocumentsList horseId={horseId} testid="staff-provider-documents" />
        {/* FF-26-R006: documents a provider handed to this person for this horse (hidden while there are none). */}
        <DocumentHandoffsReceived horseId={horseId} testid="staff-document-handoffs" />
        <DailyChecksSection
          horseId={horseId}
          checks={data.daily_checks_recent || []}
          currentUserId={user?.id}
          role={role}
          requiredExperience={data.handling_behavior?.structured?.required_staff_experience_level || null}
          callerExperience={user?.experience_level || null}
          onAddCheck={(type) => openDrawer("daily_check_new", { check_type: type })}
          onAmend={(check) => openDrawer("daily_check_amend", { check })}
        />
        </>
      ) : null}

      {/* Alerts — Phase HorseOps-1D. The owner reads them too (founder, 31 Oct 2026 15:21Z). */}
      {STAFF_ROLES.has(role) && !isOwner ? (
        <AlertsSection
          horseId={horseId}
          alerts={data.alerts_open || []}
          role={role}
          onTransition={() => refetch()}
        />
      ) : null}

      {/* G1 WS-E (ES-FEAT-CARE-016): reasoned care-plan changes with the prior values kept */}
      {STAFF_ROLES.has(role) && !isOwner ? (
        <CarePlanChangesPanel horseId={horseId} canEdit={canEdit} planOnly={planOnly} className="mt-6" />
      ) : null}

      {/* Owner transparency T3: notes kept from the owner live outside care notes; the server decides who reads them */}
      {!isOwner ? <StaffNotesPanel horseId={horseId} userId={user?.id} role={role} className="mt-6" /> : null}

      {canEdit && !isOwner ? <CareChecklistPanel horseId={horseId} /> : null}

      {/* History — Phase HorseOps-1D. The owner reads it too (founder, 31 Oct 2026 15:21Z). */}
      {STAFF_ROLES.has(role) && !isOwner ? (
        <div id="care-history"><HistorySection horseId={horseId} /></div>
      ) : null}

      {/* Owner requests — Phase HorseOps-1E. Manager/admin only. */}
      {MUTATOR_ROLES.has(role) && !isOwner ? (
        <OwnerRequestsSection horseId={horseId} />
      ) : null}

      {/* FF-11-R002/R007/R008: typed owner care requests. Barn management and the horse's trainer (the server's
          reads_all; a trainer the horse isn't assigned to gets the list's 404). Nothing shows while the switch is off. */}
      {(MANAGEMENT_ROLES.has(role) || role === "trainer") && !isOwner ? (
        <CareOwnerRequestsSection horseId={horseId} />
      ) : null}

      {drawer ? (
        <EditDrawerRouter
          drawer={drawer}
          horseId={horseId}
          data={data}
          onClose={closeDrawer}
          onSaved={() => { closeDrawer(); refetch(); }}
        />
      ) : null}
    </div>
  );
}

function ManagerPulse() {
  const [items, setItems] = useState([]);
  const [err, setErr] = useState(null);

  useEffect(() => {
    let cancelled = false;
    api.get("/horse-ledger/pulse/manager")
      .then((r) => {
        if (!cancelled) {
          setItems(Array.isArray(r.data?.items) ? r.data.items : []);
          setErr(null);
        }
      })
      .catch((e) => {
        if (!cancelled) setErr(e?.response?.data?.detail || "Could not load care pulse.");
      });
    return () => { cancelled = true; };
  }, []);

  if (err) {
    return (
      <div
        data-testid="horse-ledger-manager-pulse-error"
        className="rounded-lg border border-equine-inkMuted/15 bg-equine-inkMuted/5 px-4 py-3 text-sm text-equine-inkMuted"
      >
        {err}
      </div>
    );
  }
  if (!items.length) return null;

  return (
    <section
      data-testid="horse-ledger-manager-pulse"
      className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/35 p-4"
    >
      <div className="flex items-center justify-between gap-3 mb-3">
        <div>
          <div className="label-eyebrow">Manager Pulse</div>
          <div className="text-sm text-equine-inkMuted mt-1">
            Active care items by horse, sorted by severity and recency.
          </div>
        </div>
      </div>
      <div className="grid gap-2 md:grid-cols-2">
        {items.slice(0, 4).map((item) => (
          <div
            key={item.horse_id}
            data-testid={`horse-ledger-manager-pulse-${item.horse_id}`}
            className="rounded border border-equine-inkMuted/10 bg-equine-black/45 px-3 py-2"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="text-sm text-equine-inkMuted">{item.horse_name}</div>
              <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted">
                {item.top_severity}
              </div>
            </div>
            <div className="text-sm text-equine-inkMuted mt-1">
              {item.open_count} active · {item.urgent_count} urgent · {item.attention_count} attention
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------
// Drawer router — renders the right editor for the active drawer kind.
// All drawers POST/PATCH to backend; on success they refetch the tab.
// ---------------------------------------------------------------------
function EditDrawerRouter({ drawer, horseId, data, onClose, onSaved }) {
  // A plan-only editor (FF-08-R002) is offered just the plan fields the server named for the section.
  const planned = (section, fields) => (data.plan_fields_editor === true && data.view !== "owner"
    ? fields.filter((f) => (data.plan_fields?.[section] || []).includes(f.name)) : fields);
  if (drawer.kind === "alert_close") return <AlertCloseDrawer key={`${horseId}-${drawer.alert.id}`} horseId={horseId} alert={drawer.alert} onClose={onClose} onSaved={onSaved} />;
  if (drawer.kind === "feeding")
    return <CareProfileSectionDrawer key={`${horseId}-${drawer.kind}`} section="feeding" title="Feeding" eyebrow="Edit · Care Ledger"
              horseId={horseId} initial={data.feeding?.structured} onClose={onClose} onSaved={onSaved}
              fields={[
                { name: "grain_feed_type", kind: "text", label: "Grain / feed type" },
                { name: "amount_value", kind: "number", label: "Amount" },
                { name: "amount_unit", kind: "select", label: "Amount unit", options: ["lb", "kg", "scoop", "flake"] },
                { name: "schedule", kind: "schedule", label: "Schedule" },
                { name: "prep_instructions", kind: "textarea", label: "Prep instructions" },
                { name: "horse_preferences", kind: "textarea", label: "Horse preferences" },
                { name: "sensitivities", kind: "textarea", label: "Sensitivities" },
                { name: "staff_only_warnings", kind: "textarea", label: "Handling warnings" },
              ]}
            />;

  if (drawer.kind === "hay_access")
    return <CareProfileSectionDrawer key={`${horseId}-${drawer.kind}`} section="hay_access" title="Hay & Hay Nets" eyebrow="Edit · Care Ledger"
              horseId={horseId} initial={data.hay_access?.structured} onClose={onClose} onSaved={onSaved}
              fields={[
                { name: "access_type", kind: "select", label: "Access type", options: ["free_choice", "scheduled", "limited"] },
                { name: "hay_type", kind: "text", label: "Hay type" },
                { name: "quantity_per_feeding", kind: "text", label: "Per feeding" },
                { name: "quantity_value", kind: "number", label: "Quantity value" },
                { name: "quantity_unit", kind: "select", label: "Quantity unit", options: ["lb", "kg", "flake"] },
                { name: "source_location", kind: "text", label: "Source location" },
                { name: "allergy_restriction_notes", kind: "textarea", label: "Allergy / restriction notes" },
                { name: "slow_feeder_used", kind: "toggle", label: "Slow feeder used" },
                { name: "exception_notes", kind: "textarea", label: "Exception notes" },
              ]}
            />;

  if (drawer.kind === "stall_bedding")
    return <CareProfileSectionDrawer key={`${horseId}-${drawer.kind}`} section="stall_bedding" title="Stall & Bedding" eyebrow="Edit · Care Ledger"
              horseId={horseId} initial={data.stall_bedding?.structured} onClose={onClose} onSaved={onSaved}
              fields={planned("stall_bedding", [
                { name: "stall_number", kind: "text", label: "Stall number" },
                { name: "barn_aisle_section", kind: "text", label: "Aisle / section" },
                { name: "stall_type", kind: "select", label: "Stall type", options: ["box", "tie", "mare_motel"] },
                { name: "bedding_type", kind: "select", label: "Bedding type", options: ["shavings", "straw", "pellets", "rubber_mat", "other"] },
                { name: "bedding_depth_preference", kind: "text", label: "Bedding depth" },
                { name: "banked_bedding_required", kind: "toggle", label: "Banked bedding required" },
                { name: "dust_sensitivity", kind: "toggle", label: "Dust sensitivity" },
                { name: "stall_safety_notes", kind: "textarea", label: "Stall safety notes" },
                { name: "automatic_waterer_present", kind: "toggle", label: "Automatic waterer present" },
              ])}
            />;

  if (drawer.kind === "turnout")
    return <CareProfileSectionDrawer key={`${horseId}-${drawer.kind}`} section="turnout" title="Turnout" eyebrow="Edit · Care Ledger"
              horseId={horseId} initial={data.turnout?.structured} onClose={onClose} onSaved={onSaved}
              fields={planned("turnout", [
                { name: "schedule", kind: "schedule", label: "Schedule" },
                { name: "pasture_paddock_assignment", kind: "text", label: "Paddock / pasture" },
                { name: "turnout_group", kind: "text", label: "Turnout group" },
                { name: "buddies", kind: "text", label: "Buddies (comma-sep)" },
                { name: "avoid", kind: "text", label: "Avoid (comma-sep)" },
                { name: "grass_restrictions", kind: "textarea", label: "Grass restrictions" },
                { name: "weather_rules", kind: "textarea", label: "Weather rules" },
                { name: "required_apparel", kind: "text", label: "Required apparel" },
                { name: "injury_risk_notes", kind: "textarea", label: "Injury risk notes" },
                { name: "catching_notes", kind: "textarea", label: "Catching notes" },
              ])}
            />;

  if (drawer.kind === "handling_behavior")
    return <CareProfileSectionDrawer key={`${horseId}-${drawer.kind}`} section="handling_behavior" title="Behavior & Handling" eyebrow="Edit · Care Ledger"
              horseId={horseId} initial={data.handling_behavior?.structured} onClose={onClose} onSaved={onSaved}
              fields={[
                { name: "catching_notes", kind: "textarea", label: "Catching notes" },
                { name: "grooming_sensitivities", kind: "textarea", label: "Grooming sensitivities" },
                { name: "tacking_preferences", kind: "textarea", label: "Tacking preferences" },
                { name: "trailer_loading_notes", kind: "textarea", label: "Trailer loading notes" },
                { name: "clipping_notes", kind: "textarea", label: "Clipping notes" },
                { name: "injection_behavior", kind: "text", label: "Injection behavior" },
                { name: "farrier_behavior", kind: "text", label: "Farrier behavior" },
                { name: "vet_behavior", kind: "text", label: "Vet behavior" },
                { name: "known_risks", kind: "textarea", label: "Known risks" },
                { name: "required_staff_experience_level", kind: "select", label: "Required staff experience", options: ["novice", "intermediate", "experienced", "advanced"] },
              ]}
            />;

  if (drawer.kind === "riding_training")
    return <CareProfileSectionDrawer key={`${horseId}-${drawer.kind}`} section="riding_training" title="Riding & Training" eyebrow="Edit · Care Ledger"
              horseId={horseId} initial={data.riding_training?.structured} onClose={onClose} onSaved={onSaved}
              fields={[
                { name: "discipline", kind: "text", label: "Discipline" },
                { name: "current_level", kind: "text", label: "Current level" },
                { name: "goals_short_term", kind: "textarea", label: "Short-term goals" },
                { name: "goals_long_term", kind: "textarea", label: "Long-term goals" },
                { name: "weekly_work_plan", kind: "textarea", label: "Weekly work plan" },
                { name: "trainer_notes", kind: "textarea", label: "Trainer notes" },
                { name: "exercise_restrictions", kind: "textarea", label: "Exercise restrictions" },
                { name: "competition_goals", kind: "textarea", label: "Competition goals" },
              ]}
            />;

  if (drawer.kind === "equipment_new" || drawer.kind === "equipment_edit")
    return <EquipmentDrawer key={`${horseId}-${drawer.equipment?.id || "new"}`} horseId={horseId} mode={drawer.kind === "equipment_edit" ? "edit" : "new"}
              equipment={drawer.equipment} onClose={onClose} onSaved={onSaved} />;

  if (drawer.kind === "provider_new")
    return <ProviderDrawer horseId={horseId} onClose={onClose} onSaved={onSaved} />;

  if (drawer.kind === "assignment_new" || drawer.kind === "assignment_edit")
    return <AssignmentDrawer key={`${horseId}-${drawer.assignment?.id || "new"}`} horseId={horseId} mode={drawer.kind === "assignment_edit" ? "edit" : "new"}
              assignment={drawer.assignment} onClose={onClose} onSaved={onSaved} />;

  if (drawer.kind === "daily_check_new")
    return <DailyCheckDrawer horseId={horseId} mode="new"
              initialType={drawer.check_type} onClose={onClose} onSaved={onSaved} />;

  if (drawer.kind === "daily_check_amend")
    return <DailyCheckDrawer horseId={horseId} mode="amend"
              check={drawer.check} onClose={onClose} onSaved={onSaved} />;

  if (drawer.kind === "visibility_policy")
    return <VisibilityPolicyDrawer horseId={horseId} onClose={onClose} onSaved={onSaved} />;

  if (drawer.kind === "visibility_template")
    return <VisibilityTemplateDrawer onClose={onClose} />;

  return null;
}

// ---------------------------------------------------------------------
// Care-profile section drawer (feeding, hay_access, stall_bedding, etc.)
// Renders a field list from a config and PATCHes /care-profile.
// ---------------------------------------------------------------------
export function CareProfileSectionDrawer({ section, title, eyebrow, horseId, initial, fields, onClose, onSaved }) {
  const [form, setForm] = useState(() => {
    const init = {};
    for (const f of fields) {
      if (initial && initial[f.name] !== undefined && initial[f.name] !== null) {
        init[f.name] = initial[f.name];
      } else {
        init[f.name] = f.kind === "toggle" ? false : "";
      }
    }
    return init;
  });
  const [saving, setSaving] = useState(false);
  const editor = useCareEditor({ name: "profile", subjectId: horseId, recordId: section,
    form: form, setForm: setForm, onSuccess: () => onSaved(), label: "Care Ledger profile" });

  const [error, setError] = useState(null);

  const setField = (name, value) => setForm((prev) => ({ ...prev, [name]: value }));
  const setSchedulePreset = (rows) => setForm((prev) => ({ ...prev, schedule: rows }));

  const save = async () => {
    if (editor.disabled) return;
    setError(null);
    // Only send non-empty fields, so we don't clobber existing data with blanks.
    const payload = {};
    for (const f of fields) {
      const v = form[f.name];
      if (f.kind === "toggle") {
        // Always include toggle if it differs from initial false/undefined
        if (initial && typeof initial[f.name] === "boolean") {
          if (v !== initial[f.name]) payload[f.name] = v;
        } else if (v === true) {
          if (f.kind === "number" && !Number.isFinite(Number(v))) { setError(`${f.label} must be a number.`); return; }
        payload[f.name] = f.kind === "number" ? Number(v) : v;
        }
      } else if (v !== "" && v !== null && v !== undefined) {
        payload[f.name] = v;
      }
    }
    if (Object.keys(payload).length === 0) {
      setError("Make a change first, then save.");
      return;
    }
    setSaving(true);
    try {
      if (!await editor.execute("save", { [section]: payload })) return;
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Drawer open={true} title={title} eyebrow={eyebrow} onClose={() => editor.guardLeave(onClose)}
            onSave={save} saving={saving || editor.disabled} error={error}>
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      {fields.map((f) => {
        const testid = `horse-ledger-${section}-field-${f.name}`;
        if (f.name === "staff_only_warnings") return (
          <div key={f.name}>
            {String(initial?.[f.name] || "").trim() ? (  // text written while the field was staff-only, not new typing
              <p className="mb-2 rounded border border-equine-lilac/30 bg-equine-lilac/10 px-3 py-2 text-sm text-equine-ink"
                 role="note" data-testid="handling-warnings-move-banner">
                This field was once staff-only; the owner can now read it. Move anything the barn keeps from the owner
                into a staff note, then clear it here.
              </p>
            ) : null}
            <TextArea label={f.label} name={f.name} value={form[f.name]} onChange={setField} testid={testid} ownerReads horseId={horseId} />
          </div>
        );
        if (f.kind === "textarea") return <TextArea key={f.name} label={f.label} name={f.name} value={form[f.name]} onChange={setField} testid={testid} ownerReads horseId={horseId} />;
        if (f.kind === "select")   return <Select   key={f.name} label={f.label} name={f.name} value={form[f.name]} onChange={setField} options={f.options} testid={testid} />;
        if (f.kind === "toggle")   return <Toggle   key={f.name} label={f.label} name={f.name} value={!!form[f.name]} onChange={setField} testid={testid} />;
        if (f.kind === "schedule") return <SchedulePresetPicker key={f.name} section={section} value={form[f.name]} onPreset={setSchedulePreset} testid={testid} />;
        return <Field key={f.name} label={f.label} name={f.name} value={form[f.name]} onChange={setField} type={f.kind} testid={testid}
                      ownerReads={!f.kind || f.kind === "text"} horseId={horseId} />;
      })}
    </fieldset></Drawer>
  );
}

// ---------------------------------------------------------------------
// Equipment drawer (POST new / PATCH retire)
// ---------------------------------------------------------------------
function EquipmentDrawer({ horseId, mode, equipment, onClose, onSaved }) {
  const [form, setForm] = useState(() => ({
    category: equipment?.category || "saddle",
    label:    equipment?.label    || "",
    brand:    equipment?.brand    || "",
    size:     equipment?.size     || "",
    fit_notes: equipment?.fit_notes || "",
    status:   equipment?.status   || "active",
  }));
  const [saving, setSaving] = useState(false);
  const editor = useCareEditor({ name: "equipment", subjectId: horseId, recordId: equipment?.id || null,
    form: form, setForm: setForm, onSuccess: () => onSaved(), label: "Care Ledger equipment" });

  const [error, setError] = useState(null);
  const setField = (name, value) => setForm((p) => ({ ...p, [name]: value }));

  const save = async () => {
    if (editor.disabled) return;
    setError(null);
    setSaving(true);
    try {
      if (mode === "edit") {
        const payload = {};
        ["label", "brand", "size", "fit_notes", "status"].forEach((k) => {
          if (form[k] !== (equipment?.[k] ?? "")) payload[k] = form[k];
        });
        if (Object.prototype.hasOwnProperty.call(payload, "interval_days")) payload.interval_days = payload.interval_days === "" ? null : Number(payload.interval_days);
        if (Object.keys(payload).length === 0) {
          setError("Make a change first, then save.");
          setSaving(false);
          return;
        }
        if (!await editor.execute("update", payload)) return;
      } else {
        if (!form.category) { setError("category is required."); setSaving(false); return; }
        const payload = { category: form.category };
        ["label", "brand", "size", "fit_notes"].forEach((k) => {
          if (form[k]) payload[k] = form[k];
        });
        if (!await editor.execute("create", payload)) return;
      }
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Drawer open={true}
            title={mode === "edit" ? "Edit Equipment" : "Add Equipment"}
            eyebrow="Equipment · Care Ledger"
            onClose={() => editor.guardLeave(onClose)} onSave={save} saving={saving || editor.disabled} error={error}>
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      <Select label="Category" name="category" value={form.category} onChange={setField}
              options={["saddle", "bridle", "blanket", "boots", "halter", "bit", "girth", "other"]}
              testid="horse-ledger-equipment-field-category" />
      <Field  label="Label"    name="label"    value={form.label}    onChange={setField} testid="horse-ledger-equipment-field-label" />
      <Field  label="Brand"    name="brand"    value={form.brand}    onChange={setField} testid="horse-ledger-equipment-field-brand" />
      <Field  label="Size"     name="size"     value={form.size}     onChange={setField} testid="horse-ledger-equipment-field-size" />
      <TextArea label="Fit notes" name="fit_notes" value={form.fit_notes} onChange={setField} testid="horse-ledger-equipment-field-fit_notes" ownerReads horseId={horseId} />
      {mode === "edit" ? (
        <Select label="Status" name="status" value={form.status} onChange={setField}
                options={["active", "retired"]}
                testid="horse-ledger-equipment-field-status" />
      ) : null}
    </fieldset></Drawer>
  );
}

// ---------------------------------------------------------------------
// Service provider drawer (POST new). Assignment drawer below.
// ---------------------------------------------------------------------
function ProviderDrawer({ horseId, onClose, onSaved }) {
  const [form, setForm] = useState({ category: "vet", name: "", company: "", phone: "", email: "" });
  const [saving, setSaving] = useState(false);
  const editor = useCareEditor({ name: "provider", subjectId: horseId,
    form: form, setForm: setForm, onSuccess: () => onSaved(), label: "Care Ledger provider" });

  const [error, setError] = useState(null);
  const setField = (n, v) => setForm((p) => ({ ...p, [n]: v }));
  const save = async () => {
    if (editor.disabled) return;
    setError(null); setSaving(true);
    try {
      if (!form.category || !form.name) {
        setError("Category and name are required.");
        setSaving(false); return;
      }
      const payload = { category: form.category, name: form.name };
      ["company", "phone", "email"].forEach((k) => { if (form[k]) payload[k] = form[k]; });
      if (!await editor.execute("create", payload)) return;
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save.");
    } finally { setSaving(false); }
  };
  return (
    <Drawer open={true} title="Add Service Provider" eyebrow="Providers · Care Ledger"
            onClose={() => editor.guardLeave(onClose)} onSave={save} saving={saving || editor.disabled} error={error}>
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      <Select label="Category" name="category" value={form.category} onChange={setField}
              options={PROVIDER_CATEGORIES} testid="horse-ledger-provider-field-category" />
      <Field  label="Name"     name="name"     value={form.name}     onChange={setField} testid="horse-ledger-provider-field-name" />
      <Field  label="Company"  name="company"  value={form.company}  onChange={setField} testid="horse-ledger-provider-field-company" />
      <Field  label="Phone"    name="phone"    value={form.phone}    onChange={setField} testid="horse-ledger-provider-field-phone" />
      <Field  label="Email"    name="email"    value={form.email}    onChange={setField} type="email" testid="horse-ledger-provider-field-email" />
    </fieldset></Drawer>
  );
}

function AssignmentDrawer({ horseId, mode, assignment, onClose, onSaved }) {
  const [providers, setProviders] = useState([]);
  const [form, setForm] = useState(() => ({
    provider_id:   assignment?.provider_id || "",
    category:      assignment?.category    || "vet",
    interval_days: assignment?.interval_days ?? "",
    is_primary_for_horse: !!assignment?.is_primary_for_horse,
    notes:         assignment?.notes || "",
    status:        assignment?.status || "active",
  }));
  const [saving, setSaving] = useState(false);
  const editor = useCareEditor({ name: "assignment", subjectId: horseId, recordId: assignment?.id || null,
    form: form, setForm: setForm, onSuccess: () => onSaved(), label: "Care Ledger assignment" });

  const [error, setError] = useState(null);
  const setField = (n, v) => setForm((p) => ({ ...p, [n]: v }));

  // Load barn providers so the manager can pick one. We just refetch
  // the ledger and use its full provider catalog approximation, falling
  // back to "type the id" if the endpoint isn't there.
  useEffect(() => {
    let cancelled = false; const current = editor.capture();
    api.get(`/horse-ledger/${horseId}/provider-catalog`, editor.requestConfig).then((r) => {
      if (cancelled || !current()) return;
      const sp = Array.isArray(r.data?.items) ? r.data.items : [];
      setProviders(sp.filter((p) => p.id));
    }).catch(() => {});
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [horseId]);

  const save = async () => {
    if (editor.disabled) return;
    setError(null); setSaving(true);
    try {
      if (mode === "edit") {
        const fields = ["category", "interval_days", "is_primary_for_horse", "notes", "status"];
        const payload = {};
        fields.forEach((k) => {
          if (form[k] !== (assignment?.[k] ?? (k === "is_primary_for_horse" ? false : ""))) payload[k] = form[k];
        });
        // Ending a grant is the status alone (FF-06-R005: the server never refuses that body, even on a merged profile),
        // so an archive that changes nothing else doesn't also send the form's defaults, such as a missing category's "vet".
        const start = { category: assignment?.category || "vet", interval_days: assignment?.interval_days ?? "",
          is_primary_for_horse: !!assignment?.is_primary_for_horse, notes: assignment?.notes || "" };
        if (form.status === "archived" && "status" in payload && Object.keys(start).every((k) => form[k] === start[k])) {
          Object.keys(payload).forEach((k) => { if (k !== "status") delete payload[k]; });
        }
        if (Object.keys(payload).length === 0) {
          setError("Make a change first, then save."); setSaving(false); return;
        }
        if (!await editor.execute("update", payload)) return;
      } else {
        if (!form.provider_id) { setError("provider_id is required."); setSaving(false); return; }
        const payload = { provider_id: form.provider_id };
        if (form.category) payload.category = form.category;
        if (form.interval_days !== "" && form.interval_days !== null) payload.interval_days = Number(form.interval_days);
        if (form.is_primary_for_horse) payload.is_primary_for_horse = true;
        if (form.notes) payload.notes = form.notes;
        if (!await editor.execute("create", payload)) return;
      }
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save.");
    } finally { setSaving(false); }
  };

  return (
    <Drawer open={true}
            title={mode === "edit" ? "Edit Provider Assignment" : "Assign Provider"}
            eyebrow="Providers · Care Ledger"
            onClose={() => editor.guardLeave(onClose)} onSave={save} saving={saving || editor.disabled} error={error}>
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      {mode === "new" ? (
        providers.length > 0 ? (
          <Select label="Provider" name="provider_id" value={form.provider_id} onChange={setField}
                  options={providers.map((p) => p.id)}
                  testid="horse-ledger-assignment-field-provider_id" />
        ) : (
          <Field label="Provider id" name="provider_id" value={form.provider_id} onChange={setField}
                 placeholder="sp_..." testid="horse-ledger-assignment-field-provider_id" />
        )
      ) : null}
      <Select label="Category" name="category" value={form.category} onChange={setField}
              options={PROVIDER_CATEGORIES} testid="horse-ledger-assignment-field-category" />
      <Field label="Interval (days)" name="interval_days" value={form.interval_days} onChange={setField}
             type="number" testid="horse-ledger-assignment-field-interval_days" />
      <Toggle label="Primary for this horse" name="is_primary_for_horse"
              value={form.is_primary_for_horse} onChange={setField}
              testid="horse-ledger-assignment-field-is_primary_for_horse" />
      <TextArea label="Notes" name="notes" value={form.notes} onChange={setField}
                testid="horse-ledger-assignment-field-notes" ownerReads horseId={horseId} />
      {mode === "edit" ? (
        <Select label="Status" name="status" value={form.status} onChange={setField}
                options={["active", "archived"]}
                testid="horse-ledger-assignment-field-status" />
      ) : null}
    </fieldset></Drawer>
  );
}

// ---------------------------------------------------------------------
// Owner-visibility policy drawer. Toggle which safe keys per section
// owners are allowed to see. Forbidden keys are excluded from the UI;
// the backend will reject them anyway.
// ---------------------------------------------------------------------
function VisibilityPolicyDrawer({ horseId, onClose, onSaved }) {
  const [allow, setAllow] = useState({});
  const [saving, setSaving] = useState(false);
  const editor = useCareEditor({ name: "visibility", subjectId: horseId,
    form: { allow }, setForm: saved => setAllow(saved.allow || {}), onSuccess: () => onSaved(), label: "Care Ledger visibility" });

  const [error, setError] = useState(null);

  const toggleKey = (section, key) => setAllow((prev) => {
    const cur = new Set(prev[section] || []);
    if (cur.has(key)) cur.delete(key); else cur.add(key);
    return { ...prev, [section]: Array.from(cur) };
  });

  const save = async () => {
    if (editor.disabled) return;
    setError(null); setSaving(true);
    try {
      const sections = {};
      for (const [section, keys] of Object.entries(allow)) {
        if (keys && keys.length > 0) sections[section] = { allowlist: keys };
      }
      if (Object.keys(sections).length === 0) {
        setError("Pick at least one key to share with the owner."); setSaving(false); return;
      }
      if (!await editor.execute("save", { sections })) return;
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save.");
    } finally { setSaving(false); }
  };

  return (
    <Drawer open={true} title="Owner Visibility Policy"
            eyebrow="Privacy · Care Ledger"
            onClose={() => editor.guardLeave(onClose)} onSave={save} saving={saving || editor.disabled} error={error}>
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      <p className="text-sm text-equine-inkMuted leading-relaxed">
        Since 10 Sep 2026 (FD-2026-09-09-28) the horse&apos;s owner reads the
        full ledger; this policy no longer narrows what the owner sees. It
        still shapes the care snapshot handed to a new owner in a passport
        transfer.
      </p>
      {Object.entries(POLICY_KEYS).map(([section, keys]) => (
        <div key={section} className="border border-equine-inkMuted/10 rounded p-3"
             data-testid={`horse-ledger-policy-section-${section}`}>
          <div className="label-eyebrow text-sm mb-2">{SECTION_LABELS[section] || section}</div>
          <div className="space-y-1">
            {keys.map((k) => (
              <label key={k} className="flex items-center justify-between gap-3 text-sm py-1 cursor-pointer">
                <span className="text-equine-inkMuted/85">{k}</span>
                <input disabled={editor.busy || editor.pending || editor.locked}
                  type="checkbox"
                  checked={(allow[section] || []).includes(k)}
                  onChange={() => toggleKey(section, k)}
                  data-testid={`horse-ledger-policy-${section}-${k}`}
                  className="accent-equine-inkMuted"
                />
              </label>
            ))}
          </div>
        </div>
      ))}
    </fieldset></Drawer>
  );
}

export function VisibilityTemplateDrawer({ onClose }) {
  const [allow, setAllow] = useState({});
  const [saving, setSaving] = useState(false);
  const [templateReady, setTemplateReady] = useState(false);
  const editor = useCareEditor({ name: "visibility_template", subjectId: null, enabled: templateReady,
    form: { allow }, setForm: saved => setAllow(saved.allow || {}),
    // Apply sends the saved template, not the choices on screen, so choices not yet saved are still kept after it.
    retainOnSuccess: (_result, action) => action === "apply", onSuccess: (result, action) => setMessage(action === "apply" ? `Applied to ${result.applied_count ?? 0} horses.` : "Barn template saved."), label: "Care Ledger visibility template" });

  const read=editor.read;
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState(null);
  const [message, setMessage] = useState(null);

  useEffect(() => {
    let cancelled = false;
    read("/horse-ledger/templates/owner-visibility")
      .then((r) => {
        if (cancelled) return;
        const sections = r.data?.sections || {};
        const next = {};
        Object.entries(sections).forEach(([section, spec]) => {
          next[section] = Array.isArray(spec?.allowlist) ? spec.allowlist : [];
        });
        setAllow(next); setTemplateReady(true);
      })
      .catch(() => { if (!cancelled) setError("The existing template could not be loaded. Close and reopen before editing."); });
    return () => { cancelled = true; };
  }, [read]);

  const toggleKey = (section, key) => setAllow((prev) => {
    const cur = new Set(prev[section] || []);
    if (cur.has(key)) cur.delete(key); else cur.add(key);
    return { ...prev, [section]: Array.from(cur) };
  });

  const buildSections = () => {
    const sections = {};
    for (const [section, keys] of Object.entries(allow)) {
      if (keys && keys.length > 0) sections[section] = { allowlist: keys };
    }
    return sections;
  };

  const saveTemplate = async () => {
    if (editor.disabled) return;
    setError(null); setMessage(null); setSaving(true);
    try {
      const sections = buildSections();
      if (Object.keys(sections).length === 0) {
        setError("Pick at least one key for the barn template.");
        setSaving(false); return;
      }
      if (!await editor.execute("save", { sections })) return;
      setMessage("Barn template saved.");
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not save template.");
    } finally { setSaving(false); }
  };

  const applyTemplate = async () => {
    if (editor.disabled) return;
    setError(null); setMessage(null); setApplying(true);
    try {
      const r = await editor.execute("apply", {});
      if (!r) return;
      setMessage(`Applied to ${r.data?.applied_count ?? 0} horses.`);
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not apply template.");
    } finally { setApplying(false); }
  };

  return (
    <Drawer open={true} title="Barn Visibility Template"
            eyebrow="Privacy · Care Ledger"
            onClose={() => editor.guardLeave(onClose)} onSave={saveTemplate}
            saving={saving || editor.disabled} error={error}
            saveLabel={saving ? "Saving…" : "Save Template"}>
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      <p className="text-sm text-equine-inkMuted leading-relaxed">
        Set the default owner-visible fields for this barn, then apply it
        across the horse roster. The server still rejects staff-only keys
        and writes one per-horse policy row so owner reads stay unchanged.
      </p>
      {message ? (
        <div
          data-testid="horse-ledger-template-message"
          className="text-sm text-equine-inkMuted border border-equine-inkMuted/20 bg-equine-inkMuted/5 px-3 py-2 rounded"
        >
          {message}
        </div>
      ) : null}
      {Object.entries(POLICY_KEYS).map(([section, keys]) => (
        <div key={section} className="border border-equine-inkMuted/10 rounded p-3"
             data-testid={`horse-ledger-template-section-${section}`}>
          <div className="label-eyebrow text-sm mb-2">{SECTION_LABELS[section] || section}</div>
          <div className="space-y-1">
            {keys.map((k) => (
              <label key={k} className="flex items-center justify-between gap-3 text-sm py-1 cursor-pointer">
                <span className="text-equine-inkMuted/85">{k}</span>
                <input disabled={editor.busy || editor.pending || editor.locked}
                  type="checkbox"
                  checked={(allow[section] || []).includes(k)}
                  onChange={() => toggleKey(section, k)}
                  data-testid={`horse-ledger-template-${section}-${k}`}
                  className="accent-equine-inkMuted"
                />
              </label>
            ))}
          </div>
        </div>
      ))}
      <button
        type="button"
        onClick={applyTemplate}
        disabled={applying || saving || editor.disabled}
        data-testid="horse-ledger-template-apply-all"
        className="w-full text-sm tracking-[0.06em] uppercase text-equine-inkMuted border border-equine-inkMuted/25 bg-equine-inkMuted/10 hover:bg-equine-inkMuted/15 px-3 py-2 rounded disabled:opacity-40"
      >
        {applying ? "Applying…" : "Apply Saved Template to All Horses"}
      </button>
    </fieldset></Drawer>
  );
}



// =====================================================================
// Phase HorseOps-1C — Daily Checks section + drawer.
// Staff-only. Owner UI never receives this surface; the backend also
// returns `daily_checks_recent: []` for owners.
// =====================================================================

const QUICK_ACTIONS = [
  { type: "feed",    label: "Feed Given" },
  { type: "hay",     label: "Hay Checked" },
  { type: "hay_net", label: "Hay Net Refilled" },
  { type: "water",   label: "Water Checked" },
  { type: "bedding", label: "Bedding Checked" },
];

const StatusBadge = ({ status }) => {
  // Approved EquineSync palette only, with muted non-red status treatment.
  const tone = ({
    ok:              "border-equine-lilac text-equine-inkMuted",
    needs_attention: "border-equine-inkMuted text-equine-ink",
    missed:          "border-equine-clay text-equine-clay",
    not_applicable:  "border-equine-inkMuted/15 text-equine-inkMuted",
  })[status] || "border-equine-inkMuted/15 text-equine-inkMuted";
  return (
    <span
      className={`text-sm tracking-[0.06em] uppercase px-2 py-0.5 rounded border ${tone}`}
      data-testid={`daily-check-status-${status}`}
    >
      {STATUS_LABELS[status] || status}
    </span>
  );
};

const fmtWhen = (iso) => fmtDateTime(iso); // G1 A17: shared, date-only safe
// FD11 (founder, 10 Nov 2026): a provider's words an owner released follow the horse. Words a previous owner
// released say so, by role only and never whether a guardian acted for a minor.
export const sharedByLabel = (words) => {
  if (words?.shared_by === "previous_owner") return `Shared by a previous owner${words.approved_at ? ` on ${fmtDate(words.approved_at)}` : ""}`;
  return `Shared by ${words?.acting_for_minor ? "the owner's guardian" : "the owner"}`;
};

// FF-39-R003: while a horse's daily checks are open, ask for its key, and again whenever the connection comes back, so a
// check recorded after the connection drops can still be stored encrypted. One that gets no key is asked for by the save.
function useDailyCheckKey(horseId) {
  useEffect(() => {
    const ask = () => { prepareDailyCheckKey(horseId); };
    ask();
    window.addEventListener("online", ask);
    return () => window.removeEventListener("online", ask);
  }, [horseId]);
}

function DailyChecksSection({ horseId, checks, currentUserId, role, requiredExperience, callerExperience, onAddCheck, onAmend }) {
  // FF-39-R003: asked for while the page is open online, so a check recorded after the signal drops is still saved.
  useDailyCheckKey(horseId);
  const canAmend = (c) => MANAGEMENT_ROLES.has(role) || c?.checked_by_user_id === currentUserId;
  const EXP_RANK = { novice: 0, intermediate: 1, experienced: 2, advanced: 3 };
  const bypassesGate = MANAGEMENT_ROLES.has(role);
  const callerRank = EXP_RANK[callerExperience || "novice"] ?? 0;
  const requiredRank = requiredExperience ? (EXP_RANK[requiredExperience] ?? null) : null;
  const isBlocked = !bypassesGate && requiredRank !== null && callerRank < requiredRank;
  return (
    <section
      data-testid="horse-ledger-section-daily_checks"
      className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4"
    >
      <div className="flex items-center justify-between mb-3">
        <div className="label-eyebrow">Daily Checks</div>
        <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted" data-testid="owner-reads-section">
          The owner can read these
        </span>
      </div>

      {/* Experience-gate banner — calm disabled state when blocked. */}
      {isBlocked ? (
        <div
          data-testid="daily-check-experience-block"
          className="mb-3 text-sm text-equine-inkMuted border border-equine-inkMuted/20 bg-equine-inkMuted/5 px-3 py-2 rounded"
        >
          This horse requires{" "}
          <span className="uppercase tracking-[0.16em] text-equine-inkMuted/90">
            {requiredExperience}
          </span>{" "}
          experience for operational checks. General notes are still available.
        </div>
      ) : null}

      {/* Quick-action chips */}
      <div className="flex flex-wrap gap-2 mb-4">
        {QUICK_ACTIONS.map((a) => {
          const disabled = isBlocked && a.type !== "general";
          return (
            <button
              key={a.type}
              type="button"
              disabled={disabled}
              onClick={disabled ? undefined : () => onAddCheck(a.type)}
              data-testid={`daily-check-quick-${a.type}`}
              className={`min-h-11 text-sm tracking-[0.06em] uppercase border px-3 py-2.5 rounded transition-colors ${
                disabled
                  ? "border-equine-inkMuted/10 bg-equine-inkMuted/0 text-equine-inkMuted opacity-40 cursor-not-allowed"
                  : "border-equine-inkMuted/25 bg-equine-inkMuted/5 text-equine-inkMuted/90 hover:bg-equine-inkMuted/10"
              }`}
            >
              {a.label}
            </button>
          );
        })}
        <button
          type="button"
          onClick={() => onAddCheck("general")}
          data-testid="daily-check-quick-general"
          className="min-h-11 text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink border border-equine-inkMuted/15 px-3 py-2.5 rounded transition-colors"
        >
          + Note
        </button>
      </div>

      {/* WS-D4: unsent, sending, not-saved and held items for this horse, then the held-for-review list */}
      <PendingWrites kinds={["daily_check", "daily_check_amend"]} horseId={horseId} testid="daily-check-pending" />
      <SyncConflictsCard horseId={horseId} title="Held for Review" />

      {/* Recent list */}
      {checks.length === 0 ? (
        <div className="text-sm text-equine-inkMuted italic"
             data-testid="daily-check-empty">
          No checks recorded yet today. Tap a chip above to record one.
        </div>
      ) : (
        <ul className="space-y-1.5">
          {checks.map((c) => (
            <li key={c.id}
                data-testid={`daily-check-row-${c.id}`}
                className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-sm py-2.5 border-b border-equine-inkMuted/5 last:border-b-0">
              <div className="flex flex-wrap items-center gap-2 sm:gap-3 min-w-0">
                <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted min-w-[68px]">
                  {CHECK_TYPE_LABELS[c.check_type] || c.check_type}
                </span>
                <StatusBadge status={c.status} />
                <span className="text-equine-inkMuted/75 text-sm">
                  {c.ai_care_review ? "Report recorded " : ""}{fmtWhen(c.checked_at)}
                </span>
                {c.notes ? (
                  <span className="basis-full sm:basis-auto text-equine-inkMuted text-sm break-words"
                        data-testid={`daily-check-notes-${c.id}`}>
                    · {c.notes}
                  </span>
                ) : null}
                {c.ai_care_review && <details className="basis-full text-sm" data-testid={`daily-check-ai-review-${c.id}`}>
                  <summary>Reviewed transcript and original care plan</summary>
                  <p>This item was individually confirmed. It did not complete a task or record medication administration. Later amendments do not replace this original review.</p>
                  <p className="font-semibold mt-2">Original Reported Action</p><p>{c.ai_care_review.actual_snapshot?.notes}</p><p>Actual care time was not recorded or inferred from the transcript.</p>
                  <p className="font-semibold mt-2">Plan at Confirmation</p><CarePlanSnapshot plan={c.ai_care_review.planned_snapshot} />
                </details>}
              </div>
              {canAmend(c) ? (
                <button
                  type="button"
                  onClick={() => onAmend(c)}
                  data-testid={`daily-check-amend-${c.id}`}
                  className="self-start sm:self-auto min-h-11 px-3 text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink border border-equine-inkMuted/10 rounded"
                >
                  Amend
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------
// Drawer: create / amend a daily check.
// On amend, only `status` / `notes` / `payload` go through.
// ---------------------------------------------------------------------
// The held check's words (#1700, the lead's word 7883259487), as #1888's held-save exit words its three answers.
const heldCheckSentAlready = (button) => `This check was already sent or dismissed on this device, so ${button} `
  + "can't send it again. Check whether it is on the ledger.";
const HELD_CHECK_USE_EXIT = "Use Check Recorded Check to see whether this check is on the ledger.";
const HELD_CHECK_ANSWERS = {
  saved: "Saved: this check is on the ledger. Clearing the held check keeps it.",
  not_saved: "Not saved: this check is not on the ledger. Clearing the held check discards it; you can record it "
    + "again.",
  not_confirmed: "Not confirmed: this check went to staff review as a possible duplicate, or its outcome isn't "
    + "known. Check the ledger before recording it again. Clearing the held check leaves the ledger as it is.",
};
const HELD_CHECK_CLEARED = {
  saved: "Held check cleared. The check stays on the ledger.",
  not_saved: "Held check cleared. That check was not recorded; you can record it again.",
  not_confirmed: "Held check cleared. Check the ledger before you record it again.",
};
const HELD_CHECK_UNANSWERED = "The held check could not be checked. Try again.";

export function DailyCheckDrawer({ horseId, mode, initialType, check, onClose, onSaved }) {
  const { user } = useAuth();
  const isAmend = mode === "amend";
  const seedType = isAmend ? check?.check_type : (initialType || "general");
  const seedStatus = isAmend ? (check?.status || "ok") : "ok";
  const seedNotes = isAmend ? (check?.notes || "") : "";

  const [checkType] = useState(seedType);
  const [status,  setStatus]  = useState(seedStatus);
  const [notes,   setNotes]   = useState(seedNotes);
  // The form's payload as it opens: an amendment's from the check it amends.
  const seedPayload = () => {
    const seed = isAmend ? (check?.payload || {}) : {};
    return {
      hay_net:    seed.hay_net    || {},
      hay_access: seed.hay_access || {},
      water:      seed.water      || {},
      feed:       seed.feed       || {},
      bedding:    seed.bedding    || {},
      general:    seed.general    || {},
    };
  };
  const [payload, setPayload] = useState(seedPayload);
  const [saving, setSaving] = useState(false);
  const [error,  setError]  = useState(null);
  const [submissionId, setSubmissionId] = useState(null);
  const [submission, setSubmission] = useState(null);
  // The held check (#1700, the lead's word 7883259487): a restored command this device's queue already sent or
  // dismissed can't be sent again, so the drawer asks the server what is known of it and clears it (#1888's exit).
  const [sentAlready, setSentAlready] = useState(false);
  const [heldAnswer, setHeldAnswer] = useState(null);
  const [heldFailure, setHeldFailure] = useState(null);
  const [heldWorking, setHeldWorking] = useState(false);
  const [recoveryEpoch, setRecoveryEpoch] = useState(0);
  // FF-39-R003: the queue stores this check encrypted under its horse's key, asked for while the drawer is open online.
  useDailyCheckKey(horseId);
  const draftContext = { adapter: "care_daily_check", subject_id: horseId, record_id: isAmend ? check?.id : null,
    source_version: isAmend ? (check?.amended_at || "original") : `check_type:${seedType}` };
  const resetForm = () => {
    setStatus(seedStatus); setNotes(seedNotes); setPayload(seedPayload());
    setSubmission(null); setSubmissionId(null);
  };
  const recovery = useProtectedDraft({ adapter: draftContext.adapter, subjectId: horseId,
    recordId: draftContext.record_id, sourceVersion: draftContext.source_version, resetToken: recoveryEpoch,
    value: { check_type: checkType, status, notes, payload, submission_id: submissionId, submission },
    onLock: () => { setNotes(""); setPayload({ hay_net: {}, hay_access: {}, water: {}, feed: {}, bedding: {}, general: {} }); onClose(); },
    label: "Daily care check", onSubmit: () => save(), canSubmit: !sentAlready,
    onRestore: (draft) => {
      setStatus(draft.status || seedStatus); setNotes(draft.notes || ""); if (draft.payload) setPayload(draft.payload);
      setSubmissionId(draft.submission_id || null); setSubmission(draft.submission || null);
      setSentAlready(Boolean(draft.submission?.id) && queueRetired(draft.submission.id));
    },
    onDiscard: resetForm });
  const askHeld = async (clear) => {
    setHeldWorking(true); setHeldFailure(null);
    try {
      const { data } = await api.post("/recovery-drafts/held-save", { ...draftContext, clear });
      if (!HELD_CHECK_ANSWERS[data?.change] || typeof data?.cleared !== "boolean") throw new Error("unanswered");
      if (!data.cleared) { setHeldAnswer(data.change); return; }
      // Cleared on the server: the draft reopens empty, and so does the form.
      setRecoveryEpoch((n) => n + 1); resetForm(); setSentAlready(false); setHeldAnswer(null); setError(null);
      toast.success(HELD_CHECK_CLEARED[data.change]);
      if (data.change === "saved") onSaved();
    } catch (failure) {
      const detail = failure?.response?.data?.detail;
      setHeldFailure((typeof detail === "string" && detail) || detail?.message || HELD_CHECK_UNANSWERED);
    } finally { setHeldWorking(false); }
  };

  const setPL = (section, key, value) =>
    setPayload((p) => ({ ...p, [section]: { ...p[section], [key]: value } }));

  const renderPayloadFields = () => {
    if (checkType === "hay_net") return (
      <>
        <Field label="Nets checked" name="nets_checked" type="number"
               value={payload.hay_net.nets_checked} onChange={(_, v) => setPL("hay_net", "nets_checked", v)}
               testid="daily-check-payload-hay_net-nets_checked" />
        <Field label="Nets refilled" name="nets_refilled" type="number"
               value={payload.hay_net.nets_refilled} onChange={(_, v) => setPL("hay_net", "nets_refilled", v)}
               testid="daily-check-payload-hay_net-nets_refilled" />
        <Field label="Hay net id (optional)" name="hay_net_id"
               value={payload.hay_net.hay_net_id} onChange={(_, v) => setPL("hay_net", "hay_net_id", v)}
               testid="daily-check-payload-hay_net-hay_net_id" />
      </>
    );
    if (checkType === "hay") return (
      <>
        <Toggle label="Free-choice available" name="free_choice_available"
                value={!!payload.hay_access.free_choice_available}
                onChange={(_, v) => setPL("hay_access", "free_choice_available", v)}
                testid="daily-check-payload-hay_access-free_choice_available" />
        <TextArea label="Exception (if any)" name="exception"
                  value={payload.hay_access.exception}
                  onChange={(_, v) => setPL("hay_access", "exception", v)}
                  testid="daily-check-payload-hay_access-exception" ownerReads horseId={horseId} />
      </>
    );
    if (checkType === "water") return (
      <>
        <Toggle label="Bucket OK" name="bucket_ok"
                value={!!payload.water.bucket_ok}
                onChange={(_, v) => setPL("water", "bucket_ok", v)}
                testid="daily-check-payload-water-bucket_ok" />
        <Toggle label="Automatic waterer OK" name="automatic_waterer_ok"
                value={!!payload.water.automatic_waterer_ok}
                onChange={(_, v) => setPL("water", "automatic_waterer_ok", v)}
                testid="daily-check-payload-water-automatic_waterer_ok" />
        <Toggle label="Refilled" name="refilled"
                value={!!payload.water.refilled}
                onChange={(_, v) => setPL("water", "refilled", v)}
                testid="daily-check-payload-water-refilled" />
      </>
    );
    if (checkType === "feed") return (
      <>
        <Toggle label="Feed given" name="given"
                value={!!payload.feed.given}
                onChange={(_, v) => setPL("feed", "given", v)}
                testid="daily-check-payload-feed-given" />
        <Field label="Missed reason" name="missed_reason"
               value={payload.feed.missed_reason}
               onChange={(_, v) => setPL("feed", "missed_reason", v)}
               testid="daily-check-payload-feed-missed_reason" ownerReads horseId={horseId} />
        <Field label="Amount" name="amount_value" type="number"
               value={payload.feed.amount_value}
               onChange={(_, v) => setPL("feed", "amount_value", v)}
               testid="daily-check-payload-feed-amount_value" />
        <Select label="Amount unit" name="amount_unit"
                value={payload.feed.amount_unit}
                onChange={(_, v) => setPL("feed", "amount_unit", v)}
                options={["lb", "kg", "scoop", "flake"]}
                testid="daily-check-payload-feed-amount_unit" />
      </>
    );
    if (checkType === "bedding") return (
      <>
        <Select label="Condition" name="condition"
                value={payload.bedding.condition}
                onChange={(_, v) => setPL("bedding", "condition", v)}
                options={["clean", "damp", "soiled"]}
                testid="daily-check-payload-bedding-condition" />
        <Toggle label="Top-off needed" name="top_off_needed"
                value={!!payload.bedding.top_off_needed}
                onChange={(_, v) => setPL("bedding", "top_off_needed", v)}
                testid="daily-check-payload-bedding-top_off_needed" />
        <Toggle label="Full strip needed" name="full_strip_needed"
                value={!!payload.bedding.full_strip_needed}
                onChange={(_, v) => setPL("bedding", "full_strip_needed", v)}
                testid="daily-check-payload-bedding-full_strip_needed" />
      </>
    );
    return (
      <TextArea label="Observation" name="observation"
                value={payload.general.observation}
                onChange={(_, v) => setPL("general", "observation", v)}
                testid="daily-check-payload-general-observation" ownerReads horseId={horseId} />
    );
  };

  const cleanedPayload = useCallback(() => {
    const out = {};
    const candidate = {
      hay_net:    checkType === "hay_net" ? payload.hay_net    : null,
      hay_access: checkType === "hay"     ? payload.hay_access : null,
      water:      checkType === "water"   ? payload.water      : null,
      feed:       checkType === "feed"    ? payload.feed       : null,
      bedding:    checkType === "bedding" ? payload.bedding    : null,
      general:    checkType === "general" ? payload.general    : null,
    };
    for (const [section, sub] of Object.entries(candidate)) {
      if (!sub) continue;
      const filtered = {};
      for (const [k, v] of Object.entries(sub)) {
        if (v === "" || v === null || v === undefined) continue;
        filtered[k] = v;
      }
      if (Object.keys(filtered).length > 0) out[section] = filtered;
    }
    return out;
  }, [checkType, payload]);

  // WS-D4 (FD-2026-09-20-06): the write joins the shared queue. It shows as
  // unsent until the server confirms, retries on its own, is idempotent on
  // its client id, and a same-window duplicate is held for review rather
  // than written twice. A 4xx stays visible with its reason.
  const save = async () => {
    // A command this device already sent or dismissed can't be sent again; the Held check region is the way on.
    if (sentAlready) { setError(HELD_CHECK_USE_EXIT); return false; }
    setError(null); setSaving(true);
    try {
      let command = submission;
      if (!command) {
        const commandId = submissionId || globalThis.crypto?.randomUUID?.() || `care-${Date.now()}-${Math.random().toString(36).slice(2)}`;
        const body = { status, client_write_id: commandId };
        if (notes) body.notes = notes;
        const pl = cleanedPayload();
        if (Object.keys(pl).length > 0) body.payload = pl;
        if (isAmend) body.base_amended_at = check?.amended_at || null;
        else { body.check_type = checkType; body.checked_at = new Date().toISOString(); }
        command = { id: commandId, kind: isAmend ? "daily_check_amend" : "daily_check",
          path: `/horse-ledger/${horseId}/daily-checks${isAmend ? `/${check.id}` : ""}`, body };
      }
      await recovery.preserve({ check_type: checkType, status, notes, payload, submission_id: command.id, submission: command });
      setSubmissionId(command.id); setSubmission(command);
      const label = `${CHECK_TYPE_LABELS[checkType] || checkType} check${isAmend ? " amendment" : ""}`;
      // Stored encrypted (FF-39-R003): the form's own draft is let go only once the queue has the check.
      await enqueueWrite(command.kind, { id: command.id, method: isAmend ? "patch" : "post", path: command.path,
        body: command.body, meta: { horse_id: horseId, ...(isAmend ? { check_id: check?.id } : {}), label } });
      await recovery.complete();
      onSaved();
      return true;
    } catch (e) {
      if (e?.code && e.code === SUBMISSION_RETIRED) setSentAlready(true);
      setError(e?.message || "Could not queue the daily check.");
      return false;
    } finally { setSaving(false); }
  };

  return (
    <Drawer
      open={true}
      eyebrow={isAmend ? "Amend · Daily Check" : "New · Daily Check"}
      title={CHECK_TYPE_LABELS[checkType] || "Daily Check"}
      onClose={() => recovery.guardLeave(onClose)} onSave={save} saving={saving} error={error}
      saveLabel={isAmend ? "Save Amendment" : "Record Check"}
    >
      <RecoveryStatus recovery={recovery} />
      {submission && !sentAlready && (
        <p role="status">This check is awaiting a durable queue handoff. Retry uses the same recorded details.</p>
      )}
      {submission && sentAlready && (
        <div role="region" aria-labelledby="daily-check-held-title" data-testid="daily-check-held"
          className="rounded-lg border border-equine-hairline p-3 mb-3 text-sm">
          <div id="daily-check-held-title" className="label-eyebrow mb-1">Held Check</div>
          <p className="text-equine-ink">{heldCheckSentAlready(isAmend ? "Save Amendment" : "Record Check")}</p>
          {/* Always there and empty until an answer, so a screen reader announces the answer written into it. */}
          <p role="status" className={heldAnswer ? "text-equine-ink mt-2" : undefined}>
            {heldAnswer ? HELD_CHECK_ANSWERS[heldAnswer] : ""}
          </p>
          {heldFailure && <p role="alert" className="text-equine-ink mt-2">{heldFailure}</p>}
          <div className="flex gap-2 mt-2">
            <button type="button" className="btn-secondary" disabled={heldWorking} onClick={() => askHeld(false)}>
              Check Recorded Check
            </button>
            {heldAnswer && (
              <button type="button" className="btn-secondary" disabled={heldWorking} onClick={() => askHeld(true)}>
                Clear Held Check
              </button>
            )}
          </div>
        </div>
      )}
      <fieldset disabled={saving || Boolean(submission)}>
      <Select label="Status" name="status" value={status} onChange={(_, v) => setStatus(v)}
              options={["ok", "needs_attention", "missed", "not_applicable"]}
              testid="daily-check-drawer-status" />
      {renderPayloadFields()}
      <TextArea label="Notes"
                name="notes" value={notes} onChange={(_, v) => setNotes(v)}
                testid="daily-check-drawer-notes" rows={3} ownerReads horseId={horseId} />
      </fieldset>
    </Drawer>
  );
}


// =====================================================================
// Phase HorseOps-1D — Alerts + History sections.
// Staff-only. Owner UI never sees these surfaces; the backend also
// returns `alerts_open: []` and 403s on the history endpoint for owners.
// =====================================================================

const ALERT_TYPE_LABELS = {
  feed:    "Feed",
  hay:     "Hay",
  hay_net: "Hay net",
  water:   "Water",
  bedding: "Bedding",
  general: "General",
};

const SEVERITY_LABELS = {
  info:      "Info",
  attention: "Attention",
  urgent:    "Urgent",
};

const ALERT_STATUS_LABELS = {
  open:         "Open",
  acknowledged: "Acked",
  closed:       "Closed",
};

const SeverityBadge = ({ severity }) => {
  // Approved EquineSync palette only. No red/orange warning wash here.
  const tone = ({
    info:      "border-equine-lilac text-equine-inkMuted",
    attention: "border-equine-inkMuted text-equine-ink",
    urgent:    "border-equine-clay text-equine-clay",
  })[severity] || "border-equine-inkMuted/15 text-equine-inkMuted";
  return (
    <span
      className={`text-sm tracking-[0.06em] uppercase px-2 py-0.5 rounded border ${tone}`}
      data-testid={`alert-severity-${severity}`}
    >
      {SEVERITY_LABELS[severity] || severity}
    </span>
  );
};

const AlertStatusPill = ({ status }) => (
  <span
    className="text-sm tracking-[0.06em] uppercase px-1.5 py-0.5 rounded bg-equine-inkMuted/10 text-equine-inkMuted"
    data-testid={`alert-status-${status}`}
  >
    {ALERT_STATUS_LABELS[status] || status}
  </span>
);

function AlertsSection({ horseId, alerts, role, onTransition }) {
  const [drawer, setDrawer] = useState(null); // { alert, mode }

  // Severity counters.
  const counts = alerts.reduce((acc, a) => {
    acc[a.severity] = (acc[a.severity] || 0) + 1;
    return acc;
  }, {});

  const transition = async (alert_id, body) => {
    try {
      await api.patch(`/horse-ledger/${horseId}/alerts/${alert_id}`, body);
      onTransition();
    } catch (e) {
      console.error("alert transition failed", e); // eslint-disable-line no-console
    }
  };

  return (
    <section
      data-testid="horse-ledger-section-alerts"
      className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4"
    >
      <div className="flex items-center justify-between mb-3">
        <div className="label-eyebrow">Alerts</div>
        <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted" data-testid="owner-reads-section">
          The owner can read these
        </span>
      </div>

      {/* Severity counter chips */}
      <div className="flex flex-wrap gap-2 mb-4">
        {["urgent", "attention", "info"].map((sev) => (
          <span
            key={sev}
            data-testid={`alerts-severity-counter-${sev}`}
            className="text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/20 bg-equine-inkMuted/5 text-equine-inkMuted/85 px-3 py-1.5 rounded"
          >
            {counts[sev] || 0} {SEVERITY_LABELS[sev]}
          </span>
        ))}
      </div>

      {alerts.length === 0 ? (
        <div
          data-testid="alerts-empty"
          className="text-sm text-equine-inkMuted italic"
        >
          No active alerts.
        </div>
      ) : (
        <ul className="space-y-1.5">
          {alerts.map((a) => (
            <li
              key={a.id}
              data-testid={`alert-row-${a.id}`}
              className="flex items-center justify-between gap-3 text-sm py-1.5 border-b border-equine-inkMuted/5 last:border-b-0"
            >
              <div className="flex items-center gap-3 min-w-0 flex-wrap">
                <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted min-w-[64px]">
                  {ALERT_TYPE_LABELS[a.alert_type] || a.alert_type}
                </span>
                <SeverityBadge severity={a.severity} />
                <AlertStatusPill status={a.status} />
                {a.occurrence_count > 1 ? (
                  <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted"
                        data-testid={`alert-count-${a.id}`}>
                    ×{a.occurrence_count}
                  </span>
                ) : null}
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {a.status === "open" ? (
                  <button
                    type="button"
                    onClick={() => transition(a.id, { status: "acknowledged" })}
                    data-testid={`alert-ack-${a.id}`}
                    className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink"
                  >
                    Ack
                  </button>
                ) : null}
                {a.status !== "closed" ? (
                  <button
                    type="button"
                    onClick={() => setDrawer({ alert: a, mode: "close" })}
                    data-testid={`alert-close-${a.id}`}
                    className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink"
                  >
                    Close
                  </button>
                ) : MANAGEMENT_ROLES.has(role) ? (
                  <button
                    type="button"
                    onClick={() => transition(a.id, { status: "open" })}
                    data-testid={`alert-reopen-${a.id}`}
                    className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted hover:text-equine-ink"
                  >
                    Reopen
                  </button>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      )}

      {drawer ? (
        <AlertCloseDrawer
          horseId={horseId}
          alert={drawer.alert}
          onClose={() => setDrawer(null)}
          onSaved={() => { setDrawer(null); onTransition(); }}
        />
      ) : null}
    </section>
  );
}

function AlertCloseDrawer({ horseId, alert, onClose, onSaved }) {
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const editor = useCareEditor({ name: "alert_close", subjectId: horseId, recordId: alert.id,
    form: { note }, setForm: saved => setNote(saved.note || ""), onSuccess: () => onSaved(), label: "Care Ledger alert close" });

  const [error, setError] = useState(null);
  const save = async () => {
    if (editor.disabled) return;
    setError(null); setSaving(true);
    try {
      const body = { status: "closed" };
      if (note) body.resolution_note = note;
      if (!await editor.execute("close", body)) return;
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not close alert.");
    } finally { setSaving(false); }
  };
  return (
    <Drawer
      open={true}
      eyebrow="Resolve · Alert"
      title={`Close ${ALERT_TYPE_LABELS[alert.alert_type] || alert.alert_type}`}
      onClose={() => editor.guardLeave(onClose)}
      onSave={save}
      saving={saving || editor.disabled}
      error={error}
      saveLabel="Close Alert"
    >
      <CareEditorStatus editor={editor} /><fieldset disabled={saving || editor.busy || editor.pending || editor.locked}>
      <TextArea
        label="Resolution note"
        name="resolution_note"
        value={note}
        onChange={(_, v) => setNote(v)}
        testid="alert-close-resolution_note"
        rows={4}
        ownerReads
        horseId={horseId}
      />
    </fieldset></Drawer>
  );
}

const HISTORY_PAGE = 50;

export function HistorySection({ horseId }) {
  const [items, setItems] = useState(null);
  const [error, setError] = useState(null);
  const [more, setMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreFailed, setMoreFailed] = useState(false);
  useEffect(() => {
    let cancelled = false;
    api.get(`/horse-ledger/${horseId}/history`, { params: { limit: HISTORY_PAGE } })
      .then((r) => { if (!cancelled) { setItems(r.data.items || []); setMore((r.data.items || []).length >= HISTORY_PAGE); } })
      .catch((e) => { if (!cancelled) setError(e?.response?.data?.detail || "Could not load history."); });
    return () => { cancelled = true; };
  }, [horseId]);
  // Daily checks fill a page in days; an older visit, and what an owner shared on it, stays reachable.
  const showMore = async () => {
    setLoadingMore(true); setMoreFailed(false);
    try {
      const r = await api.get(`/horse-ledger/${horseId}/history`, { params: { limit: HISTORY_PAGE, before: items[items.length - 1].ts } });
      const older = r.data.items || [];
      setItems((current) => [...current, ...older]);
      setMore(older.length >= HISTORY_PAGE);
    } catch {
      setMoreFailed(true);
    } finally {
      setLoadingMore(false);
    }
  };

  return (
    <section
      data-testid="horse-ledger-section-history"
      className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4"
    >
      <div className="flex items-center justify-between mb-3">
        <div className="label-eyebrow">History</div>
        <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted" data-testid="owner-reads-section">
          The owner can read these
        </span>
      </div>
      {error ? (
        <div className="text-sm text-equine-inkMuted" data-testid="history-error">{error}</div>
      ) : items === null ? (
        <div className="text-sm text-equine-inkMuted italic" data-testid="history-loading">Loading…</div>
      ) : items.length === 0 ? (
        <div className="text-sm text-equine-inkMuted italic" data-testid="history-empty">No history yet.</div>
      ) : (
        <ul className="space-y-1">
          {items.map((it, idx) => (
            <li
              key={`${it.entry_type}-${it.id || idx}-${it.ts}`}
              data-testid={`history-entry-${it.entry_type}-${it.id || idx}`}
              className={`flex items-center gap-3 text-sm py-1 border-b border-equine-inkMuted/5 last:border-b-0${it.shared_words ? " flex-wrap" : ""}`}
            >
              <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted min-w-[80px]">
                {it.entry_type === "daily_check" ? "Check"
                  : it.entry_type === "alert"       ? "Alert"
                  : it.entry_type === "provider_visit" ? "Visit"
                  : "Audit"}
              </span>
              <span className="text-equine-inkMuted/80 truncate">
                {it.entry_type === "daily_check"
                  ? `${CHECK_TYPE_LABELS[it.check_type] || it.check_type} · ${it.status}`
                  : it.entry_type === "alert"
                  ? `${ALERT_TYPE_LABELS[it.alert_type] || it.alert_type} · ${SEVERITY_LABELS[it.severity] || it.severity} · ${it.status}`
                  : it.entry_type === "provider_visit"
                  ? [visitBy(it), it.category, (it.services || []).join(", "),
                     it.follow_up?.due_date ? `Follow up by ${it.follow_up.due_date}` : ""].filter(Boolean).join(" · ")
                  : `${it.section}.${it.action}`}
              </span>
              <span className="ml-auto text-sm text-equine-inkMuted shrink-0">
                {fmtDateTime(it.ts)}
              </span>
              {it.shared_words && (
                <div className="basis-full space-y-0.5 pb-1 text-equine-ink" data-testid={`history-shared-words-${it.id}`}>
                  {it.shared_words.service_performed && <div className="break-words">{it.shared_words.service_performed}</div>}
                  {it.shared_words.remaining_work && <div className="break-words">Still to do: {it.shared_words.remaining_work}</div>}
                  {it.shared_words.notes && <div className="whitespace-pre-wrap break-words">{it.shared_words.notes}</div>}
                  <div className="text-sm text-equine-inkMuted">{sharedByLabel(it.shared_words)}</div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {more && (
        <div className="mt-2 flex items-center gap-3 flex-wrap">
          <button type="button" className="btn-secondary min-h-11" disabled={loadingMore} onClick={showMore} data-testid="history-show-more">
            {loadingMore ? "Loading..." : "Show More"}
          </button>
          {moreFailed && <span className="text-sm text-equine-clay" role="status" data-testid="history-more-error">Could not load more history.</span>}
        </div>
      )}
    </section>
  );
}



// =====================================================================
// Phase HorseOps-1E — manager/admin owner-requests panel.
// =====================================================================
function OwnerRequestsSection({ horseId }) {
  const [items, setItems] = useState(null);
  const [form, setForm] = useState({ requestId: "", status: "" });
  const editor = useCareEditor({ name: "owner_status", subjectId: horseId, form, setForm, label: "Owner request status", onLock: () => setItems(null), onSuccess: () => refetch() });
  const [error, setError] = useState(null);
  const [busy, setBusy]   = useState(null);

  const read=editor.read;
  const refetch = useCallback(() => {
    return read(`/horse-ledger/${horseId}/owner-service-requests`)
      .then((r) => { setItems(r.data.items || []); setError(null); })
      .catch((e) => setError(e?.response?.data?.detail || "Could not load."));
  }, [horseId,read]);
  useEffect(() => { refetch(); }, [refetch]);

  const setStatus = async (rid, status) => {
    if (editor.disabled) return;
    setBusy(rid);
    try {
      if (!await editor.execute("update", { request_id: rid, status })) return;
      await refetch();
    } catch { setError("The status change could not be confirmed. Check its saved action before retrying."); } finally { setBusy(null); }
  };

  return (
    <section
      data-testid="horse-ledger-section-owner_requests"
      className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4"
    >
      <div className="flex items-center justify-between mb-3">
        <div className="label-eyebrow">Owner Requests</div>
        <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted">
          Manager + admin
        </span>
      </div>
      <CareEditorStatus editor={editor} />
      {error ? (
        <div className="text-sm text-equine-inkMuted" data-testid="owner-requests-error">{error}</div>
      ) : items === null ? (
        <div className="text-sm text-equine-inkMuted italic" data-testid="owner-requests-loading">Loading…</div>
      ) : items.length === 0 ? (
        <div className="text-sm text-equine-inkMuted italic" data-testid="owner-requests-empty">No owner requests yet.</div>
      ) : (
        <ul className="space-y-2">
          {items.map((r) => (
            <li
              key={r.id}
              data-testid={`staff-owner-request-row-${r.id}`}
              className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-sm py-1.5 border-b border-equine-inkMuted/5 last:border-b-0"
            >
              <div className="min-w-0">
                <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted">
                  {r.request_type} · {r.preferred_contact}
                </div>
                <div className={r.message ? "text-equine-inkMuted/85 truncate" : "text-equine-inkMuted/85 break-words"}>{r.message || (r.sender_deleted_at && CARE_MESSAGE_REMOVED)}</div>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <select
                  value={form.requestId === r.id ? form.status : r.status}
                  disabled={Boolean(busy) || editor.busy || editor.locked || Boolean(editor.pending)}
                  onChange={(e) => setForm({ requestId: r.id, status: e.target.value })}
                  data-testid={`staff-owner-request-status-mutator-${r.id}`}
                  className="bg-equine-black/60 border border-equine-inkMuted/15 rounded px-2 py-1 text-sm text-equine-inkMuted"
                >
                  <option value="new">New</option>
                  <option value="in_progress">In progress</option>
                  <option value="resolved">Resolved</option>
                </select>
                {form.requestId === r.id && <button type="button" className="btn-secondary" disabled={editor.disabled || Boolean(busy)} onClick={() => setStatus(form.requestId, form.status)}>Save Status</button>}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}


// =====================================================================
// FF-11-R002/R004/R007/R008 — typed owner care requests, barn side.
// =====================================================================
// Barn management, or the trainer assigned to the horse, reads every request on it, cancels one with a reason, writes
// to the person who asked and records the end-of-dates review (core/care_owner_requests.py reads_all). Every route
// answers 404 while CARE_OWNER_REQUESTS_ENABLED is off, and the list does to anyone it doesn't serve: nothing shows.
const REQUEST_FIELD = "min-h-11 w-full bg-equine-black/60 border border-equine-inkMuted/15 rounded px-3 py-2 text-sm text-equine-inkMuted";
const RELATIONS = { owner: "Owner", trainer: "Trainer", barn_management: "Barn management", assigned_care_staff: "Assigned care staff" };
const UNCONFIRMED = "nothing is sent again on its own";

export function CareOwnerRequestsSection({ horseId }) {
  const [list, setList] = useState({ state: "loading", items: [] });
  const [retry, setRetry] = useState(0);
  // A lock (another person, role or barn) clears what was shown; an answer from before it is never applied.
  const scope = useOperationalContext(() => setList({ state: "locked", items: [] }));
  const { capture, requestConfig } = scope;
  const reads = useRef(0);
  useEffect(() => {
    const order = ++reads.current, current = capture();
    (async () => {
      try {
        const { data } = await api.get(careRequestsPath(horseId), requestConfig);
        if (!current() || order !== reads.current) return;
        const items = listFor(data, horseId);
        setList(items ? { state: "on", items } : { state: "failed", items: [] });
      } catch (error) {
        if (current() && order === reads.current) setList({ state: answeredOff(error) ? "off" : "failed", items: [] });
      }
    })();
  }, [horseId, retry, capture, requestConfig]);
  const replace = (next) => setList((now) => ({ ...now, items: now.items.map((item) => (item.id === next.id ? next : item)) }));
  if (list.state !== "on" && list.state !== "failed") return null;
  return (
    <section data-testid="horse-ledger-section-care_owner_requests" className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
        <div className="label-eyebrow">Owner Care Requests</div>
        <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted">Barn management + the horse's trainer</span>
      </div>
      {list.state === "failed" ? (
        <p role="alert" className="text-sm text-equine-inkMuted">Owner care requests could not be loaded. Try again in a moment.</p>
      ) : list.items.length === 0 ? (
        <div className="text-sm text-equine-inkMuted italic">No owner care requests for this horse.</div>
      ) : (
        <ul className="space-y-3">
          {list.items.map((item) => <BarnCareRequestRow key={item.id} item={item} horseId={horseId} scope={scope} onReplaced={replace} />)}
        </ul>
      )}
      <button type="button" className="btn-secondary min-h-11 mt-3" onClick={() => setRetry((n) => n + 1)}>
        {list.state === "failed" ? "Try Again" : "Refresh Requests"}
      </button>
    </section>
  );
}

function BarnCareRequestRow({ item, horseId, scope, onReplaced }) {
  const [panel, setPanel] = useState(null);   // "cancel" | "review" | "message"
  const [notice, setNotice] = useState("");
  const { messages, show, hide } = useRequestMessages(horseId, item.id, scope);
  const open = item.status === "submitted";
  const reviewDue = open && item.temporary_state?.review_required === true;
  const openPanel = (name) => { setNotice(""); setPanel(name); };
  const done = (next, words) => { setPanel(null); setNotice(words); if (next) onReplaced(next); };
  return (
    <li data-testid={`barn-care-request-${item.id}`} className="space-y-2 py-2 border-b border-equine-inkMuted/5 last:border-b-0">
      <CareOwnerRequestDetails item={item} audience="barn" />
      {notice && <p role="status" className="text-sm">{notice}</p>}
      {/* Reading the request's messages stays open beside any panel: it is how an unclear send is seen to have gone. */}
      <div className="flex flex-wrap gap-2">
        {!panel && open && <button type="button" className="btn-secondary min-h-11" onClick={() => openPanel("cancel")}>Cancel Request</button>}
        {!panel && reviewDue && <button type="button" className="btn-secondary min-h-11" onClick={() => openPanel("review")}>Record the End Review</button>}
        {!panel && !item.sender_deleted && <button type="button" className="btn-secondary min-h-11" onClick={() => openPanel("message")}>Message the Person Who Asked</button>}
        <button type="button" className="btn-secondary min-h-11" onClick={messages ? hide : show}>{messages ? "Hide Messages" : "Messages About This Request"}</button>
      </div>
      {panel === "cancel" && <CancelCareRequest item={item} horseId={horseId} scope={scope} onClose={() => setPanel(null)}
        onDone={(next) => done(next, "The request was cancelled.")} />}
      {panel === "review" && <EndReviewCareRequest item={item} horseId={horseId} scope={scope} onClose={() => setPanel(null)}
        onDone={(next) => done(next, "The end review was recorded.")} />}
      {panel === "message" && <MessageCareRequester item={item} horseId={horseId} scope={scope}
        onClose={(unclear) => { setPanel(null); if (unclear) setNotice(UNCLEAR_CLOSED); }}
        onSent={() => { done(null, "Message sent."); if (messages) show(); }} />}
      {messages && <RequestMessages state={messages} viewerId={scope.user?.id} />}
    </li>
  );
}

// One explicit POST about a request; the answer is applied only in the context it was asked in, and never twice.
function useRequestCommand(scope) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const run = async (work, failure) => {
    if (gate.current || scope.locked) return;
    const current = scope.capture();
    gate.current = true; setBusy(true); setError("");
    try { await work(current); } catch (e) { if (current()) setError(failure(e)); }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  return { busy, error, setError, run };
}

function CancelCareRequest({ item, horseId, scope, onDone, onClose }) {
  const [reason, setReason] = useState("");
  const command = useRequestCommand(scope);
  const submit = (event) => {
    event.preventDefault();
    if (!reason.trim()) { command.setError("A reason is required to cancel a request."); return; }
    command.run(async (current) => {
      const { data } = await api.post(requestPath(horseId, item.id, "/cancel"), { reason: reason.trim() }, scope.requestConfig);
      if (!current()) return;
      if (!isRequestFor(data?.request, horseId, item.id)) throw new Error("The answer did not confirm the cancellation.");
      onDone(data.request);
    }, (e) => (refused(e) ? serverText(e, "The request was not cancelled.")
      : `The cancellation could not be confirmed. Refresh the requests to see where it stands; ${UNCONFIRMED}.`));
  };
  return (
    <form onSubmit={submit} className="space-y-2" aria-label="Cancel this request">
      <label className="block text-sm text-equine-inkMuted">{item.sender_deleted ? "Reason" : "Reason (the person who asked sees it)"}
        <textarea value={reason} maxLength={500} rows={3} disabled={command.busy} className={`${REQUEST_FIELD} mt-1`} onChange={(e) => setReason(e.target.value)} />
      </label>
      <p className="text-sm text-equine-inkMuted">Cancelling closes the request for good.</p>
      {command.error && <p role="alert" className="text-sm text-equine-clay">{command.error}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn-secondary min-h-11" disabled={command.busy || scope.locked}>{command.busy ? "Cancelling…" : "Cancel the Request"}</button>
        <button type="button" className="btn-secondary min-h-11" disabled={command.busy} onClick={onClose}>Keep It Open</button>
      </div>
    </form>
  );
}

function EndReviewCareRequest({ item, horseId, scope, onDone, onClose }) {
  const [outcome, setOutcome] = useState("");
  const [note, setNote] = useState("");
  const command = useRequestCommand(scope);
  const submit = (event) => {
    event.preventDefault();
    if (!outcome) { command.setError("Choose what followed the end of the dates."); return; }
    if (!note.trim()) { command.setError(item.sender_deleted ? "A note is required." : "A note is required. The person who asked sees it."); return; }
    command.run(async (current) => {
      const { data } = await api.post(requestPath(horseId, item.id, "/end-review"), { outcome, note: note.trim() }, scope.requestConfig);
      if (!current()) return;
      if (!isRequestFor(data?.request, horseId, item.id)) throw new Error("The answer did not confirm the review.");
      onDone(data.request);
    }, (e) => (refused(e) ? serverText(e, "The review was not recorded.")
      : `The review could not be confirmed. Refresh the requests to see where it stands; ${UNCONFIRMED}.`));
  };
  return (
    <form onSubmit={submit} className="space-y-2" aria-label="Record the end review">
      <fieldset disabled={command.busy} className="space-y-1">
        <legend className="text-sm text-equine-inkMuted">After the end of the dates</legend>
        {Object.entries(END_REVIEW_OUTCOMES).map(([value, label]) => (
          <label key={value} className="flex items-center gap-2 min-h-11 text-sm">
            <input type="radio" name={`end-review-${item.id}`} checked={outcome === value} onChange={() => setOutcome(value)} /> {label}
          </label>
        ))}
      </fieldset>
      <label className="block text-sm text-equine-inkMuted">{item.sender_deleted ? "Note" : "Note (the person who asked sees it)"}
        <textarea value={note} maxLength={500} rows={3} disabled={command.busy} className={`${REQUEST_FIELD} mt-1`} onChange={(e) => setNote(e.target.value)} />
      </label>
      <p className="text-sm text-equine-inkMuted">Recording the review changes no care plan, and the request's status stays as it is.</p>
      {command.error && <p role="alert" className="text-sm text-equine-clay">{command.error}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn-secondary min-h-11" disabled={command.busy || scope.locked}>{command.busy ? "Saving…" : "Record the Review"}</button>
        <button type="button" className="btn-secondary min-h-11" disabled={command.busy} onClick={onClose}>Close</button>
      </div>
    </form>
  );
}

// Closing the message panel with a send that was never confirmed: what the row says afterwards.
const UNCLEAR_CLOSED = "The last message may have been sent. Open Messages About This Request to see what was sent before writing again.";

function MessageCareRequester({ item, horseId, scope, onSent, onClose }) {
  const [draft, setDraft] = useState({ state: "loading" });
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState(null);
  const [body, setBody] = useState("");
  // While a send's answer is unclear: its request_id and exact input, checked through the message receipt before a
  // resend is offered, and sent again only by a click.
  const [attempt, setAttempt] = useState(null);
  const command = useRequestCommand(scope);
  const { capture, requestConfig } = scope;
  useEffect(() => {
    const current = capture();
    setDraft({ state: "loading" });
    (async () => {
      try {
        const { data } = await api.get(requestPath(horseId, item.id, "/messages/draft"), requestConfig);
        if (!current()) return;
        if (data?.care_owner_request_id !== item.id || !Array.isArray(data?.contacts)) throw new Error("The draft could not be read.");
        const ids = data.contacts.map((c) => c.user_id);
        setDraft({ state: "ready", subject: data.subject, contacts: data.contacts, version: data.recipient_context_version,
                   suggested: (data.suggested_recipient_ids || []).filter((id) => ids.includes(id)) });
        setSelected((now) => (now === null ? (data.suggested_recipient_ids || []).filter((id) => ids.includes(id)) : now.filter((id) => ids.includes(id))));
      } catch (e) {
        // A refusal is the server's answer (a lessee's request, say: its messages are held), so it offers no Try Again.
        if (current()) setDraft(refused(e) ? { state: "refused", text: serverText(e, "A message about this request can't be started here.") }
          : { state: "failed", text: "The message draft could not be loaded. Try again in a moment." });
      }
    })();
  }, [horseId, item.id, reload, capture, requestConfig]);
  const chosen = selected || [];
  const post = (next) => command.run(async (current) => {
    setAttempt({ ...next, checked: false });
    try {
      const { data } = await api.post(requestPath(horseId, item.id, "/messages"), { ...next.payload, request_id: next.request_id }, requestConfig);
      if (!current()) return;
      if (!data?.id) throw new Error("The answer did not confirm the message.");
      onSent();
    } catch (e) {
      if (!current()) return;
      if (refused(e) && e?.response?.data?.detail?.code !== "command_pending") {
        setAttempt(null);
        command.setError(serverText(e, "The message was not sent."));
        if (e?.response?.status === 409) setReload((n) => n + 1);   // contacts changed since the draft: read them again
      } else {
        command.setError(refused(e) ? serverText(e, "This send is already being made.")
          : `We couldn't confirm the message was sent. Check it before sending again; ${UNCONFIRMED}.`);
      }
    }
  }, () => `We couldn't confirm the message was sent. Check it before sending again; ${UNCONFIRMED}.`);
  const send = (event) => {
    event.preventDefault();
    if (attempt || draft.state !== "ready") return;
    if (!chosen.length) { command.setError("Choose who the message goes to."); return; }
    if (!body.trim()) { command.setError("Write the message before sending."); return; }
    post({ request_id: newRequestId(), payload: { selected_recipient_ids: chosen, recipient_context_version: draft.version, body: body.trim() } });
  };
  const check = () => command.run(async (current) => {
    try {
      const { data } = await api.get(`/messages/send-receipts/${encodeURIComponent(attempt.request_id)}`, requestConfig);
      if (!current()) return;
      if (data?.state === "completed" && data?.result?.id) { onSent(); return; }
      if (data?.state === "rejected") { setAttempt(null); command.setError(data.message || "The send was declined."); return; }
      command.setError(data?.message || "The send outcome is not yet confirmed.");
    } catch (e) {
      if (!current()) return;
      if (answeredOff(e)) {
        setAttempt((now) => ({ ...now, checked: true }));
        command.setError("No send was recorded with this reference yet. You can send it again: it keeps the same reference, so it is never sent twice.");
      } else command.setError(refused(e) ? serverText(e, "The check was refused.") : "The check could not be completed. Check again in a moment; nothing was sent again.");
    }
  }, () => "The check could not be completed. Check again in a moment; nothing was sent again.");
  const resend = () => { if (attempt?.checked) post({ request_id: attempt.request_id, payload: attempt.payload }); };
  const held = command.busy || Boolean(attempt) || scope.locked;
  const toggle = (id) => setSelected((now) => ((now || []).includes(id) ? now.filter((value) => value !== id) : [...(now || []), id]));
  if (draft.state !== "ready") return (
    <div className="space-y-2">
      {draft.state === "loading" ? <p role="status" className="text-sm">Loading the message draft…</p>
        : <p role="alert" className="text-sm text-equine-clay">{draft.text}</p>}
      <div className="flex flex-wrap gap-2">
        {draft.state === "failed" && <button type="button" className="btn-secondary min-h-11" onClick={() => setReload((n) => n + 1)}>Try Again</button>}
        <button type="button" className="btn-secondary min-h-11" onClick={() => onClose(false)}>Close</button>
      </div>
    </div>
  );
  return (
    <form onSubmit={send} className="space-y-2" aria-label="Message the person who asked">
      <p className="text-sm">Subject: {draft.subject}</p>
      <fieldset disabled={held} className="space-y-1">
        <legend className="text-sm text-equine-inkMuted">Send to</legend>
        {draft.contacts.length === 0 && <p className="text-sm text-equine-inkMuted">No current care contact can be messaged about this horse.</p>}
        {draft.contacts.map((c) => (
          <label key={c.user_id} className="flex items-center gap-2 min-h-11 text-sm">
            <input type="checkbox" checked={chosen.includes(c.user_id)} onChange={() => toggle(c.user_id)} />
            <span>{c.name} · {RELATIONS[c.relation] || String(c.relation || "contact").replace(/_/g, " ")}
              {draft.suggested.includes(c.user_id) ? " · reaches the person who asked" : ""}
              {c.through_guardian ? ` · you message their guardian: ${(c.required_guardians || []).map((p) => p.name).join(", ")}` : ""}</span>
          </label>
        ))}
        <label className="block text-sm text-equine-inkMuted">Message
          <textarea value={body} maxLength={2000} rows={4} className={`${REQUEST_FIELD} mt-1`} onChange={(e) => setBody(e.target.value)} />
        </label>
      </fieldset>
      <p className="text-sm text-equine-inkMuted">Nothing is stored until you send. A sent message is kept in Messages, linked to this request.</p>
      {command.error && <p role="alert" className="text-sm text-equine-clay">{command.error}</p>}
      <div className="flex flex-wrap gap-2">
        {!attempt && <button type="submit" className="btn-secondary min-h-11" disabled={command.busy || scope.locked}>{command.busy ? "Sending…" : "Send Message"}</button>}
        {attempt && <button type="button" className="btn-secondary min-h-11" disabled={command.busy || scope.locked} onClick={check}>Check the Message</button>}
        {attempt?.checked && <button type="button" className="btn-secondary min-h-11" disabled={command.busy || scope.locked} onClick={resend}>Send It Again</button>}
        {/* Close is always offered once nothing is in flight; an unclear send says so on the row when it closes. */}
        <button type="button" className="btn-secondary min-h-11" disabled={command.busy} onClick={() => onClose(Boolean(attempt))}>Close</button>
      </div>
    </form>
  );
}
