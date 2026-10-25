import React, { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { isMinorAccount } from "../lib/billingAccess";
import { eligibleBarnContexts } from "./BarnSwitcher";
import { validateInvoiceDraftLine } from "../lib/invoiceDraftLines";
import { invoiceMoney } from "../lib/invoiceFinancialProjection";
import { keepInvoicePreparation } from "../lib/aiInvoicePreparationRecovery";

const ROOT = "/billing/ai-invoice-drafts";
const VERSION = "billing-ai-draft-bridge-v1";
const requestId = () => globalThis.crypto?.randomUUID?.() || `ai-bill-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const empty = () => ({ preparationId: null, scope: { owner_id: "", horse_id: null, rider_id: null, student_profile_id: null,
  payer_assignment_id: null, payer_assignment_version: null, billing_agreement_id: null, service_from: "", service_through: "" },
  sourceSelection: [], edits: {}, selected: [], pendingConfirmation: null, issueDate: "", dueDate: "" });
const validDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
const held = (unit) => ["completed", "pending", "outcome_unknown"].includes(unit.state);
const payerKey = (payer) => payer.payer_assignment_id || payer.id;
const message = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const editFor = (unit) => ({ id: unit.id, source_version: (unit.current_evidence || unit.evidence).version,
  disposition: "unresolved", description: unit.review?.description || unit.suggestion?.description || unit.evidence.label || "",
  quantity: unit.review?.quantity ?? "", unit: unit.review?.unit || "", unit_amount: unit.review?.unit_amount ?? "",
  rate_source_reference: unit.review?.rate_source_reference || "", review_note: unit.review?.review_note || "",
  catalog_item_id: unit.review?.catalog_item_id || null, billability_confirmed: false });
const readyLine = (line) => line && (line.disposition !== "reviewed" ||
  (line.billability_confirmed && ["description", "unit", "rate_source_reference"].every((key) => line[key]?.trim()) &&
    line.quantity?.trim() && line.unit_amount?.trim() && Number.isFinite(Number(line.quantity)) && Number(line.quantity) > 0 &&
    Number(line.quantity) <= 1000000 && Number.isFinite(Number(line.unit_amount)) && Number(line.unit_amount) >= 0 && Number(line.unit_amount) <= 1000000));

function Evidence({ evidence, payerLabel, facilityLabel, title = "Service facts" }) {
  if (!evidence) return <p>Current service evidence is unavailable. This unit cannot be reviewed or saved.</p>;
  return <div className="text-sm space-y-1">
    <h4 className="font-semibold">{title}</h4>
    <p>{evidence.label} · {evidence.service_date} through {evidence.service_through} · {evidence.status}</p>
    <p>Payer: {payerLabel} · Facility: {facilityLabel}</p>
    {!!evidence.flags?.length && <p className="text-equine-clay">Not eligible for a draft: {evidence.flags.join(", ").replaceAll("_", " ")}</p>}
    {!!evidence.configured_lines?.length && <div>Configured reference only; an agreed rate still needs review.
      <ul>{evidence.configured_lines.map((line, index) => <li key={index}>{line.description} · quantity {String(line.quantity ?? "unknown")} · rate {String(line.unit_amount ?? "unknown")}</li>)}</ul>
    </div>}
    <details><summary>Source identity and version</summary><p className="break-all">{evidence.kind} · {evidence.id} · {evidence.version}</p></details>
  </div>;
}

// Remount the entire private workspace when the current actor or facility changes.
export default function AiInvoiceDraftPanel({ onCreated, onOpenDraft }) {
  const user = useAuth()?.user;
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || "";
  const facilityLabel = eligibleBarnContexts(user).find((context) => context.barn_id === barn)?.name ||
    (user?.barn_id === barn ? user?.barn_name : null) || "Current facility";
  // This is a presentation gate only; capabilities and every action still
  // recheck current server authority. Other Billing roles make no lane calls.
  if (!user?.id || !barn || !["admin", "barn_owner", "barn_manager"].includes(user.role) ||
    isMinorAccount(user) || user.disabled ||
    [user.status, user.account_status].some((value) => ["disabled", "suspended", "deleted"].includes(String(value || "").toLowerCase()))) return null;
  return <Availability key={JSON.stringify([user?.id, barn, user?.role])} onCreated={onCreated} onOpenDraft={onOpenDraft} facilityLabel={facilityLabel} />;
}

function Availability({ onCreated, onOpenDraft, facilityLabel }) {
  const [capability, setCapability] = useState(null);
  const [open, setOpen] = useState(false);
  const [workspace, setWorkspace] = useState({ recordId: "new", revision: 0 });
  useEffect(() => {
    let current = true;
    Promise.resolve(api.get(`${ROOT}/capabilities`)).then((response) => {
      if (current) setCapability(response?.data?.available === true && response.data.issuer_kind === "facility" &&
        response.data.effect === "unsent_invoice_drafts_only" ? response.data : { available: false,
          reason: typeof response?.data?.reason === "string" ? response.data.reason : null,
          label: response?.data?.label, manual_path: response?.data?.manual_path,
          recovery_available: response?.data?.recovery_available === true });
    }).catch(() => { if (current) setCapability({ available: false }); });
    return () => { current = false; };
  }, []);
  return <section className="mb-6 rounded-xl border border-equine-hairline p-4" aria-label="AI invoice draft assistance">
    <h2 className="font-display text-xl">{capability?.label || "AI invoice draft assistance"}</h2>
    <p className="text-sm">Review recorded facility services and agreed rates before saving unsent drafts. This panel cannot send invoices or take payments.</p>
    {capability?.available ? (open ? <Workspace key={`${workspace.recordId}:${workspace.revision}`} recordId={workspace.recordId}
      onSwitch={(recordId) => setWorkspace((old) => ({ recordId, revision: old.revision + 1 }))}
      onCreated={onCreated} onOpenDraft={onOpenDraft} facilityLabel={facilityLabel} /> :
      <button type="button" className="btn-secondary mt-3" onClick={() => setOpen(true)}>Open AI draft preparation</button>) :
      <p className="text-sm mt-2">{capability ? capability.reason || "This optional facility billing lane is unavailable. Manual Billing remains available; trainer program and delegated draft workspaces are separate." : "Checking availability…"}
        {capability?.manual_path === "/billing" && <> <Link to="/billing">Use manual Billing</Link></>}</p>}
    {capability && !capability.available && capability.recovery_available && <RecoveryView onOpenDraft={onOpenDraft} />}
  </section>;
}

const UNIT_STATE = { completed: "Draft saved", pending: "Outcome being checked", outcome_unknown: "Outcome not confirmed",
  failed: "Not saved", reviewed: "Reviewed, not saved", unreviewed: "Not reviewed", rejected: "Rejected", deferred: "Deferred", unresolved: "Unresolved" };

// FF-38-R004: generation is off, but existing preparations stay readable.
// Read-only: no review or confirm here; a held outcome is only ever checked.
function RecoveryView({ onOpenDraft }) {
  const [rows, setRows] = useState(null);
  const [loadFailed, setLoadFailed] = useState("");
  const [details, setDetails] = useState({});
  const [rowStatus, setRowStatus] = useState({});
  useEffect(() => {
    let current = true;
    Promise.resolve(api.get(ROOT)).then((response) => {
      if (current) setRows(Array.isArray(response?.data?.preparations) ? response.data.preparations : []);
    }).catch((error) => { if (current) { setRows([]); setLoadFailed(message(error, "Existing preparations could not be loaded.")); } });
    return () => { current = false; };
  }, []);
  const say = (id, text) => setRowStatus((old) => ({ ...old, [id]: text }));
  const check = async (id) => {
    say(id, "");
    try {
      const response = await api.get(`${ROOT}/${encodeURIComponent(id)}/receipt-check`);
      setDetails((old) => ({ ...old, [id]: response?.data?.preparation || null }));
      if ((response?.data?.checked_commands || []).some((command) => command.state === "check_failed")) {
        say(id, "Some outcomes could not be checked right now and are still held.");
      }
    } catch (error) {
      setDetails((old) => ({ ...old, [id]: null }));
      say(id, message(error, "This preparation could not be fully checked. Outcomes that were not confirmed are still held."));
    }
  };
  const open = async (id, invoiceId) => {
    try {
      if (await onOpenDraft(invoiceId) === false) say(id, "This saved draft could not be opened.");
    } catch (error) { say(id, error?.message || "This saved draft could not be opened."); }
  };
  if (rows === null) return <p className="text-sm mt-2">Checking existing preparations…</p>;
  return <div className="mt-3 text-sm" aria-label="Existing AI invoice preparations">
    <h3 className="font-semibold">Existing preparations</h3>
    <p>New preparation is off. You can still check what earlier preparations saved. Nothing here creates, sends or changes an invoice.</p>
    {loadFailed ? <p role="status">{loadFailed}</p> : !rows.length ? <p>No existing preparations.</p> : <ul className="space-y-2 mt-2">{rows.map((row) => {
      const detail = details[row.id];
      const units = detail?.units;
      const saved = units ? units.filter((unit) => unit.state === "completed").length : row.completed_count;
      const total = units ? units.length : row.unit_count;
      return <li key={row.id} className="rounded border border-equine-hairline p-2">
        <p>{row.service_from} through {row.service_through} · {saved} of {total} saved as drafts</p>
        <button type="button" className="btn-secondary mt-1" onClick={() => check(row.id)}>Check saved drafts</button>
        {rowStatus[row.id] && <p role="status">{rowStatus[row.id]}</p>}
        {units && <ul className="mt-1">{units.map((unit) => <li key={unit.id}>
          {unit.evidence?.label || "Service"} · {UNIT_STATE[unit.state] || unit.state}
          {unit.state === "completed" && unit.outcome?.invoice_id && <> · {onOpenDraft ?
            <button type="button" className="underline" onClick={() => open(row.id, unit.outcome.invoice_id)}>{unit.outcome.invoice_number || "Open draft"}</button> :
            unit.outcome.invoice_number}</>}
          {unit.state === "outcome_unknown" && <> · Use manual Billing to look for this draft before creating another.</>}
        </li>)}</ul>}
      </li>;
    })}</ul>}
  </div>;
}

function Workspace({ onCreated, onOpenDraft, facilityLabel, recordId, onSwitch }) {
  const user = useAuth()?.user;
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const [draft, setDraft] = useState(() => ({ ...empty(), preparationId: recordId === "new" ? null : recordId }));
  const raw = useRef(draft);
  const [preparation, setPreparation] = useState(null);
  const [sources, setSources] = useState([]);
  const [options, setOptions] = useState(null);
  const [reviewed, setReviewed] = useState({});
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [recent, setRecent] = useState(null);
  const inFlight = useRef(false);
  const generation = useRef(0);
  const privacyLocked = useRef(false);
  const [locked, setLocked] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const put = (next) => { raw.current = next; setDraft(next); };
  const resetApprovals = () => { setReviewed({}); setConfirmed(false); };
  const authorityLock = () => {
    privacyLocked.current = true; setLocked(true); setSources([]); setPreparation(null); setOptions(null); resetApprovals();
    // Keep the encrypted pending body intact; a permission refusal is not a
    // receipt proving that the original action had no concurrent effect.
  };
  const clear = () => { generation.current += 1; if (recordId !== "new") { onSwitch("new"); return; } put(empty()); setPreparation(null); setSources([]); resetApprovals(); setStatus(""); setEpoch((v) => v + 1); };
  const recovery = useProtectedDraft({ adapter: "ai_invoice_preparation", recordId, sourceVersion: VERSION,
    resetToken: epoch, value: draft, label: "AI invoice preparation", onSubmit: async () => false,
    onRestore: (value) => {
      if (recordId !== "new" && value.preparationId !== recordId) { authorityLock(); return; }
      generation.current += 1;
      inFlight.current = false; setBusy(false);
      put({ ...empty(), ...value, selected: [], edits: Object.fromEntries(Object.entries(value.edits || {}).map(([id, line]) => [id, { ...line, billability_confirmed: false }])) });
      setPreparation(null); setSources([]); resetApprovals();
      setStatus("Private input restored. Reload the preparation and review it again. A retained request can only be checked by its original receipt.");
    }, onDiscard: clear,
    onLock: () => { generation.current += 1; privacyLocked.current = true; put(empty()); setPreparation(null); setSources([]); setOptions(null); setRecent(null); resetApprovals(); setLocked(true); setStatus(""); }
  });
  useEffect(() => {
    let current = true;
    Promise.all([api.get("/invoices/payers"), api.get("/horses")]).then(([p, h]) => {
      if (!current || privacyLocked.current) return;
      const payers = p?.data; const horses = h?.data;
      if (!Array.isArray(payers) || !Array.isArray(horses) || payers.some((row) => !row.id ||
        (row.payer_assignment_id && (!Number.isInteger(row.payer_assignment_version) || row.payer_assignment_version <= 0))) ||
        new Set(payers.map(payerKey)).size !== payers.length) throw new Error("Invalid payer choices");
      setOptions({ payers: payers.filter((row) => !String(row.billing_agreement_id || "").startsWith("tba_")), horses });
    }).catch(() => { if (current && !privacyLocked.current) setStatus("Current payer choices could not be loaded. Reopen this workspace before preparing a draft."); });
    return () => { current = false; generation.current += 1; };
  }, []);

  const start = () => { if (locked || inFlight.current) return null; inFlight.current = true; setBusy(true); setStatus(""); return generation.current; };
  const current = (token) => generation.current === token;
  const finish = (token) => { if (current(token)) { inFlight.current = false; setBusy(false); } };
  const acceptPreparation = (next, { preserveReviews = false, deferDraft = false } = {}) => {
    const initialResume = recordId !== "new" && next?.id === recordId && !recovery.restored && !raw.current.scope.owner_id && !Object.keys(raw.current.edits).length;
    if (!next?.id || !next.version || !Array.isArray(next.units) || next.units.length > 20 ||
      (raw.current.preparationId && next.id !== raw.current.preparationId) ||
      (!initialResume && Object.keys(raw.current.scope).some((key) => (next.scope?.[key] ?? null) !== (raw.current.scope[key] ?? null)))) throw new Error("Preparation response is incomplete or belongs to different context");
    setPreparation(next);
    const edits = Object.fromEntries(Object.entries(raw.current.edits).map(([id, line]) => [id, preserveReviews ? line : { ...line, billability_confirmed: false }]));
    next.units.forEach((unit) => { if (!edits[unit.id]) edits[unit.id] = editFor(unit); });
    const nextDraft = { ...raw.current, ...(initialResume ? { scope: { ...empty().scope, ...next.scope } } : {}), preparationId: next.id, edits, selected: [] };
    if (!deferDraft) put(nextDraft);
    setConfirmed(false);
    if (!preserveReviews) { setReviewed({}); setNeedsRefresh(false); }
    return nextDraft;
  };
  const applyOutcome = async (data, attempt, token) => {
    if (!current(token)) return;
    if (attempt.action !== "prepare" && (data?.preparation?.id !== raw.current.preparationId ||
      data?.command?.request_id !== attempt.body.request_id || data.command.action !== attempt.action)) throw new Error("Original receipt binding is unavailable");
    const adopted = acceptPreparation(data.preparation, { preserveReviews: true, deferDraft: true });
    const terminal = attempt.action === "prepare" ? data.preparation.state === "unconfirmed" : ["completed", "partial", "rejected"].includes(data.command.state);
    if (!terminal) { put(adopted); setStatus("The original request is still unresolved. Check its receipt; no automatic retry or new request is allowed."); return; }
    // Publish one terminal private value. Rendering adopted input with the old
    // pending command first lets autosave queue it behind this explicit write.
    const next = { ...adopted, pendingConfirmation: null };
    await recovery.preserve(next);
    if (!current(token)) return;
    put(next);
    if (attempt.action === "review" && data.command.state === "completed") {
      setReviewed((old) => {
        const result = Object.fromEntries(Object.entries(old).filter(([id, version]) => data.preparation.units.some((unit) => unit.id === id && unit.reviewed_version === version && unit.state === "reviewed")));
        attempt.body.lines.forEach((line) => {
          const unit = data.preparation.units.find((value) => value.id === line.id);
          if (unit?.state === "reviewed" && line.billability_confirmed) result[unit.id] = unit.reviewed_version;
        });
        return result;
      });
    }
    if (data.command?.state === "rejected") {
      resetApprovals(); setNeedsRefresh(true);
      setStatus("The exact request was rejected before adoption. Reload the current preparation and review it again before making a new request.");
    } else if (attempt.action === "confirm") {
      const completed = (data.command.outcomes || []).filter((outcome) => outcome.state === "completed").length;
      const requested = Object.keys(attempt.body.units).length;
      setStatus(completed === 0 ? "No draft creation was confirmed. Review each unit’s recorded outcome below." :
        completed === requested ? `${completed} of ${requested} selected units have confirmed unsent invoice drafts. Review their references below.` :
          `${completed} of ${requested} selected units have confirmed unsent invoice drafts. Review the remaining outcomes before taking further action.`);
    } else setStatus("Private preparation updated. Review each selected unit before saving a draft.");
    if (attempt.action === "confirm" && data.command.outcomes?.some((outcome) => outcome.state === "completed")) onCreated?.();
  };
  const submit = async (action, body) => {
    if (!recovery.ready || raw.current.pendingConfirmation) return;
    const token = start(); if (token === null) return;
    const attempt = { action, body };
    // The exact pending body becomes durable before any effectful request.
    const next = { ...raw.current, pendingConfirmation: attempt };
    let preserved = false;
    try {
      await recovery.preserve(next);
      if (!current(token)) return;
      preserved = true; put(next);
      const path = action === "prepare" ? ROOT : `${ROOT}/${encodeURIComponent(next.preparationId)}/${action}`;
      const response = await api.post(path, body);
      await applyOutcome(response.data, attempt, token);
    } catch (error) {
      if (current(token) && [401, 403].includes(error?.response?.status)) authorityLock();
      if (current(token)) setStatus(preserved ? "The outcome could not be confirmed. Keep this exact request and check its receipt; absence does not prove that no work happened." : "Private recovery could not retain the request. Nothing was submitted; keep your input here.");
    } finally { finish(token); }
  };
  const checkReceipt = async () => {
    const attempt = raw.current.pendingConfirmation;
    if (!attempt) return;
    const token = start(); if (token === null) return;
    try {
      const path = attempt.action === "prepare" ? `${ROOT}/create-receipts/${encodeURIComponent(attempt.body.request_id)}` :
        `${ROOT}/${encodeURIComponent(raw.current.preparationId)}/commands/${encodeURIComponent(attempt.body.request_id)}`;
      const { data } = await api.get(path);
      await applyOutcome(data, attempt, token);
    } catch (error) { if (current(token)) {
      if ([401, 403].includes(error?.response?.status)) authorityLock();
      setStatus("The original receipt is unavailable or unresolved. The exact request remains held; do not start a replacement.");
    } }
    finally { finish(token); }
  };
  const refresh = async () => {
    if (!raw.current.preparationId || raw.current.pendingConfirmation) return;
    const token = start(); if (token === null) return;
    try { const { data } = await api.get(`${ROOT}/${encodeURIComponent(raw.current.preparationId)}`); if (current(token)) acceptPreparation(data.preparation); }
    catch (error) { if (current(token)) {
      if ([401, 403].includes(error?.response?.status)) authorityLock();
      setStatus(message(error, "Current preparation could not be loaded."));
    } }
    finally { finish(token); }
  };
  const changeScope = (change) => { put({ ...raw.current, scope: { ...raw.current.scope, ...change }, sourceSelection: [], selected: [] }); setSources([]); resetApprovals(); };
  const choosePayer = (key) => {
    const payer = options?.payers.find((row) => payerKey(row) === key);
    changeScope({ owner_id: payer?.id || "", horse_id: payer?.horse_id || null, rider_id: payer?.rider_id || null, student_profile_id: payer?.student_profile_id || null,
      payer_assignment_id: payer?.payer_assignment_id || null, payer_assignment_version: payer?.payer_assignment_version || null, billing_agreement_id: payer?.billing_agreement_id || null });
  };
  const scopeReady = () => options?.payers.some((row) => payerKey(row) === (draft.scope.payer_assignment_id || draft.scope.owner_id)) &&
    validDate(draft.scope.service_from) && validDate(draft.scope.service_through) && draft.scope.service_from <= draft.scope.service_through &&
    Date.parse(draft.scope.service_through) - Date.parse(draft.scope.service_from) <= 366 * 86400000;
  const loadContext = async () => {
    if (!scopeReady() || draft.preparationId || draft.pendingConfirmation) return;
    const token = start(); if (token === null) return;
    try { const { data } = await api.post(`${ROOT}/context`, raw.current.scope); if (current(token)) {
      if (!Array.isArray(data?.sources)) throw new Error("Missing service context");
      setSources(data.sources); put({ ...raw.current, sourceSelection: [] }); resetApprovals();
    } } catch (error) { if (current(token)) {
      if ([401, 403].includes(error?.response?.status)) authorityLock();
      setStatus(message(error, "Service context could not be loaded."));
    } }
    finally { finish(token); }
  };
  const prepare = () => {
    const selected = sources.filter((source) => raw.current.sourceSelection.includes(source.key));
    if (!scopeReady() || !selected.length || selected.length > 20 || draft.preparationId || selected.some((source) => source.flags?.length)) return;
    submit("prepare", { request_id: requestId(), scope: raw.current.scope, sources: selected.map(({ kind, id, version }) => ({ kind, id, version })) });
  };
  const edit = (id, key, value) => {
    const line = { ...raw.current.edits[id], [key]: value };
    if (key !== "billability_confirmed") line.billability_confirmed = false;
    put({ ...raw.current, edits: { ...raw.current.edits, [id]: line }, selected: [] });
    setReviewed((old) => { const next = { ...old }; delete next[id]; return next; }); setConfirmed(false);
  };
  const saveReview = (unit) => {
    const line = raw.current.edits[unit.id]; const evidence = unit.current_evidence === null ? null : unit.current_evidence || unit.evidence;
    if (needsRefresh || !line || !readyLine(line) || held(unit) || !evidence || (line.disposition === "reviewed" && evidence.flags?.length)) return;
    submit("review", { request_id: requestId(), expected_version: preparation.version, lines: [{ ...line, source_version: evidence.version }] });
  };
  const eligible = (unit) => !needsRefresh && unit.state === "reviewed" && reviewed[unit.id] === unit.reviewed_version && !unit.evidence_changed && !unit.evidence.flags?.length;
  const confirm = () => {
    const units = (preparation?.units || []).filter((unit) => raw.current.selected.includes(unit.id));
    if (!confirmed || !units.length || units.some((unit) => !eligible(unit)) || !validDate(draft.issueDate) || (draft.dueDate && !validDate(draft.dueDate))) return;
    submit("confirm", { request_id: requestId(), expected_version: preparation.version,
      units: Object.fromEntries(units.map((unit) => [unit.id, unit.reviewed_version])), confirm_unsent_drafts: true, issue_date: draft.issueDate, due_date: draft.dueDate || null });
  };
  const openDraft = async (id) => {
    const token = start(); if (token === null) return;
    try { await onOpenDraft(id); }
    catch (error) { if (current(token)) {
      if ([401, 403].includes(error?.response?.status)) authorityLock();
      setStatus(message(error, "This saved draft could not be opened in the current invoice list. Refresh Billing to check current access."));
    } }
    finally { finish(token); }
  };
  const unresolved = () => Boolean(raw.current.pendingConfirmation) || Boolean(raw.current.preparationId &&
    (!preparation || preparation.state === "preparing" || preparation.units.some((unit) =>
      ["pending", "outcome_unknown"].includes(unit.state) || ["pending", "outcome_unknown"].includes(unit.outcome?.state))));
  const findPreparations = async () => {
    const token = start(); if (token === null) return;
    try {
      const { data } = await api.get(ROOT);
      if (!Array.isArray(data?.preparations) || data.preparations.length > 50 || data.preparations.some((row) =>
        typeof row.id !== "string" || !validDate(row.service_from) || !validDate(row.service_through) ||
        !Number.isInteger(row.unit_count) || !Number.isInteger(row.completed_count))) throw new Error("Invalid preparation list");
      if (current(token)) setRecent(data.preparations);
    } catch (error) { if (current(token)) {
      if ([401, 403].includes(error?.response?.status)) authorityLock();
      setRecent(null); setStatus("Your current preparations could not be loaded. No private input was changed.");
    } } finally { finish(token); }
  };
  const switchPreparation = async (nextId) => {
    if (!recovery.ready || unresolved()) return;
    const token = start(); if (token === null) return;
    try {
      const value = JSON.parse(JSON.stringify(raw.current));
      await recovery.preserve(value);
      if (!current(token)) return;
      if (recordId === "new" && value.preparationId) {
        await keepInvoicePreparation({ value, userId: user.id, barnId: barn, api, isCurrent: () => current(token) && !privacyLocked.current });
        if (!current(token)) return;
        // Destination acknowledgment precedes retiring only this legacy writer.
        // The existing recovery protocol retains its encrypted history; no DELETE.
        if (!await recovery.complete()) throw new Error("Private recovery could not finish the handoff.");
      }
      if (current(token)) onSwitch(nextId);
    } catch { if (current(token)) setStatus("Private input could not be safely handed off. Stay here; no new preparation or replacement request was started."); }
    finally { finish(token); }
  };
  if (locked) return <p role="status">Private invoice preparation is locked. Reopen it from an authorized session.</p>;
  const disabled = busy || Boolean(draft.pendingConfirmation) || !recovery.ready;
  const payerLabel = options?.payers.find((payer) => payerKey(payer) === (draft.scope.payer_assignment_id || draft.scope.owner_id))?.full_name || "Selected adult payer";
  const horses = options?.horses.filter((horse) => draft.scope.payer_assignment_id ? horse.id === draft.scope.horse_id : horse.owner_id === draft.scope.owner_id) || [];
  return <div className="mt-4 space-y-4">
    <RecoveryStatus recovery={recovery} />
    <div className="space-y-2" aria-label="Private preparation navigation">
      <button type="button" className="btn-secondary" disabled={busy || !recovery.ready} onClick={findPreparations}>Find my preparations</button>
      {draft.preparationId && <button type="button" className="btn-secondary ml-2" disabled={disabled || unresolved()} onClick={() => switchPreparation("new")}>Start another preparation</button>}
      <p className="text-sm">Switching keeps private input and saved draft references. Unresolved requests must be checked first. A new preparation requires a fresh source choice; any unfinished new input is restored.</p>
      {recent && <div><p>Up to 50 recent preparations you can currently access.</p>{recent.length === 0 && <p>No current preparations.</p>}
        <ul>{recent.map((row) => <li key={row.id}>{row.service_from} through {row.service_through} · {row.completed_count} of {row.unit_count} drafts saved · {String(row.state).replaceAll("_", " ")} · Reference {row.id.slice(-8)}
          <button type="button" className="btn-secondary ml-2" disabled={disabled || unresolved() || row.id === draft.preparationId} onClick={() => switchPreparation(row.id)}>Resume preparation {row.service_from} through {row.service_through}</button>
        </li>)}</ul></div>}
    </div>
    <p className="text-sm">AI suggests descriptions and questions only. Recorded service and configured prices do not prove billability or an agreed rate. Included or previously billed services cannot be adopted here.</p>
    {status && <p role="status" className="text-sm">{status}</p>}
    {draft.pendingConfirmation && <div className="rounded border p-3"><p>A {draft.pendingConfirmation.action} request is retained. Missing or pending receipts stay held.</p>
      <button type="button" className="btn-secondary" disabled={busy || !recovery.ready} onClick={checkReceipt}>Check original request receipt</button></div>}
    {!draft.preparationId && <fieldset disabled={disabled} className="space-y-3">
      <legend className="font-semibold">Choose payer and service period</legend>
      <label className="block">Adult payer<select className="input block" value={draft.scope.payer_assignment_id || draft.scope.owner_id} onChange={(event) => choosePayer(event.target.value)}>
        <option value="">Choose a current payer</option>{options?.payers.map((payer) => <option key={payerKey(payer)} value={payerKey(payer)}>{payer.full_name || "Payer"}{payer.payer_assignment_id ? ` · ${payer.reviewed_terms || "Designated responsibility"}` : ""}</option>)}
      </select></label>
      <label className="block">Horse (optional)<select className="input block" disabled={!!draft.scope.payer_assignment_id} value={draft.scope.horse_id || ""} onChange={(event) => changeScope({ horse_id: event.target.value || null })}>
        <option value="">No horse selected</option>{horses.map((horse) => <option value={horse.id} key={horse.id}>{horse.name}</option>)}
      </select></label>
      <label>Service from<input className="input block" type="date" value={draft.scope.service_from} onChange={(event) => changeScope({ service_from: event.target.value })} /></label>
      <label>Service through<input className="input block" type="date" value={draft.scope.service_through} onChange={(event) => changeScope({ service_through: event.target.value })} /></label>
      <button type="button" className="btn-secondary" disabled={!scopeReady()} onClick={loadContext}>Load service context</button>
      {sources.map((source) => <div className="rounded border p-3" key={source.key}><Evidence evidence={source} payerLabel={payerLabel} facilityLabel={facilityLabel} />
        <label><input type="checkbox" disabled={!!source.flags?.length || (!draft.sourceSelection.includes(source.key) && draft.sourceSelection.length >= 20)} checked={draft.sourceSelection.includes(source.key)} onChange={(event) => put({ ...raw.current, sourceSelection: event.target.checked ? [...raw.current.sourceSelection, source.key] : raw.current.sourceSelection.filter((id) => id !== source.key) })} /> Select {source.label}</label>
      </div>)}
      <button type="button" className="btn-primary" disabled={!draft.sourceSelection.length} onClick={prepare}>Prepare private suggestions</button>
    </fieldset>}
    {draft.preparationId && <div><button type="button" className="btn-secondary" disabled={disabled} onClick={refresh}>Reload current preparation</button>
      <p className="text-sm">Preparation reference: {draft.preparationId.slice(-8)}</p>
      <p className="text-sm">Reviewing a restored or refreshed preparation requires fresh confirmation. Raw edits remain private until an explicit review.</p></div>}
    {preparation && <>
      <p>Service period: {preparation.scope.service_from} through {preparation.scope.service_through} · Payer: {payerLabel} · Facility: {facilityLabel}</p>
      {preparation.state === "preparing" && <p>Generation is unresolved ({preparation.generation_status || "receipt pending"}). Retain the original request; no replacement generation is started.</p>}
      {preparation.units.map((unit) => {
        const line = draft.edits[unit.id] || editFor(unit); const evidence = unit.current_evidence === null ? null : unit.current_evidence || unit.evidence;
        const money = validateInvoiceDraftLine(line);
        const missingRate = String(line.unit_amount ?? "").trim() === "";
        const amountNeedsReview = money.cents === null || Number(line.quantity) > 1000000 || Number(line.unit_amount) > 1000000;
        return <section key={unit.id} aria-label={`Review ${unit.evidence.label}`} className="border rounded p-4 space-y-3">
          <h3 className="font-semibold">{unit.evidence.label} · {unit.state.replaceAll("_", " ")}</h3>
          <Evidence evidence={unit.evidence} payerLabel={payerLabel} facilityLabel={facilityLabel} title="Prepared service facts" />
          {unit.evidence_changed && <div role="alert"><p>Service evidence changed. Review the current facts before making a new decision.</p><Evidence evidence={evidence} payerLabel={payerLabel} facilityLabel={facilityLabel} title="Current service facts" /></div>}
          <div className="text-sm"><strong>Private AI suggestion</strong><p>{unit.suggestion?.description}</p><ul>{unit.suggestion?.questions?.map((question, index) => <li key={index}>{question}</li>)}</ul></div>
          {unit.outcome && <p>Draft outcome: {unit.outcome.state.replaceAll("_", " ")}{unit.outcome.reason ? ` · ${unit.outcome.reason.replaceAll("_", " ")}` : ""}
            {unit.outcome.invoice_id && <> · {unit.outcome.invoice_number || "Saved invoice"} (created as an unsent draft)
              {onOpenDraft ? <> · <button type="button" className="underline" disabled={busy} onClick={() => openDraft(unit.outcome.invoice_id)}>Open draft {unit.outcome.invoice_number || "in Billing"}</button></> :
                <> · Find this draft under {payerLabel} in All Invoices after reloading Billing.</>}</>}</p>}
          <div className="text-sm" aria-label="Reviewed line amount">
            <p>Line amount (USD): {amountNeedsReview ? "Needs review" : invoiceMoney(money.cents)}</p>
            {missingRate ? <p>Agreed rate needs review: no price entered. Enter the agreed rate, including 0 for a free service.</p> :
              money.errors.unit_amount ? <p>Agreed rate needs review: {money.errors.unit_amount}</p> : null}
            {money.errors.quantity && <p>Quantity needs review: {money.errors.quantity}</p>}
            {money.errors.amount && <p>Line amount needs review: {money.errors.amount}</p>}
            {(Number(line.quantity) > 1000000 || Number(line.unit_amount) > 1000000) && <p>Line amount needs review: quantity and rate must each be at most 1,000,000.</p>}
            <p>Calculated from the human-entered quantity and agreed unit rate. No tax or additional charge is inferred; billability and the rate source still need your review.</p>
          </div>
          {!held(unit) && <fieldset disabled={disabled || needsRefresh || !evidence} className="space-y-2">
            <legend>Human review</legend>
            <p className="text-sm">A billable decision needs a positive quantity, unit, nonnegative agreed rate, rate source and your explicit billability confirmation.</p>
            <label className="block">Decision<select className="input block" value={line.disposition} onChange={(event) => edit(unit.id, "disposition", event.target.value)}>
              <option value="unresolved">Unresolved</option><option value="reviewed" disabled={!!evidence?.flags?.length}>Billable after review</option><option value="included">Included; do not bill</option><option value="rejected">Reject</option><option value="deferred">Defer</option>
            </select></label>
            {[["description", "Description", 500], ["quantity", "Quantity", 30], ["unit", "Unit", 40], ["unit_amount", "Agreed unit rate (USD)", 30], ["rate_source_reference", "Agreed-rate source", 500], ["review_note", "Review note", 1000]].map(([key, label, maxLength]) =>
              <label className="block" key={key}>{label}<input className="input block" value={line[key]} maxLength={maxLength} onChange={(event) => edit(unit.id, key, event.target.value)} /></label>)}
            <label className="block"><input type="checkbox" checked={line.billability_confirmed} onChange={(event) => edit(unit.id, "billability_confirmed", event.target.checked)} /> I reviewed this service’s billability and agreed rate.</label>
            <button type="button" className="btn-secondary" disabled={!readyLine(line) || (line.disposition === "reviewed" && !!evidence?.flags?.length)} onClick={() => saveReview(unit)}>Save private review</button>
          </fieldset>}
          <label className="block"><input type="checkbox" disabled={disabled || !eligible(unit)} checked={draft.selected.includes(unit.id)} onChange={(event) => { put({ ...raw.current, selected: event.target.checked ? [...raw.current.selected, unit.id] : raw.current.selected.filter((id) => id !== unit.id) }); setConfirmed(false); }} /> Select this reviewed unit for an unsent invoice draft</label>
        </section>;
      })}
      <fieldset disabled={disabled} className="space-y-2">
        <legend className="font-semibold">Confirm selected drafts</legend>
        <label>Draft issue date<input type="date" className="input block" value={draft.issueDate} onChange={(event) => { put({ ...raw.current, issueDate: event.target.value }); setConfirmed(false); }} /></label>
        <label>Draft due date (optional)<input type="date" className="input block" value={draft.dueDate} onChange={(event) => { put({ ...raw.current, dueDate: event.target.value }); setConfirmed(false); }} /></label>
        <p>{draft.selected.length} selected unit(s). Each creates one separate unsent invoice draft. Nothing is sent or paid.</p>
        <label className="block"><input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} /> I confirm these exact reviewed units as unsent drafts.</label>
        <button type="button" className="btn-primary" disabled={!confirmed || !draft.selected.length || !validDate(draft.issueDate) || (Boolean(draft.dueDate) && !validDate(draft.dueDate))} onClick={confirm}>Save selected unsent drafts</button>
      </fieldset>
    </>}
  </div>;
}
