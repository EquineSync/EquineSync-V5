import ReceiptIntakeReview from "./ReceiptIntakeReview";
import AiExtractionFailure from "./AiExtractionFailure";
import InventorySourceObservation from "./InventorySourceObservation";
import { hasCurrentQuantity, inventoryReviewFields, isObservedInventorySource } from "../lib/aiInventoryReview";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { eligibleBarnContexts } from "./BarnSwitcher";
import { normalizeStaffDirectory, staffNameById } from "../lib/staffDirectory";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import MigrationSourceReview from "./onboarding/MigrationSourceReview";
import { asksVetName } from "./CertificateVetName";
import BarnWalkCarePanel from "./BarnWalkCarePanel";
import { MigrationInboxNote, MigrationInboxPicker, inboxBoundary, inboxOffer, inboxSearchable, useMigrationInbox } from "./onboarding/MigrationInbox";
import MigrationManualImport from "./onboarding/MigrationManualImport";
import { connectionProblem, errorText, importRequestId, typeLabel } from "../lib/inboxGmail";

const TYPES = [["care_evidence", "Care instructions — photo, CSV or text"], ["invoice", "Invoice"], ["service_invoice", "Service invoice"], ["photo_inventory", "Inventory photo"], ["ride_data", "Ride data"], ["lesson_schedule", "Lesson schedule"], ["training_note", "Training note"], ["voice_transcript", "Voice transcript"], ["health_observation", "Health observation"]];
const LANES = { inventory_supply: "Inventory", work_task_repair: "Work ticket" };
// FF-05-R008: what an official save writes, field by field. The server sends it as official_preview
// (core/ai_workflows.py official_values, the same function the save uses); the defaults restated below
// only cover a server that predates it.
const blankAs = (value, fallback) => value == null || value === "" ? fallback : String(value);
const notesText = (notes) => (Array.isArray(notes) ? notes : notes ? [notes] : []).filter(Boolean).join("; ") || "None";
const confirmRows = (lane, f, staff) => lane === "inventory_supply" ? [
  ["Name", f.name], ["Category", blankAs(f.category, "uncategorized")], ["Current quantity", blankAs(f.quantity, "Unknown")],
  ["Unit", blankAs(f.unit, "None")], ["Storage", blankAs(f.storage_location, "Unknown")],
  ["Horse or barn assignment", blankAs(f.horse_or_barn_assignment, "None")], ["Notes", notesText(f.notes)],
] : [
  ["Name", f.name], ["Title", blankAs(f.title, f.name)], ["Type", blankAs(f.category, "repair")], ["Details", blankAs(f.details, f.name)],
  ["Priority", blankAs(f.priority, "standard")], ["Due date", blankAs(f.due_date, "None")], ["Status", blankAs(f.status, "open")],
  ["Assigned to", f.assigned_user_id ? `${staffNameById(staff, f.assigned_user_id) || "Selected staff member"}${f.assigned_role ? ` (${String(f.assigned_role).replace(/_/g, " ")})` : ""}` : f.assigned_role ? `Role: ${String(f.assigned_role).replace(/_/g, " ")}` : "Unassigned"],
  ["Notes", notesText(f.notes)],
];
const savedValues = (unit) => {
  const preview = unit.official_preview;
  if (!preview || typeof preview !== "object") return unit.fields || {};
  return unit.lane === "inventory_supply" ? preview : { ...preview, category: preview.type };
};
const TERMINAL = new Set(["completed", "partial", "rejected", "cancelled"]);
const human = (value) => String(value || "Unavailable").replace(/_/g, " ");
// An action or state code shown on a button: small words stay lowercase unless first or last. Sentences keep human().
const SMALL_WORDS = new Set("a an the and but or nor for so yet as at by in of on per to via".split(" "));
const inTitle = (value) => human(value).split(" ").map((word, at, words) => (
  at > 0 && at < words.length - 1 && SMALL_WORDS.has(word) ? word : word.charAt(0).toUpperCase() + word.slice(1))).join(" ");
