import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { putToIntent, sha256Hex } from "../lib/uploads";
import { CORRECTION_LABELS, CorrectForm, INJURY_FIELDS, MARKS, MarkForm, VET_FIELDS, fieldsAt, requestFileRoute } from "./ClinicalCorrection";

// FF-06-R008-B: the owner side asks for a correction of a vet record, an injury or a provider's result
// (core/clinical_correction_requests.py). The server says whether this person may ask (can_ask) and what each request's
// status reads as (words): while its switch is off every read here is a 404, and nothing is drawn. Staff answer a barn
// entry's request through R008-A's own correction and marking forms, opened from the request.

const FILE_TYPES = "application/pdf,image/jpeg,image/png";
const AS = { owner: "owner", guardian: "guardian of the minor owner" };
const KIND_CHOICES = {
  vet_records: [["typed_wrong", "It was typed wrong"], ["marking", "It shouldn't be on the record as it is"], ["finding", "The vet's finding is wrong"]],
  injuries: [["typed_wrong", "It was typed wrong"], ["marking", "It shouldn't be on the record as it is"]],
};
const FIELDS = { vet_records: VET_FIELDS, injuries: INJURY_FIELDS };

const detail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return typeof d === "string" ? d : fallback;
};
const operationId = () => `ask-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

async function uploadEvidence(file) {
  const made = await api.post("/messages/attachments/upload-intent", { filename: file.name, mime_type: file.type, byte_size: file.size });
  const id = made.data.attachment.id;
  await putToIntent(made.data.upload, file);
  const sha256 = await sha256Hex(file);
  await api.post(`/messages/attachments/${encodeURIComponent(id)}/confirm`, { byte_size: file.size, ...(sha256 ? { sha256 } : {}) });
  return id;
}

async function openFile(request, file) {
  try {
    const got = await api.get(requestFileRoute(request, file), { responseType: "blob" });
    const url = URL.createObjectURL(got.data);
    const link = document.createElement("a");
    link.href = url;
    link.download = file.filename || "evidence";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (err) {
    toast.error(detail(err, "The file couldn't be opened."));
  }
}

function Files({ request }) {
  const files = request?.attachments || [];
  if (!files.length) return null;
  return (
    <div className="flex flex-wrap gap-2">
      {files.map((file) => (file.withheld
        // FF-31-R002 PR C: a withheld file is named in words only, with nothing to open.
        ? <span key={file.id} className="text-equine-ink min-h-11 px-1 inline-flex items-center"
          data-testid={`correction-request-file-withheld-${file.id}`}>File withheld</span>
        : <button key={file.id} type="button" className="text-equine-navy underline min-h-11 px-1" onClick={() => openFile(request, file)}
          data-testid={`correction-request-file-${file.id}`}>{file.filename || "Evidence"}</button>
      ))}
    </div>
  );
}

// ---------------- The owner side ----------------

const AskContext = createContext(null);

const switchedOff = (err) => err?.response?.status === 404;

// A read that failed for any other reason says so, with a retry: it never reads as "no requests".
function ReadFailed({ testid, what, onRetry }) {
  return (
    <div role="alert" className="text-sm space-y-2" data-testid={testid}>
      <p>{what} could not be loaded.</p>
      <button type="button" className="btn-secondary min-h-11" onClick={onRetry}>Try again</button>
    </div>
  );
}

export function ClinicalAskProvider({ horseId, children }) {
  const [state, setState] = useState({ canAsk: false, mine: [], failed: false });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const got = await api.get(`/horses/${encodeURIComponent(horseId)}/clinical-correction-requests`);
        if (live) setState({ canAsk: got?.data?.can_ask === true, mine: got?.data?.requests || [], failed: false });
      } catch (err) {
        // A 404 (the switch off, or a horse this person can't ask about) offers nothing and says nothing. Any other
        // failure says so: a request waiting on this page, and its Withdraw, would otherwise vanish without a word.
        if (live) setState({ canAsk: false, mine: [], failed: !switchedOff(err) });
      }
    })();
    return () => { live = false; };
  }, [horseId, attempt]);
  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  // How many entries on the page could be asked about. The failure line shows only when there is one: a page whose
  // own read failed has none, and says so itself.
  const [entries, setEntries] = useState(0);
  const shown = useCallback(() => { setEntries((n) => n + 1); return () => setEntries((n) => n - 1); }, []);
  const value = useMemo(() => ({ canAsk: state.canAsk, mine: state.mine, horseId, reload, shown }),
    [state, horseId, reload, shown]);
  return (
    <AskContext.Provider value={value}>
      {state.failed && entries > 0 && <ReadFailed testid="correction-ask-failed" what="Your correction requests for this horse" onRetry={reload} />}
      {children}
    </AskContext.Provider>
  );
}

function AskedLine({ request, onChanged }) {
  const [busy, setBusy] = useState(false);
  const withdraw = async () => {
    setBusy(true);
    try {
      await api.post(`/clinical-correction-requests/${encodeURIComponent(request.id)}/withdraw`);
      toast.success("Withdrawn.");
      onChanged?.();
    } catch (err) {
      toast.error(detail(err, "It wasn't withdrawn."));
    } finally { setBusy(false); }
  };
  return (
    <div className="mt-1.5 text-sm text-equine-inkMuted" data-testid={`correction-asked-${request.record_id}`}>
      <span>Correction asked · {request.words}</span>
      {request.status === "pending" && (
        <button type="button" className="ml-2 text-equine-navy underline min-h-11 px-1" disabled={busy} onClick={withdraw}
          data-testid={`correction-withdraw-${request.id}`}>Withdraw</button>
      )}
    </div>
  );
}

// The form works from the entry as it was when it opened: a refresh meanwhile never becomes part of what it asks.
function AskForm({ row: current, collection, resultVersion, horseId, onDone, onCancel }) {
  const [row] = useState(() => current);
  const provider = collection === "provider_visits";
  const fields = FIELDS[collection] || [];
  const [kind, setKind] = useState(provider ? null : "typed_wrong");
  const [values, setValues] = useState(() => Object.fromEntries(fields.map(([k]) => [k, row[k] ?? ""])));
  const [state, setState] = useState("entered_in_error");
  const [reason, setReason] = useState("");
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [operation] = useState(operationId);
  const submit = async (e) => {
    e.preventDefault();
    const body = { collection, record_id: row.id, reason, operation_id: operation };
    if (provider) body.result_version = resultVersion;
    else body.kind = kind;
    if (kind === "typed_wrong") {
      body.changes = {};
      fields.forEach(([k, , type]) => {
        const raw = values[k];
        const next = type === "number" ? (raw === "" ? null : Number(raw)) : (raw === "" ? null : raw);
        const before = row[k] === "" ? null : (row[k] ?? null);
        if (before !== next) body.changes[k] = next;
      });
    }
    if (kind === "marking") body.state = state;
    setBusy(true);
    try {
      if (file) body.attachment_ids = [await uploadEvidence(file)];
      const made = await api.post(`/horses/${encodeURIComponent(horseId)}/clinical-correction-requests`, body);
      toast.success(made.data?.request?.words || "Asked.");
      onDone?.();
    } catch (err) {
      toast.error(detail(err, "The request wasn't sent."));
    } finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} className="mt-2 space-y-2 text-sm" data-testid={`correction-ask-form-${row.id}`}>
      {!provider && (
        <label className="block text-equine-inkMuted">What's wrong with it?
          <select className="input-field mt-1 w-full" value={kind} onChange={(e) => setKind(e.target.value)} data-testid="correction-ask-kind">
            {(KIND_CHOICES[collection] || []).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </label>
      )}
      {kind === "typed_wrong" && fields.map(([k, label, type]) => (
        <label key={k} className="block text-equine-inkMuted">{label}
          {type === "textarea"
            ? <textarea className="input-field mt-1 w-full" value={values[k]} onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))} data-testid={`correction-ask-field-${k}`} />
            : <input className="input-field mt-1 w-full" type={type || "text"} value={values[k]} onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))} data-testid={`correction-ask-field-${k}`} />}
        </label>
      ))}
      {kind === "marking" && (
        <label className="block text-equine-inkMuted">It should be marked as
          <select className="input-field mt-1 w-full" value={state} onChange={(e) => setState(e.target.value)} data-testid="correction-ask-state">
            {MARKS.map((m) => <option key={m} value={m}>{CORRECTION_LABELS[m]}</option>)}
          </select>
        </label>
      )}
      <label className="block text-equine-inkMuted">{provider ? "What's wrong with this result, and why?" : "Why?"}
        <textarea className="input-field mt-1 w-full" required value={reason} onChange={(e) => setReason(e.target.value)} data-testid="correction-ask-reason" />
      </label>
      <label className="block text-equine-inkMuted">A document or photo that shows it (optional: PDF, JPEG or PNG)
        <input className="mt-1 block min-h-11" type="file" accept={FILE_TYPES} onChange={(e) => setFile(e.target.files?.[0] || null)} data-testid="correction-ask-file" />
      </label>
      <div className="flex gap-2">
        <button type="submit" className="btn-primary min-h-11" disabled={busy} data-testid="correction-ask-send">Send the request</button>
        <button type="button" className="btn-secondary min-h-11" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

// "Ask for a correction" on an entry the owner side reads, or the request waiting on it. One nobody here can review
// shows its words and leaves the entry open to another request (say, "typed wrong" after "the vet's finding is wrong").
// An entry already marked can't be changed, so nothing is offered on it.
export function AskForCorrection({ row, collection, resultVersion }) {
  const ctx = useContext(AskContext);
  const [open, setOpen] = useState(false);
  const shown = ctx?.shown;
  const askable = Boolean(row?.id) && !MARKS.includes(row?.correction_state);
  useEffect(() => (askable && shown ? shown() : undefined), [askable, shown]);
  if (!ctx?.canAsk || !askable) return null;
  const mine = ctx.mine.filter((r) => r.record_id === row.id && r.collection === collection);
  const waiting = mine.find((r) => r.status === "pending");
  if (waiting) return <AskedLine request={waiting} onChanged={ctx.reload} />;
  const unresolved = mine.find((r) => r.status === "unresolved");
  return (
    <>
      {unresolved && <AskedLine request={unresolved} onChanged={ctx.reload} />}
      {open
        ? <AskForm row={row} collection={collection} resultVersion={resultVersion} horseId={ctx.horseId}
          onDone={() => { setOpen(false); ctx.reload(); }} onCancel={() => setOpen(false)} />
        : <button type="button" className="mt-1.5 text-sm text-equine-navy underline min-h-11 px-1" onClick={() => setOpen(true)}
          data-testid={`correction-ask-${row.id}`}>{unresolved ? "Ask for another correction" : "Ask for a correction"}</button>}
    </>
  );
}

// ---------------- The barn's staff ----------------

const StaffContext = createContext(null);

export function StaffCorrectionRequestsProvider({ children }) {
  const [items, setItems] = useState([]);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const got = await api.get("/clinical-correction-requests");
        if (live) { setItems(got?.data?.requests || []); setFailed(false); }
      } catch (err) {
        if (live) { setItems([]); setFailed(!switchedOff(err)); }   // a 404 while the switch is off says nothing
      }
    })();
    return () => { live = false; };
  }, [attempt]);
  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  const value = useMemo(() => ({ items, reload }), [items, reload]);
  return (
    <StaffContext.Provider value={value}>
      {failed && <ReadFailed testid="correction-requests-failed" what="Owners' correction requests" onRetry={reload} />}
      {children}
    </StaffContext.Provider>
  );
}

function AskedFor({ request, fields }) {
  const labels = Object.fromEntries(fields.map(([k, label]) => [k, label]));
  if (request.kind === "typed_wrong") {
    return Object.entries(request.changes || {}).map(([k, v]) => (
      <div key={k}>{labels[k] || k.replace(/_/g, " ")}: {v === null || v === "" ? "nothing" : String(v)}</div>
    ));
  }
  if (request.kind === "marking") return <div>Mark it as {(CORRECTION_LABELS[request.state] || "changed").toLowerCase()}</div>;
  return <div>The vet's finding is wrong</div>;
}

function DeclineForm({ request, onDone, onCancel }) {
  const [explanation, setExplanation] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    try {
      await api.post(`/clinical-correction-requests/${encodeURIComponent(request.id)}/decline`, { explanation });
      toast.success("Declined. The owner is told why.");
      onDone?.();
    } catch (err) {
      toast.error(detail(err, "It wasn't declined."));
      if (err?.response?.status === 409) onDone?.();
    } finally { setBusy(false); }
  };
  return (
    <form onSubmit={submit} className="mt-2 space-y-2" data-testid={`correction-decline-form-${request.id}`}>
      <label className="block text-equine-inkMuted">Why isn't it being changed? The owner reads this.
        <textarea className="input-field mt-1 w-full" required value={explanation} onChange={(e) => setExplanation(e.target.value)} data-testid="correction-decline-explanation" />
      </label>
      <div className="flex gap-2">
        <button type="submit" className="btn-primary min-h-11" disabled={busy} data-testid="correction-decline-send">Decline</button>
        <button type="button" className="btn-secondary min-h-11" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function StaffRequest({ request, row, kind, fields, replacements, onSaved }) {
  const [mode, setMode] = useState(null);   // null, "correct", "mark" or "decline"
  const done = () => { setMode(null); onSaved?.(); };
  // 3b: how much of it this reader may apply, judged on the request's horse (a marking needs "all"); without it, Decline only.
  const level = request.changed_since ? null : request.can_apply;
  return (
    <li className="rounded border border-equine-hairline p-2 space-y-1" data-testid={`correction-request-${request.id}`}>
      <div className="text-equine-ink">Correction asked by {request.requested_by_name || "the owner"} ({AS[request.requested_as] || "owner"}) · {fmtDate(request.created_at)}</div>
      <AskedFor request={request} fields={fields} />
      {request.reason ? <div>Their reason: {request.reason}</div>
        : <div className="text-equine-inkMuted">Their reason was removed when their account was deleted.</div>}
      <Files request={request} />
      {!request.can_decide && <div data-testid={`correction-request-words-${request.id}`}>{request.words}</div>}
      {request.can_decide && request.changed_since && <div>This entry changed since it was asked, so this request can't be applied. Declining tells the owner why; they may ask again.</div>}
      {request.can_decide && mode === null && (
        <div className="flex flex-wrap gap-2">
          {request.kind !== "marking" && (level === "all" || level === "shared") && (
            <button type="button" className="btn-secondary min-h-11" onClick={() => setMode("correct")} data-testid={`correction-request-correct-${request.id}`}>Correct from this request</button>
          )}
          {level === "all" && (
            <button type="button" className="btn-secondary min-h-11" onClick={() => setMode("mark")} data-testid={`correction-request-mark-${request.id}`}>Mark from this request</button>
          )}
          <button type="button" className="btn-secondary min-h-11" onClick={() => setMode("decline")} data-testid={`correction-request-decline-${request.id}`}>Decline</button>
        </div>
      )}
      {mode === "correct" && <CorrectForm row={row} kind={kind} fields={fieldsAt(level, fields)} request={request} onDone={done}
        onCancel={() => setMode(null)} />}
      {mode === "mark" && <MarkForm row={row} kind={kind} replacements={replacements} request={request} onDone={done} onCancel={() => setMode(null)} />}
      {mode === "decline" && <DeclineForm request={request} onDone={done} onCancel={() => setMode(null)} />}
    </li>
  );
}

// The owner side's open requests on one entry, for staff who may decide them (the server sends only theirs).
export function RowCorrectionRequests({ row, kind, fields, replacements, onSaved }) {
  const ctx = useContext(StaffContext);
  const items = (ctx?.items || []).filter((r) => r.record_id === row?.id);
  if (!items.length) return null;
  const saved = () => { ctx.reload(); onSaved?.(); };
  return (
    <ul className="mt-1.5 space-y-2 text-sm text-equine-inkMuted" data-testid={`correction-requests-${row.id}`}>
      {items.map((request) => <StaffRequest key={request.id} request={request} row={row} kind={kind} fields={fields}
        replacements={replacements} onSaved={saved} />)}
    </ul>
  );
}

// ---------------- My Requests ----------------

const WHAT = { vet_records: "A vet record", injuries: "An injury", provider_visits: "A provider's visit result" };

function ReceiptWithdraw({ request, onDone }) {
  const [busy, setBusy] = useState(false);
  const withdraw = async () => {
    setBusy(true);
    try {
      await api.post(`/clinical-correction-requests/${encodeURIComponent(request.id)}/withdraw`);
      toast.success("Withdrawn.");
      onDone?.();
    } catch (err) {
      toast.error(detail(err, "It wasn't withdrawn."));
      if (err?.response?.status === 409) onDone?.();   // answered meanwhile: read it again
    } finally { setBusy(false); }
  };
  return (
    <button type="button" className="text-equine-navy underline min-h-11 px-1" disabled={busy} onClick={withdraw}
      data-testid={`clinical-receipt-withdraw-${request.id}`}>Withdraw</button>
  );
}

export function ClinicalRequestReceipts({ wanted, onCount }) {
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [next, setNext] = useState(null);   // the cursor of the next page of older receipts, when there is one
  const [olderFailed, setOlderFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const reads = useRef(0);   // which read of the first page the list on screen came from
  const older = async () => {
    setOlderFailed(false);
    const asked = reads.current;
    try {
      const got = await api.get("/me/clinical-correction-requests", { params: { before: next } });
      // The list was read again meanwhile (a withdrawal, say): this page was asked for the list before it, so it is
      // dropped, and neither the refreshed list nor its cursor is touched.
      if (reads.current !== asked) return;
      const fresh = got?.data?.requests || [];
      // By id: a request that stopped waiting since the first page comes back here as closed, and replaces its row.
      setItems((current) => {
        const newer = new Map(fresh.map((r) => [r.id, r]));
        const kept = (current || []).map((r) => newer.get(r.id) || r);
        const known = new Set(kept.map((r) => r.id));
        return [...kept, ...fresh.filter((r) => !known.has(r.id))];
      });
      setNext(got?.data?.next || null);
    } catch (_) {
      if (reads.current === asked) setOlderFailed(true);
    }
  };
  useEffect(() => {
    let live = true;
    reads.current += 1;
    (async () => {
      try {
        const got = await api.get("/me/clinical-correction-requests");
        if (live) { setItems(got?.data?.requests || []); setNext(got?.data?.next || null); setFailed(false); }
      } catch (err) {
        if (!live) return;
        setItems([]);
        setFailed(!switchedOff(err));   // a 404 while the switch is off: the section stays hidden
      }
    })();
    return () => { live = false; };
  }, [attempt]);
  // A failed read reports no count: the page never says "none asked" beside "could not be loaded".
  useEffect(() => { if (items) onCount?.(failed ? null : items.length); }, [items, failed, onCount]);
  useEffect(() => {
    if (!wanted || !items?.length) return;
    document.querySelector(`[data-testid="clinical-receipt-${CSS.escape(wanted)}"]`)?.scrollIntoView?.({ block: "center" });
  }, [wanted, items]);
  if (failed) return <ReadFailed testid="clinical-receipts-failed" what="Your correction requests" onRetry={() => setAttempt((n) => n + 1)} />;
  if (!items?.length) return null;
  return (
    <section className="space-y-2" aria-labelledby="clinical-receipts-title" data-testid="clinical-receipts">
      <h2 id="clinical-receipts-title" className="font-display text-2xl">Health Record Corrections</h2>
      <ul className="space-y-3">
        {items.map((r) => (
          <li key={r.id} className={`rounded border p-3 text-sm space-y-1 ${r.id === wanted ? "border-equine-navy" : "border-equine-hairline"}`}
            data-testid={`clinical-receipt-${r.id}`}>
            <div className="font-medium">{WHAT[r.collection] || "An entry"}{r.horse_name ? ` · ${r.horse_name}` : ""}</div>
            <div className="text-equine-inkMuted">Asked {fmtDate(r.created_at)}: {r.reason}</div>
            <div data-testid={`clinical-receipt-words-${r.id}`}>{r.words}</div>
            {r.status === "pending" && <ReceiptWithdraw request={r} onDone={() => setAttempt((n) => n + 1)} />}
          </li>
        ))}
      </ul>
      {next && (
        <div className="space-y-1" data-testid="clinical-receipts-truncated">
          <p className="text-sm text-equine-inkMuted">Every waiting request is listed; of the rest, the most recent are shown.</p>
          <button type="button" className="btn-secondary min-h-11" onClick={older} data-testid="clinical-receipts-older">Show older requests</button>
          {olderFailed && <p role="alert" className="text-sm">Older requests could not be loaded. Try again.</p>}
        </div>
      )}
    </section>
  );
}