const id = () => `workflow_${globalThis.crypto?.randomUUID?.() || `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
const newSource = () => ({ client_id: id(), label: "", source_type: "photo_inventory", source_text: "", prompt: "" });
const clone = (value) => JSON.parse(JSON.stringify(value));
const list = (value) => Array.isArray(value) ? value : [];
const fieldValue = (value) => value == null ? "" : String(value);
const mimeFor = (file) => file.type || ({ pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", csv: "text/csv", json: "application/json" }[file.name.toLowerCase().split(".").pop()] || "text/plain");
const button = "btn-secondary";
const input = "input w-full border rounded p-2";

function Cleanup({ cleanup }) {
  const text = {
    requested: "Cleanup was requested. Scheduling and deletion are not yet confirmed.",
    scheduled: "Provider file cleanup is scheduled. Deletion is not yet confirmed.",
    held: "Provider file cleanup is held for review. Deletion is not confirmed.",
    confirmed_deleted: "The provider acknowledged file deletion. This does not verify absence or erase all provider retention.",
    not_applicable: "No provider file cleanup applies to this source.",
  };
  return <p className="text-sm">{text[cleanup?.state || cleanup?.status] || "Provider file cleanup status is unavailable."}</p>;
}

// Workflow recovery is separate from the legacy whole-job atomic save. The
// record binding is stable across revisions; command identities survive restore.
function WorkflowEditor({ workflowId, onCreated, onBack, onRecordsChanged, guidedMigration, barnWalk, inbox = null, onInboxChanged }) {
  // Barn walk notes (B2) only while switched on. A walk or a voice transcript is typed or dictated text, never a file,
  // so young riders' names are withheld before anything is kept.
  const types = barnWalk ? [...TYPES, ["barn_walk", "Barn walk notes"]] : TYPES;
  const user = useAuth()?.user;
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || "";
  const facility = eligibleBarnContexts(user).find((context) => context.barn_id === barnId)?.name ||
    (user?.barn_id === barnId ? user?.barn_name : null) || "the current facility";
  const [workflow, setWorkflow] = useState(null);
  const [title, setTitle] = useState("");
  const [sources, setSources] = useState(() => workflowId ? [] : guidedMigration ? [
    { ...newSource(), label: "Handwritten feed board", source_type: "care_evidence" },
    { ...newSource(), label: "Care spreadsheet", source_type: "care_evidence" },
  ] : [newSource()]);
  const [receiptApprovals, setReceiptApprovals] = useState({});
  const receiptVersion = (slotId, sourceId) => {
    const approval = receiptApprovals[slotId];
    return approval && approval.sourceId === sourceId ? approval.version : null;
  };
  const clearReceipt = slotId => setReceiptApprovals(current => {
    const next = { ...current };
    delete next[slotId];
    return next;
  });
  const [edits, setEdits] = useState({});
  const [selectedUnitIds, setSelected] = useState([]);
  const [attempts, setAttempts] = useState({});
  const [busy, setBusy] = useState({});
  // Each message carries a sequence number, so the same text set again (a retried receipt check,
  // a repeated validation) still re-announces and moves focus.
  const [notice, setNotice] = useState({ text: "", seq: 0 });
  const message = notice.text;
  const setMessage = (text) => setNotice((old) => ({ text, seq: old.seq + 1 }));
  const [checked, setChecked] = useState(false);
  const [cancelAsk, setCancelAsk] = useState(false);
  const [intakeReading, setIntakeReading] = useState(false);
  const askedTargets = useRef("");
  const latest = useRef(null);
  const cancelAskRef = useRef(null);
  const cancelIntakeRef = useRef(null);
  const asked = useRef(false);
  useEffect(() => {
    if (cancelAsk) cancelAskRef.current?.focus();
    else if (asked.current) cancelIntakeRef.current?.focus();
    asked.current = cancelAsk;
  }, [cancelAsk]);
  const [review, setReview] = useState(null);
  const [locked, setLocked] = useState(false);
  const [staff, setStaff] = useState([]);
  const [assignmentChoices, setAssignmentChoices] = useState({});
  const [quantityAcknowledged, setQuantityAcknowledged] = useState({});
  const generation = useRef(0);
  const attemptsRef = useRef({});
  const busyRef = useRef(new Set());
  const serial = useRef(Promise.resolve());
  const files = useRef({});
  // FF-38-R014: on a phone the outcome line sits far above the control that caused it, and an
  // opened or closed confirmation would otherwise leave keyboard focus on the page body.
  const messageRef = useRef(null);
  const reviewHeadingRef = useRef(null);
  const reviewButtonRef = useRef(null);
  const itemsHeadingRef = useRef(null);
  const lastPressed = useRef(null);
  useEffect(() => {
    // Only while focus is still where the action left it: on the button pressed, on the page body
    // (that button became disabled), or on this line. A late result never pulls focus from a field
    // or control the person has moved on to, so it can't close a phone's keyboard mid-entry.
    const active = document.activeElement;
    if (!message || !(active == null || active === document.body || active === messageRef.current || active === lastPressed.current)) return;
    messageRef.current?.focus();
  }, [notice, message]);
  useEffect(() => { if (review) reviewHeadingRef.current?.focus(); }, [review]);
  const snapshot = useMemo(() => ({ workflowId: workflowId || null, title, sources, edits, selectedUnitIds, attempts }), [workflowId, title, sources, edits, selectedUnitIds, attempts]);
  const snapshotRef = useRef(snapshot); snapshotRef.current = snapshot;
  const clearReview = () => { setReview(null); setChecked(false); asked.current = false; setCancelAsk(false); };
  useEffect(() => () => { generation.current += 1; files.current = {}; }, []);
  const recovery = useProtectedDraft({
    adapter: "ai_workflow", recordId: workflowId || "new", sourceVersion: "ai-workflow-v1", value: snapshot,
    label: "AI workflow", enabled: !locked,
    onSubmit: () => false,
    onRestore: (value) => {
      setReceiptApprovals({});
      setTitle(value.title || ""); setSources(list(value.sources)); setEdits(value.edits || {});
      setSelected(list(value.selectedUnitIds)); attemptsRef.current = value.attempts || {}; setAttempts(attemptsRef.current);
      setStaff([]); setAssignmentChoices({}); setQuantityAcknowledged({}); clearReview(); setMessage("Private input restored. Review again; check any pending receipts before another action.");
    },
    onLock: () => {
      setReceiptApprovals({});
      generation.current += 1; latest.current = null; setQuantityAcknowledged({}); setLocked(true); setStaff([]); setAssignmentChoices({}); setWorkflow(null); setTitle(""); setSources([]); setEdits({}); setSelected([]);
      attemptsRef.current = {}; setAttempts({}); files.current = {}; clearReview(); setMessage("");
    },
  });
  const apply = (next) => {
    if (!next?.id || (workflowId && next.id !== workflowId) || !Array.isArray(next.sources) || !Array.isArray(next.units)) throw new Error("Unverified workflow");
    setWorkflow((old) => !old || Number(next.revision) >= Number(old.revision) ? next : old);
    if (!latest.current || Number(next.revision) >= Number(latest.current.revision)) latest.current = next;
    return next;
  };
  const load = async () => {
    if (!workflowId || locked) return;
    const epoch = generation.current; clearReview(); setStaff([]); setAssignmentChoices({}); setQuantityAcknowledged({});
    try { const { data } = await api.get(`/ai/workflows/${encodeURIComponent(workflowId)}`); if (epoch === generation.current) apply(data?.workflow); }
    catch (_) { if (epoch === generation.current) setMessage("The private workflow could not be refreshed. No work was submitted."); }
  };
  useEffect(() => { load(); /* Identity changes remount this editor. */ // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workflowId]);

  // Serialize local durable writes, not network commands: cancellation must be
  // able to coexist with a generation POST still awaiting its response.
  const retain = (change, epoch) => {
    const operation = serial.current.catch(() => {}).then(async () => {
      if (epoch !== generation.current) return false;
      const next = change(attemptsRef.current);
      await recovery.preserve({ ...snapshotRef.current, attempts: next });
      if (epoch !== generation.current) return false;
      attemptsRef.current = next; setAttempts(next); return true;
    });
    serial.current = operation; return operation;
  };
  const accept = async (data, entry, slot, epoch) => {
    if (epoch !== generation.current) return;
    const command = data?.command;
    if (command?.request_id !== entry.request_id || command?.action !== entry.action || (entry.workflow_id && data?.workflow?.id !== entry.workflow_id)) throw new Error("Unverified command receipt");
    apply(data.workflow); clearReview();
    if (["receipt_review_required", "receipt_budget_exhausted"].includes(command.error_code)) clearReceipt(entry.body.payload.source_slot_id);
    if (!TERMINAL.has(command.state)) {
      setMessage("The outcome is still pending or unknown. Check the original receipt; do not submit a replacement request."); return;
    }
    const removed = await retain((current) => { const next = { ...current }; if (next[slot]?.request_id === entry.request_id) delete next[slot]; return next; }, epoch);
    if (!removed || epoch !== generation.current) return;
    if (entry.action === "create" && command.state === "completed") {
      await recovery.complete(); if (epoch === generation.current) onCreated(data.workflow.id); return;
    }
    if (entry.action === "review_units" && command.state === "completed") {
      const ids = new Set(entry.body.payload.items.map((item) => item.unit_id));
      setEdits((old) => Object.fromEntries(Object.entries(old).filter(([key]) => !ids.has(key))));
    }
    if (entry.action === "clarify" && command.state === "completed") {
      const source = data.workflow.sources.find(row => row.id === entry.body.payload.source_slot_id);
      if (source) setSources(old => old.map(row => row.client_id === source.client_id ? { ...row, clarification: "" } : row));
    }
    if (entry.action === "confirm") { setSelected([]); onRecordsChanged?.(); }
    setMessage(command.state === "partial" ? "Part of this request completed. Review each item’s receipt; remaining items were not automatically retried."
      : command.error_code === "receipt_budget_exhausted" ? "The daily AI budget cannot cover this receipt. Review the destination again after the budget resets."
      : command.state === "rejected" ? "This request was rejected. Refresh and review the current values before choosing a new action."
      : entry.action === "cancel" ? "Cancellation recorded. Completed records remain; provider work or retention may still require review."
      : "The recorded outcome is shown below. No additional request was made.");
  };
  const command = async (action, payload, slot) => {
    if (locked || busyRef.current.has(slot) || attemptsRef.current[slot] || Object.keys(attemptsRef.current).length >= 32) return;
    const epoch = generation.current;
    busyRef.current.add(slot); setBusy((old) => ({ ...old, [slot]: true })); setMessage(""); clearReview();
    const request_id = id();
    const body = action === "create" ? { ...payload, request_id } : { request_id, action, payload };
    const entry = { request_id, action, body: clone(body), ...(workflowId ? { workflow_id: workflowId } : {}) };
    let reserved = false;
    try {
      reserved = await retain((current) => ({ ...current, [slot]: entry }), epoch);
      if (!reserved || epoch !== generation.current) return;
      const { data } = await api.post(action === "create" ? "/ai/workflows" : `/ai/workflows/${encodeURIComponent(workflowId)}/commands`, entry.body);
      await accept(data, entry, slot, epoch);
    } catch (error) {
      // The workspace is read-only after its free period: refused before anything was written, with the receipt beside
      // the refusal's words (403, its code in X-Refusal-Code). A known rejection, so the receipt is accepted and the
      // attempt released, and the server's words are shown. Read as an unknown outcome, it kept the attempt held and
      // never showed why.
      const refusal = error?.response;
      if (reserved && refusal?.status === 403 && refusal?.headers?.["x-refusal-code"] === "free_period_read_only" && refusal?.data?.command) {
        try {
          await accept(refusal.data, entry, slot, epoch);
          if (epoch === generation.current && typeof refusal.data.detail === "string") setMessage(refusal.data.detail);
          return;
        } catch (_) { /* an unverified receipt: its outcome stays held, as below */ }
      }
      if (epoch === generation.current) setMessage(reserved ? "The outcome could not be confirmed. Keep this exact request and check its receipt. No automatic retry will occur." : "Private recovery could not preserve this action. Nothing was submitted; keep this page open.");
    } finally { busyRef.current.delete(slot); if (epoch === generation.current) setBusy((old) => ({ ...old, [slot]: false })); }
  };
  const check = async (slot, entry) => {
    if (busyRef.current.has(`check:${slot}`)) return;
    const epoch = generation.current; busyRef.current.add(`check:${slot}`); setBusy((old) => ({ ...old, [`check:${slot}`]: true }));
    try {
      const path = entry.action === "create" ? `/ai/workflows/create-requests/${encodeURIComponent(entry.request_id)}`
        : `/ai/workflows/${encodeURIComponent(entry.workflow_id)}/commands/${encodeURIComponent(entry.request_id)}`;
      const { data } = await api.get(path); await accept(data, entry, slot, epoch);
    } catch (_) { if (epoch === generation.current) setMessage("The original receipt is unavailable. Its outcome remains held; no replacement request or provider retry was sent."); }
    finally { busyRef.current.delete(`check:${slot}`); if (epoch === generation.current) setBusy((old) => ({ ...old, [`check:${slot}`]: false })); }
  };
  const sourceInput = (source) => sources.find((row) => row.client_id === source.client_id) || { client_id: source.client_id, label: source.label, source_type: source.source_type, source_text: "", prompt: "" };
  const changeSource = (source, patch) => {
    clearReview(); setSources((old) => old.some((row) => row.client_id === source.client_id) ? old.map((row) => row.client_id === source.client_id ? { ...row, ...patch } : row) : [...old, { ...sourceInput(source), ...patch }]);
  };
  const generate = async (source) => {
    const slot = `generate:${source.id}`;
    if (attemptsRef.current[slot] || busyRef.current.has(slot) || busyRef.current.has(`upload:${source.id}`) || busyRef.current.has(`inbox:${source.id}`)) return;
    const local = sourceInput(source); const file = files.current[source.client_id]; const epoch = generation.current;
    if ((local.source_text || "").length > 16000 || (local.prompt || "").length > 1200) { setMessage("Keep source text within 16,000 characters and instructions within 1,200 characters. Your full input is retained for editing."); return; }
    let attachment = local.attachment;
    if (!file && !attachment?.source_id && !local.source_text?.trim()) { setMessage("Add source text or select a file before requesting extraction."); return; }
    if (attachment && !file && attachment.status !== "confirmed") { setMessage("Reattach the incomplete source file before explicitly requesting extraction. No bytes are stored in private recovery."); return; }
    try {
      if (file) {
        if (/\.(xlsx?|ods|numbers)$/i.test(file.name)) { setMessage("Native spreadsheet files are not supported here. Export the relevant sheet as CSV, or paste its rows; the original file has not been uploaded."); return; }
        busyRef.current.add(`upload:${source.id}`); setBusy((old) => ({ ...old, [`upload:${source.id}`]: true }));
        if (!await retain((current) => current, epoch) || epoch !== generation.current) return;
        const type = mimeFor(file);
        const { data } = await api.post("/ai/draft-jobs/upload-intents", { source_type: source.source_type, filename: file.name, mime_type: type, byte_size: file.size, prompt_hint: local.prompt || "" });
        if (epoch !== generation.current) return;
        attachment = { name: file.name, size: file.size, type, source_id: data.source.id, status: "uploading" };
        const persistAttachment = async (value) => {
          const operation = serial.current.catch(() => {}).then(async () => {
            if (epoch !== generation.current) return;
            const current = snapshotRef.current;
            const existing = current.sources.find((row) => row.client_id === source.client_id) || local;
            const updated = current.sources.filter((row) => row.client_id !== source.client_id).concat({ ...existing, attachment: value });
            const next = { ...current, sources: updated, attempts: attemptsRef.current };
            await recovery.preserve(next);
            if (epoch === generation.current) { snapshotRef.current = next; setSources(updated); }
          });
          serial.current = operation; await operation;
        };
        await persistAttachment(attachment); if (epoch !== generation.current) return;
        const uploaded = await fetch(data.upload.url, { method: "PUT", headers: data.upload.headers || { "Content-Type": type }, body: file });
        if (!uploaded.ok) throw new Error("Upload failed");
        if (epoch !== generation.current) return;
        const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
        const sha256 = Array.from(new Uint8Array(digest)).map((byte) => byte.toString(16).padStart(2, "0")).join("");
        if (epoch !== generation.current) return;
        await api.post(`/ai/draft-jobs/upload-intents/${attachment.source_id}/confirm`, { source_id: attachment.source_id, sha256, byte_size: file.size });
        if (epoch !== generation.current) return;
        attachment = { ...attachment, sha256, status: "confirmed" }; await persistAttachment(attachment); delete files.current[source.client_id];
      }
      if (epoch !== generation.current) return;
      const version = receiptVersion(source.id, attachment?.source_id);
      await command("generate", { ...(version ? { receipt_review_version: version } : {}), source_slot_id: source.id, expected_source_version: source.version, ...(attachment?.status === "confirmed" ? { source_id: attachment.source_id } : { source_text: local.source_text }), ...(local.prompt?.trim() ? { prompt: local.prompt } : {}) }, slot);
    } catch (_) {
      if (epoch === generation.current) { changeSource(source, { attachment: attachment ? { ...attachment, status: "upload_failed" } : { name: file?.name || "File", status: "upload_failed" } }); setMessage("The source upload did not finish with a verified confirmation. No generation was submitted. Retain or reattach the source; you can record this upload failure below."); }
    } finally { busyRef.current.delete(`upload:${source.id}`); if (epoch === generation.current) setBusy((old) => ({ ...old, [`upload:${source.id}`]: false })); }
  };
  // FF-05-R005: the person chose one part of one of their own emails for this source. It is imported read-only the
  // existing way, as this source's kind, and becomes the source's file just as an uploaded one does; nothing is
  // extracted until they ask. Resolves null, or says what went wrong (nothing is attached then).
  // While the import is in flight the source's controls are off (`inbox:<source>` in busy), so what the person
  // typed or picked can't be replaced under them and no extraction can go out with the older input.
  // A refusal about the connection itself: the guide offers the sign-in instead, so the search on every source
  // goes away in the same redraw, and this outcome line says why (and takes focus, as the control is gone).
  const inboxProblem = (words, kind) => { setMessage(words); onInboxChanged?.(kind); };
  const attachInboxPart = async (source, mail, part) => {
    const slot = `generate:${source.id}`; const key = `inbox:${source.id}`; const epoch = generation.current;
    const name = part.kind === "body" ? "Email text" : part.filename || "Attachment";
    busyRef.current.add(key); setBusy((old) => ({ ...old, [key]: true }));
    try {
      const { data } = await api.post("/inbox/gmail/import", { request_id: importRequestId(mail.message_id, part.part_id), message_id: mail.message_id, part_id: part.part_id, source_type: source.source_type });
      if (epoch !== generation.current) return "This workflow changed, so nothing was attached.";
      const imported = data.source;
      // Fail closed: an answer that doesn't name the source it made is a failed import, never an attached file.
      if (!imported?.id || typeof imported.source_type !== "string") throw new Error("unreadable import answer");
      // A part is imported once, as the kind first chosen for it. Extraction refuses a source of another kind.
      if (imported.source_type !== source.source_type) return `${name} was already imported as ${typeLabel(imported.source_type)}, so it can't be the file for this source. Nothing was attached. To use it here, save it from Gmail and choose it as this source's file.`;
      // A backstop: the controls are off during the import, but private recovery can restore a pending
      // extraction request for this source meanwhile. A file attached under it would look like what was sent.
      if (attemptsRef.current[slot] || busyRef.current.has(slot) || busyRef.current.has(`upload:${source.id}`)) return "An extraction was requested for this source in the meantime, so nothing was attached.";
      delete files.current[source.client_id];
      changeSource(source, { source_text: "", attachment: { name, size: part.size, type: imported.mime_type || part.mime_type, source_id: imported.id, status: "confirmed", origin: "gmail", manualSourceId: sourceInput(source).attachment?.origin !== "gmail" ? sourceInput(source).attachment?.source_id : undefined } });
      setMessage(`${name} from your Gmail is now the file for ${source.label}. Nothing has been sent for extraction.`);
      return null;
    } catch (error) {
      const words = errorText(error, "That part could not be imported from Gmail. Nothing was attached.");
      const kind = connectionProblem(error);
      if (kind) inboxProblem(words, kind);
      return words;
    } finally { busyRef.current.delete(key); if (epoch === generation.current) setBusy((old) => ({ ...old, [key]: false })); }
  };
  const pendingConfirmation = Boolean(attempts.confirm);
  const unitPending = (unit) => Object.values(attempts).some((entry) => {
    const payload = entry.body?.payload || {};
    return list(payload.items).some((item) => item.unit_id === unit.id)
      || list(payload.units).some((item) => item.unit_id === unit.id)
      || list(payload.sources).some((item) => item.source_slot_id === unit.source_slot_id)
      || payload.source_slot_id === unit.source_slot_id;
  });
  const units = list(workflow?.units);
  // FF-05-R012: one command cancels the whole intake. Cancelling a source also cancels its unsaved items
  // and queues provider cleanup (core/ai_workflows.py cancel); items whose source can no longer be
  // cancelled are listed on their own. Saved records stay.
  const intakeTargets = (w) => {
    const targetSources = list(w?.sources).filter((source) => source.capabilities?.can_cancel);
    return { targetSources, targetUnits: list(w?.units).filter((unit) => unit.capabilities?.can_cancel && !targetSources.some((source) => source.id === unit.source_slot_id)) };
  };
  const targetsKey = ({ targetSources, targetUnits }) => JSON.stringify([targetSources.map((source) => source.id).sort(), targetUnits.map((unit) => unit.id).sort()]);
  const { targetSources: intakeSources, targetUnits: intakeUnits } = intakeTargets(workflow);
  const askCancelIntake = () => { setReview(null); setChecked(false); askedTargets.current = targetsKey(intakeTargets(workflow)); setCancelAsk(true); };
  const intakeTooLarge = intakeSources.length > 16 || intakeUnits.length > 25;
  // A pending intake cancel locks only what it named, so a lost response doesn't freeze other sources.
  const intakePayload = attempts.cancel_intake?.body?.payload;
  const inIntake = (sourceId) => list(intakePayload?.sources).some((item) => item.source_slot_id === sourceId);
  const unitInIntake = (unit) => inIntake(unit.source_slot_id) || list(intakePayload?.units).some((item) => item.unit_id === unit.id);
  const cancelIntake = async () => {
    // Re-read first: an extraction started from this page has moved its source's version and attempt on the
    // server, and the cancel must name the current ones or it is refused.
    if (busyRef.current.has("cancel_intake:read")) return;
    const epoch = generation.current; clearReview();
    busyRef.current.add("cancel_intake:read"); setIntakeReading(true);
    let current;
    try {
      const { data } = await api.get(`/ai/workflows/${encodeURIComponent(workflowId)}`); if (epoch !== generation.current) return;
      apply(data?.workflow); current = latest.current;
    } catch (_) { if (epoch === generation.current) setMessage("The intake could not be refreshed, so nothing was cancelled. Try again."); return; }
    finally { busyRef.current.delete("cancel_intake:read"); if (epoch === generation.current) setIntakeReading(false); }
    const targets = intakeTargets(current);
    const { targetSources, targetUnits } = targets;
    if (!targetSources.length && !targetUnits.length) { setMessage("Nothing in this intake is left to cancel."); return; }
    if (targetSources.length > 16 || targetUnits.length > 25) { setMessage("This intake has more open items than one cancellation can cover. Nothing was cancelled."); return; }
    // The person agreed to the sources and items they were shown; if that set changed, ask again.
    if (targetsKey(targets) !== askedTargets.current) {
      setMessage("This intake changed since you were asked, so nothing was cancelled. Check the new counts and confirm again.");
      askedTargets.current = targetsKey(targets); setCancelAsk(true); return;
    }
    command("cancel", {
      sources: targetSources.map((source) => ({ source_slot_id: source.id, expected_source_version: source.version, ...(source.generation_request_id ? { generation_request_id: source.generation_request_id } : {}) })),
      units: targetUnits.map((unit) => ({ unit_id: unit.id, expected_unit_version: unit.version })),
    }, "cancel_intake");
  };
  const changed = (unit) => Boolean(edits[unit.id]);
  const sourceFor = (unit) => list(workflow?.sources).find((source) => source.id === unit.source_slot_id);
  // The coordinator indexes only object/string proposals, not malformed placeholders.
  const sourceCandidateFor = (unit) => list(sourceFor(unit)?.job?.draft_result?.draft_inventory_candidates)
    .filter((item) => typeof item === "string" || (item !== null && typeof item === "object" && !Array.isArray(item)))[unit.source_item_index]
    || (unit.state === "needs_review" ? unit.fields || {} : {});
  const projectedFields = (unit, privateFields) => unit.lane === "inventory_supply"
    ? inventoryReviewFields(sourceFor(unit)?.source_type, unit.fields || {}, privateFields, unit.state !== "needs_review")
    : (privateFields || unit.fields || {});
  const fieldsFor = (unit) => projectedFields(unit, edits[unit.id]?.fields);
  const quantityKey = (unit) => `${unit.id}:${unit.version}`;
  const quantityNeedsReview = (unit) => unit.lane === "inventory_supply" && isObservedInventorySource(sourceFor(unit)?.source_type)
    && (unit.state === "needs_review" || changed(unit)) && hasCurrentQuantity(fieldsFor(unit).quantity);
  const editFields = (unit, patch) => {
    clearReview(); setSelected((old) => old.filter((item) => item !== unit.id));
    if (Object.prototype.hasOwnProperty.call(patch, "quantity")) setQuantityAcknowledged((old) => ({ ...old, [quantityKey(unit)]: false }));
    setEdits((old) => ({ ...old, [unit.id]: { version: old[unit.id]?.version || unit.version, fields: { ...projectedFields(unit, old[unit.id]?.fields), ...patch, review_status: "corrected" } } }));
  };
  const edit = (unit, key, value) => editFields(unit, { [key]: value });
  const assignmentReady = (unit) => {
    const fields = fieldsFor(unit);
    const person = fields.assigned_user_id;
    if (!person && !fields.assigned_role) return true;
    if (!person) return false;
    const choice = assignmentChoices[unit.id];
    return workflow?.capabilities?.can_assign === true && Boolean(staffNameById(staff, person))
      && staff.find((row) => row.id === person)?.role === fields.assigned_role
      && ((unit.state === "reviewed" && !changed(unit)) || (choice?.version === unit.version && choice?.id === person));
  };
  const loadStaff = async () => {
    if (!workflow?.capabilities?.can_assign) return;
    const epoch = generation.current; setStaff([]); setAssignmentChoices({}); clearReview();
    try {
      const { data } = await api.get("/staff-portal/staff-directory");
      if (epoch === generation.current) setStaff(normalizeStaffDirectory(data).filter((person) => person?.id && (person.full_name || person.email)));
    } catch (_) { if (epoch === generation.current) setMessage("Available staff could not be loaded. Keep this assignment unresolved or explicitly leave the ticket unassigned."); }
  };
  const reviewUnit = (unit) => {
    if (!assignmentReady(unit)) { setMessage("Choose an available staff member or explicitly leave this ticket unassigned before review."); return; }
    const fields = { ...fieldsFor(unit), review_status: changed(unit) ? "corrected" : "reviewed" };
    if (!fields.name?.trim()) { setMessage("A name is required before reviewing this item."); return; }
    if (unit.lane === "inventory_supply") {
      const value = typeof fields.quantity === "string" ? fields.quantity.trim() : fields.quantity;
      if (value !== "" && value != null && (!["number", "string"].includes(typeof value) || !Number.isFinite(Number(value)) || Number(value) < 0)) { setMessage("Enter a valid nonnegative quantity, or leave it blank as unknown."); return; }
      if (quantityNeedsReview(unit) && !quantityAcknowledged[quantityKey(unit)]) { setMessage("Verify this current quantity before reviewing. Leave unknown stock blank."); return; }
      fields.quantity = value === "" || value == null ? null : Number(value);
    }
    command("review_units", { items: [{ unit_id: unit.id, expected_unit_version: edits[unit.id]?.version || unit.version, lane: unit.lane, fields }] }, `review:${unit.id}`);
  };
  const prepareConfirm = () => {
    const selected = units.filter((unit) => selectedUnitIds.includes(unit.id));
    if (!selected.length || selected.length > 25 || selected.some((unit) => !unit.capabilities?.can_confirm || changed(unit) || !LANES[unit.lane] || !assignmentReady(unit)) || pendingConfirmation || selected.some(unitPending)) return;
    asked.current = false; setCancelAsk(false); setChecked(false); setReview(clone({ items: selected.map((unit) => ({ unit_id: unit.id, expected_unit_version: unit.version, expected_output_version: unit.output_version })), names: selected.map((unit) => unit.fields?.name || unit.id),
      facility, rows: selected.map((unit) => ({ lane: unit.lane, values: confirmRows(unit.lane, savedValues(unit), staff) })) }));
  };
  if (locked) return <p role="status">This private workflow is locked. Sign in and reopen it in the authorized facility.</p>;
  return <div className="mt-4 space-y-4" aria-label="Workflow editor" onClickCapture={(event) => { lastPressed.current = event.target.closest?.("button") || null; }}>
    <RecoveryStatus recovery={recovery} />
    <div className="flex gap-2 flex-wrap"><button className={button} onClick={() => recovery.guardLeave(onBack)}>Back to Workflows</button>{workflowId && <button className={button} onClick={load}>Refresh Workflow</button>}</div>
    <p ref={messageRef} role="status" tabIndex={-1} className={message ? undefined : "sr-only"}><span key={notice.seq}>{message}</span></p>
    {Object.entries(attempts).map(([slot, entry]) => <section key={slot} className="border rounded p-3" aria-label={`Pending ${human(entry.action)} request`}>
      <p>{human(entry.action)} request retained. Check its recorded outcome before any replacement.</p>
      <button className={button} disabled={busy[`check:${slot}`]} onClick={() => check(slot, entry)}>Check {inTitle(entry.action)} Receipt</button>
    </section>)}
    {!workflowId ? <>
      <label className="block">Workflow name<input className={input} maxLength={120} value={title} onChange={(event) => setTitle(event.target.value)} disabled={Boolean(attempts.create)} /></label>
      {sources.map((source, index) => <fieldset key={source.client_id} className="border rounded p-3" disabled={Boolean(attempts.create)}><legend>Source {index + 1}</legend>
        <label className="block">Source label<input className={input} maxLength={120} value={source.label} onChange={(event) => changeSource(source, { label: event.target.value })} /></label>
        <label className="block">Source type<select className={input} value={source.source_type} onChange={(event) => changeSource(source, { source_type: event.target.value })}>{types.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        {sources.length > 1 && <button className={button} onClick={() => setSources((old) => old.filter((row) => row.client_id !== source.client_id))}>Remove Source {index + 1}</button>}
      </fieldset>)}
      <button className={button} disabled={sources.length >= 16 || Boolean(attempts.create)} onClick={() => setSources((old) => [...old, newSource()])}>Add Source</button>
      <p>Creating a private workflow does not request AI extraction or save official records. Add each source and request its extraction separately.</p>
      <button className="btn-primary" disabled={!recovery.ready || !title.trim() || !sources.length || sources.some((source) => !source.label.trim()) || Boolean(attempts.create) || busy.create} onClick={() => command("create", { title: title.trim(), sources: sources.map(({ client_id, label, source_type }) => ({ client_id, label: label.trim(), source_type })) }, "create")}>Create Private Workflow</button>
    </> : !workflow ? <p>Loading private workflow…</p> : <>
      <h3 className="font-display text-2xl">{workflow.title}</h3>
      <p>Workflow: {human(workflow.state)}. {units.filter((unit) => unit.state === "completed").length} saved; {units.filter((unit) => unit.state === "duplicate_skipped").length} duplicates skipped; {units.filter((unit) => !["completed", "duplicate_skipped", "cancelled"].includes(unit.state)).length} still need review or reconciliation.</p>
      {(intakeSources.length > 0 || intakeUnits.length > 0) && <section aria-label="Cancel This Intake" className="border rounded p-3 space-y-2">
        {!cancelAsk ? <>
          <button ref={cancelIntakeRef} className={button} disabled={!recovery.ready || Boolean(attempts.cancel_intake) || intakeReading || intakeTooLarge} onClick={askCancelIntake}>Cancel This Intake</button>
          {intakeTooLarge && <p className="text-sm">This intake has more open items than one cancellation can cover. Cancel its sources or items one at a time below.</p>}
        </> : <>
          <p ref={cancelAskRef} tabIndex={-1}>Cancel the remaining work for {intakeSources.length === 1 ? "1 source" : `${intakeSources.length} sources`}{intakeUnits.length ? ` and ${intakeUnits.length === 1 ? "1 item" : `${intakeUnits.length} items`}` : ""} in this intake? Extraction stops, unsaved items are cancelled and provider file cleanup is queued. Records already saved stay. This can't be undone.</p>
          <div className="flex gap-2 flex-wrap"><button className="btn-primary" disabled={!recovery.ready || Boolean(attempts.cancel_intake) || intakeReading} onClick={cancelIntake}>Yes, Cancel This Intake</button><button className={button} onClick={() => setCancelAsk(false)}>Keep Working</button></div>
        </>}
      </section>}
      {list(workflow.sources).map((source) => { const local = sourceInput(source); const approvedVersion = receiptVersion(source.id, local.attachment?.source_id); const needsReceiptReview = local.attachment?.origin === "gmail" && local.attachment.type === "application/pdf" && ["invoice", "service_invoice"].includes(source.source_type); const uploading = busy[`upload:${source.id}`]; const generating = inIntake(source.id) || attempts[`generate:${source.id}`] || attempts[`cancel_source:${source.id}`] || attempts[`source_failed:${source.id}`]; const importing = Boolean(busy[`inbox:${source.id}`]); return <section key={source.id} aria-label={`Source ${source.label}`} className="border rounded p-3 space-y-2">
        <h4 className="font-semibold">{source.label}</h4><p>{human(source.source_type)} · {human(source.state)} · {source.attempt_count || 0} extraction attempts</p>
        <Cleanup cleanup={source.cleanup} />
        <AiExtractionFailure job={source.job} />
        {source.capabilities?.can_generate && <fieldset disabled={!recovery.ready || Boolean(generating) || uploading || importing}>
          <label className="block">Source text for {source.label}<textarea maxLength={16000} className={input} value={local.source_text || ""} onChange={(event) => { delete files.current[source.client_id]; changeSource(source, { source_text: event.target.value, attachment: null }); }} /></label>
          {["barn_walk", "voice_transcript"].includes(source.source_type) && <p className="text-sm">Young riders' names are withheld from this text. If this draft is restored later, they show as “the rider”.</p>}
          {!["barn_walk", "voice_transcript"].includes(source.source_type) && <label className="block">File for {source.label}<input type="file" accept=".pdf,.png,.jpg,.jpeg,.webp,.csv,.json,.txt" onChange={(event) => { const file = event.target.files?.[0]; if (file) { files.current[source.client_id] = file; changeSource(source, { source_text: "", attachment: { name: file.name, size: file.size, type: file.type, status: "selected" } }); } }} /></label>}
          {inboxSearchable(inbox, source.source_type) && <MigrationInboxPicker label={source.label} limit={inbox.limit} onUse={(mail, part) => attachInboxPart(source, mail, part)} onConnection={inboxProblem} />}
          {local.attachment && <p>{local.attachment.name}: {human(local.attachment.status)}. {local.attachment.origin === "gmail" ? "Chosen from your Gmail. " : ""}File bytes are not retained in private recovery.</p>}
          <label className="block">{source.source_type === "care_evidence" ? "How can the assistant help with" : "Instructions for"} {source.label}<textarea maxLength={1200} className={input} value={local.prompt || ""} onChange={(event) => changeSource(source, { prompt: event.target.value })} /></label>
          {needsReceiptReview && !approvedVersion && <ReceiptIntakeReview
            key={local.attachment.source_id} sourceId={local.attachment.source_id} sourceType={source.source_type}
            manualSourceId={local.attachment.manualSourceId}
            onManualSelected={id => changeSource(source, { attachment: { ...local.attachment, manualSourceId: id || undefined } })}
            onConfirmed={result => setReceiptApprovals(old => ({ ...old, [source.id]: { sourceId: local.attachment.source_id, version: result.version } }))} />}
          {needsReceiptReview && approvedVersion && <button className={button}
            onClick={() => clearReceipt(source.id)}>Review Destination Again</button>}
          <button className={button} disabled={needsReceiptReview && !approvedVersion} onClick={() => generate(source)}>{source.attempt_count ? "Request Another Extraction" : "Request Extraction"}</button>
          <p>Each explicit extraction may use AI allowance. No automatic retry occurs.</p>
          {local.attachment?.status === "upload_failed" && <button className={button} onClick={() => command("source_failed", { source_slot_id: source.id, expected_source_version: source.version, reason: "upload_failed" }, `source_failed:${source.id}`)}>Record Failed Upload</button>}
        </fieldset>}
        {source.capabilities?.can_cancel && <button className={button} disabled={!recovery.ready || inIntake(source.id) || Boolean(attempts[`cancel_source:${source.id}`])} onClick={() => command("cancel", { sources: [{ source_slot_id: source.id, expected_source_version: source.version, ...(source.generation_request_id ? { generation_request_id: source.generation_request_id } : {}) }], units: [] }, `cancel_source:${source.id}`)}>Cancel Remaining Work for {source.label}</button>}
        {source.source_type === "care_evidence" && <>
          <p>{inboxBoundary(inbox)}</p>
          {(source.conversation || []).map((turn, index) => <details key={turn.job_id || index}><summary>Earlier Response and Clarification {index + 1}</summary>
            {turn.job ? <MigrationSourceReview job={turn.job} previous /> : <p>The earlier response is unavailable.</p>}
            <p>Your clarification: {turn.clarification}</p><details><summary>Context Excerpt Used for This Follow-Up</summary><p className="break-words">{turn.context_excerpt}</p></details>
          </details>)}
          <MigrationSourceReview job={source.job} earlierVetName={[...(source.conversation || [])].reverse().map(turn => turn.job?.certificate_answer?.veterinarian_name).find(Boolean)} />
          {source.capabilities?.can_clarify && <fieldset disabled={!recovery.ready || Boolean(generating)} className="space-y-2">
            <label className="block">Clarification for {source.label}<textarea className={input} maxLength={400} value={local.clarification || ""} onChange={event => changeSource(source, { clarification: event.target.value })} /></label>
            {asksVetName(source.job) && !source.job.certificate_filed && <p>A clarification goes to AI, so put the vet's name in the box above, not here.</p>}
            <p>A follow-up uses the same supplied source and a bounded excerpt of the previous response. It may use AI allowance; it does not apply care instructions. At most three extraction attempts are available for this source.</p>
            <button className={button} disabled={!local.clarification?.trim() || local.clarification.length > 400 || !source.job?.output_version} onClick={() => command("clarify", { source_slot_id: source.id, expected_source_version: source.version, expected_output_version: source.job.output_version, clarification: local.clarification }, `generate:${source.id}`)}>Ask Follow-Up for {source.label}</button>
          </fieldset>}
        </>}
        {source.source_type === "barn_walk" && source.job?.id && ["draft_ready", "draft_needs_manual_review"].includes(source.job.status) && <BarnWalkCarePanel jobId={source.job.id} />}
        {source.job && <details><summary>Private Source Result</summary><pre className="whitespace-pre-wrap break-words text-sm">{JSON.stringify(source.job.draft_result || {}, null, 2)}</pre></details>}
      </section>; })}
      <h4 ref={itemsHeadingRef} tabIndex={-1} className="font-semibold">Review Individual Items</h4>
      {!units.length && <p>No candidate items are available yet. Source failures remain visible above.</p>}
      {units.map((unit) => { const fields = fieldsFor(unit); const permitted = Boolean(LANES[unit.lane]); const editable = unit.capabilities?.can_review && permitted && !unitPending(unit); const receiptId = unit.receipt?.saved_record?.id || unit.receipt?.existing_record_id; return <section key={unit.id} aria-label={`Item ${unit.fields?.name || unit.id}`} className="border rounded p-3 space-y-2">
        <h5 className="font-semibold">{unit.fields?.name || unit.receipt?.saved_record?.name || (unit.source_removed ? "Removed source" : "Unnamed candidate")}</h5><p>{LANES[unit.lane] || "Unsupported destination — manual review required"} · {human(unit.state)}</p>
        {unit.source_removed && <p data-testid={`ai-workflow-unit-source-removed-${unit.id}`}>Its source or output was removed, so its values are hidden and it cannot be reviewed or saved. Any saved outcome below still stands.</p>}
        {unit.provenance && <p className="text-sm" data-testid={`ai-workflow-unit-provenance-${unit.id}`}>AI inference from a {human(unit.provenance.source_type || "source")}, not a recorded fact.{unit.provenance.draft_generated_at ? ` Draft generated ${String(unit.provenance.draft_generated_at).slice(0, 10)}.` : ""}{unit.provenance.model_reported_date ? ` Date the draft reported: ${unit.provenance.model_reported_date} (unverified).` : ""}{unit.provenance.source_reference ? ` Source reference: ${unit.provenance.source_reference}.` : ""}</p>}
        {!!unit.clarifications?.length && <ul data-testid={`ai-workflow-unit-clarifications-${unit.id}`}>{unit.clarifications.map((need, index) => <li key={index}>Needs clarification: {need.reason}</li>)}</ul>}
        <label className="flex gap-2"><input type="checkbox" checked={selectedUnitIds.includes(unit.id)} disabled={!unit.capabilities?.can_confirm || !permitted || changed(unit) || !assignmentReady(unit) || unitPending(unit) || (!selectedUnitIds.includes(unit.id) && selectedUnitIds.length >= 25)} onChange={(event) => { clearReview(); setSelected((old) => event.target.checked ? [...old.filter((key) => key !== unit.id), unit.id] : old.filter((key) => key !== unit.id)); }} />Select {unit.fields?.name || unit.id} for official save</label>
        {unit.lane === "inventory_supply" && !unit.source_removed && <InventorySourceObservation sourceType={sourceFor(unit)?.source_type} candidate={sourceCandidateFor(unit)} testId={`workflow-observation-${unit.id}`} />}
        {permitted && !unit.source_removed && <fieldset disabled={!editable || !recovery.ready}>
          <label className="block">Name<input className={input} value={fieldValue(fields.name)} onChange={(event) => edit(unit, "name", event.target.value)} /></label>
          <label className="block">Category<input className={input} value={fieldValue(fields.category)} onChange={(event) => edit(unit, "category", event.target.value)} /></label>
          {(unit.lane === "inventory_supply" ? [["quantity", "Current quantity (blank means unknown)"], ["unit", "Unit"], ["storage_location", "Confirmed storage (blank means unknown)"], ["horse_or_barn_assignment", "Horse or barn assignment"]] : [["title", "Title"], ["details", "Details"], ["due_date", "Due date (YYYY-MM-DD)"]]).map(([key, label]) => <label key={key} className="block">{label}<input className={input} value={fieldValue(fields[key])} onChange={(event) => edit(unit, key, event.target.value)} /></label>)}
          {quantityNeedsReview(unit) && <label className="block"><input type="checkbox" checked={Boolean(quantityAcknowledged[quantityKey(unit)])} onChange={(event) => { setQuantityAcknowledged((old) => ({ ...old, [quantityKey(unit)]: event.target.checked })); clearReview(); }} /> I verified this current quantity; it is not inferred from the source.</label>}
          {unit.lane === "work_task_repair" && <div>
            {(fields.assigned_user_id || fields.assigned_role) && <p>An assignment is included. Confirm an available person from this facility or explicitly leave the ticket unassigned. The original suggestion remains in the private source result.</p>}
            {workflow.capabilities?.can_assign && <>
              <button className={button} onClick={loadStaff}>Load Available Staff</button>
              <label className="block">Assign work ticket<select className={input} value={assignmentReady(unit) && fields.assigned_user_id ? fields.assigned_user_id : ""} onChange={(event) => {
                const person = event.target.value;
                if (!staffNameById(staff, person)) return;
                editFields(unit, { assigned_user_id: person, assigned_role: staff.find((row) => row.id === person)?.role || null }); setAssignmentChoices((old) => ({ ...old, [unit.id]: { version: unit.version, id: person } }));
              }}>
                <option value="">Choose a person</option>{staff.map((person) => <option key={person.id} value={person.id}>{staffNameById(staff, person.id)}{person.role ? ` (${human(person.role)})` : ""}</option>)}
              </select></label>
            </>}
            {(unit.fields?.assigned_user_id || unit.fields?.assigned_role || fields.assigned_user_id || fields.assigned_role) && <label className="block"><input type="checkbox" checked={!fields.assigned_user_id && !fields.assigned_role} onChange={(event) => {
              editFields(unit, event.target.checked ? { assigned_user_id: null, assigned_role: null } : { assigned_user_id: unit.fields?.assigned_user_id || null, assigned_role: unit.fields?.assigned_role || null });
              setAssignmentChoices((old) => { const next = { ...old }; delete next[unit.id]; return next; });
            }} /> Leave this ticket unassigned.</label>}
          </div>}
          <label className="block">Review notes<textarea className={input} value={Array.isArray(fields.notes) ? fields.notes.join("\n") : fieldValue(fields.notes)} onChange={(event) => edit(unit, "notes", event.target.value.split("\n"))} /></label>
          {unit.lane === "work_task_repair" && <label className="block">Priority<select className={input} value={fields.priority || "standard"} onChange={(event) => edit(unit, "priority", event.target.value)}>{["critical", "standard", "informational"].map((priority) => <option key={priority}>{priority}</option>)}</select></label>}
          {edits[unit.id] && edits[unit.id].version !== unit.version && <div><p role="alert">This item changed after your edits. Your private edits remain above. Compare the current version before reviewing.</p><pre className="whitespace-pre-wrap break-words text-sm">{JSON.stringify(unit.fields, null, 2)}</pre><button className={button} onClick={() => { clearReview(); setEdits((old) => { const next = { ...old }; delete next[unit.id]; return next; }); }}>Replace Private Edits With Current Version</button></div>}
          <button className={button} disabled={!assignmentReady(unit) || Boolean(edits[unit.id] && edits[unit.id].version !== unit.version)} onClick={() => reviewUnit(unit)}>Save Private Review for {unit.fields?.name || unit.id}</button>
        </fieldset>}
        {unit.receipt && <div><p>{unit.state === "duplicate_skipped" ? "Existing record retained; no new record created." : "Saved outcome recorded."}</p>{receiptId && <a href={`#ai-official-record-${encodeURIComponent(receiptId)}`}>View Recorded {unit.fields?.name || "Item"}</a>}</div>}
        {unit.capabilities?.can_cancel && <button className={button} disabled={!recovery.ready || unitInIntake(unit) || Boolean(attempts[`cancel_unit:${unit.id}`])} onClick={() => command("cancel", { sources: [], units: [{ unit_id: unit.id, expected_unit_version: unit.version }] }, `cancel_unit:${unit.id}`)}>Cancel Remaining {unit.fields?.name || "Item"}</button>}
      </section>; })}
      <button ref={reviewButtonRef} className="btn-primary" disabled={!recovery.ready || !workflow.capabilities?.can_confirm || !selectedUnitIds.length || pendingConfirmation || units.some((unit) => selectedUnitIds.includes(unit.id) && unitPending(unit))} onClick={prepareConfirm}>Review Selected Items</button>
      {review && <section role="region" aria-label="Confirm selected items" className="border rounded p-4">
        <h4 ref={reviewHeadingRef} tabIndex={-1}>Save Only These Reviewed Items</h4><ul className="space-y-3">{review.names.map((name, index) => <li key={review.items[index].unit_id} className="border-t pt-2">
          <p className="font-semibold">{name}</p>
          <p>Saves as: {review.rows[index].lane === "inventory_supply" ? "an inventory record" : "a work ticket"} in {review.facility}</p>
          <dl className="grid grid-cols-1 sm:grid-cols-[auto,minmax(0,1fr)] gap-x-3 text-sm">{review.rows[index].values.map(([label, value]) => <React.Fragment key={label}><dt className="font-medium">{label}</dt><dd className="mb-1 sm:mb-0 [overflow-wrap:anywhere]">{value}</dd></React.Fragment>)}</dl>
        </li>)}</ul>
        <p>If a matching record already exists, nothing new is saved for that item and its outcome names the existing record.</p>
        <p>Items are applied independently. If one fails, earlier completed records remain; later items are not automatically retried.</p>
        <label><input type="checkbox" checked={checked} onChange={(event) => setChecked(event.target.checked)} /> I reviewed these exact items and their destinations in the current facility.</label>
        <button className="btn-primary" disabled={!checked || pendingConfirmation || !recovery.ready} onClick={() => command("confirm", { items: review.items }, "confirm")}>Confirm Selected Official Saves</button>
        <button className={button} onClick={() => { clearReview(); (reviewButtonRef.current?.disabled ? itemsHeadingRef : reviewButtonRef).current?.focus(); }}>Keep Reviewing</button>
      </section>}
    </>}
  </div>;
}

export default function AiWorkflowPanel({ enabled = true, onRecordsChanged, guidedMigration = false, barnWalk = false }) {
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState(null);
  const [rows, setRows] = useState([]);
  const [error, setError] = useState("");
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  // FF-05-R005: only the guided-migration panel asks whether inbox search can be offered. Until the server says
  // yes (and whenever it can't be read) the guide says, and offers, what it did before.
  const [inboxCaps, amendInbox] = useMigrationInbox(enabled && guidedMigration);
  const inbox = useMemo(() => inboxOffer(inboxCaps), [inboxCaps]);
  const refresh = async () => {
    const epoch = generation.current;
    try { const { data } = await api.get("/ai/workflows"); if (epoch === generation.current) { setRows(list(data?.workflows)); setError(""); } }
    catch (_) { if (epoch === generation.current) setError("Private workflows could not be loaded."); }
  };
  if (!enabled) return null;
  return <section aria-label="AI workflows" className="mb-6 border rounded p-4">
    <h2 className="font-display text-2xl">{guidedMigration ? "Migrate Your Existing Records With AI" : "Review Several Sources Together"}</h2>
    {guidedMigration && <div className="space-y-2 my-3">
      <p>Start with the records you have. Add a feed-board photo and a care spreadsheet, tell the assistant what needs clarification, then review its source-based response. You can ask a deliberate follow-up using the same source.</p>
      <p>Upload PNG, JPEG, WebP, PDF or CSV, or paste text. Export spreadsheets as CSV; native Excel, Numbers and OpenDocument files are not supported here.</p>
      <MigrationManualImport />
      <MigrationInboxNote caps={inboxCaps} onConnection={amendInbox} />
      <p>Care instructions remain private review candidates. Only existing authorized inventory and work-ticket destinations offer separate official-save controls. Setup readiness changes only when owning records are actually saved.</p>
    </div>}
    <p>Keep source progress and item receipts together. Select and confirm only the individual inventory or work-ticket items you have reviewed.</p>
    {!open ? <button className={button} onClick={() => { setOpen(true); refresh(); }}>Open Private Workflows</button>
      : selected !== null ? <WorkflowEditor key={selected} workflowId={selected === "new" ? null : selected} onCreated={setSelected} onBack={() => { setSelected(null); refresh(); }} onRecordsChanged={onRecordsChanged} guidedMigration={guidedMigration} barnWalk={barnWalk} inbox={guidedMigration ? inbox : null} onInboxChanged={amendInbox} />
        : <div className="space-y-3 mt-3">{error && <p role="status">{error}</p>}<button className="btn-primary" onClick={() => setSelected("new")}>New Workflow</button><button className={button} onClick={refresh}>Refresh Workflows</button>{rows.map((row) => <button key={row.id} className={`${button} block`} onClick={() => setSelected(row.id)}>Open {row.title || "Private Workflow"} — {inTitle(row.state)}</button>)}{!rows.length && !error && <p>No private workflows are listed.</p>}</div>}
  </section>;
}
