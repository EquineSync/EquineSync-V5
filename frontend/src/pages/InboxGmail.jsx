import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import ReceiptIntakeReview from "../components/ReceiptIntakeReview";
import { openProtectedFile } from "../lib/openProtectedFile";
import {
  FAILED_DRAFT, GMAIL_NOT_CONFIRMED, INBOX_HOME, IMPORT_TYPES, PAUSE_REASONS, draftKey, errorText, formatSize, gmailReturnProblem,
  importRequestId, inboxCapabilities, parseSenders, startGmailConnect, takeGmailReturn, typeLabel,
} from "../lib/inboxGmail";

const button = "btn-secondary";

function PartRow({ messageId, subject, part, onImported }) {
  const [type, setType] = useState(IMPORT_TYPES[0][0]);
  // An already-imported part keeps its source; its type is fetched again before a draft is made.
  const [state, setState] = useState(part.imported_source_id ? { sourceId: part.imported_source_id, already: true } : null);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  const label = part.kind === "body" ? "email text" : part.filename || "attachment";
  const named = `${label} (${subject || "no subject"})`;

  const runOnce = async (work) => {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true); setError("");
    try { await work(); } finally { inFlight.current = false; setBusy(false); }
  };
  const importPart = async (sourceType) => {
    const { data } = await api.post("/inbox/gmail/import", {
      request_id: importRequestId(messageId, part.part_id), message_id: messageId, part_id: part.part_id, source_type: sourceType,
    });
    return { sourceId: data.source.id, sourceType: data.source.source_type, reviewRequired: data.source.receipt_review_required, already: data.already_imported };
  };
  const doImport = () => runOnce(async () => {
    try { setState(await importPart(type)); onImported?.(messageId); }
    catch (e) { setError(errorText(e, "The import could not be confirmed. Nothing was saved as an official record; try again.")); }
  });
  const readPriorDraft = async (source, key) => {
    setState({ ...source, priorRequest: key });
    let job;
    try {
      const { data } = await api.get(`/ai/draft-jobs/create-receipts/${encodeURIComponent(key)}`);
      job = data?.job;
    } catch {
      setError("The earlier draft request could not be verified. Check its receipt again.");
      return;
    }
    if (!job?.id || job.source_id !== source.sourceId || job.source_type !== source.sourceType
        || job.requested_output !== "draft_extraction" || job.workflow_id) {
      setError("The earlier draft receipt could not be matched to this import.");
      return;
    }
    if (job.output_removed) {
      setState({ ...source, priorRequest: null, removed: true });
    } else if (["draft_ready", "draft_needs_manual_review"].includes(job.status)) {
      setState({ ...source, priorRequest: null, drafted: true, replayed: true });
    } else if (job.status === "extraction_failed") {
      setState({ ...source, priorRequest: null });
      setAttempt(n => n + 1);
      setError("The earlier draft attempt failed. Create AI draft again to start a new attempt.");
    } else {
      setError("The earlier draft request has no confirmed result yet. Check its receipt again.");
    }
  };
  const createDraft = () => runOnce(async () => {
    let source = state;
    try {
      source = state.sourceType ? state : { ...state, ...(await importPart(type)) };
      setState(source);
      if (source.reviewRequired && !source.confirmed) return;
      const { data } = await api.post("/ai/draft-jobs", { idempotency_key: draftKey(source.sourceId, attempt), ...(source.confirmed ? { receipt_review_version: source.confirmed.version } : {}), source_type: source.sourceType, source_id: source.sourceId });
      if (FAILED_DRAFT.has(data?.job?.status)) {
        setAttempt((n) => n + 1);
        setError("That draft attempt did not finish. The imported file is kept; Create AI draft again to start a new attempt.");
        return;
      }
      setState({ ...source, drafted: true, replayed: Boolean(data?.create_replayed) });
    } catch (e) {
      if (source.reviewRequired && e?.response?.status === 409 && e.response.data?.detail?.code === "create_request_conflict") {
        await readPriorDraft(source, draftKey(source.sourceId, attempt));
        return;
      }
      if (["receipt_review_required", "receipt_budget_exhausted"].includes(e?.response?.data?.detail?.code)) {
        setState(prev => ({ ...prev, confirmed: null }));
      }
      setError(errorText(e, "The draft could not be started. The imported file is kept; try again from here."));
    }
  });
  // FF-40-R002: the person who imported a PDF opens the exact file the import kept, with or without a draft. The server
  // serves it only to them, in the barn it was imported into, and checks that again after fetching it; a refusal says
  // nothing about the file, so neither does this.
  const isPdf = part.kind !== "body" && part.mime_type === "application/pdf";
  const openPdf = () => runOnce(async () => {
    try { await openProtectedFile(`/inbox/gmail/imports/${encodeURIComponent(state.sourceId)}/original`, "imported.pdf"); }
    catch { setError("The imported PDF couldn't be opened here. Nothing was changed."); }
  });

  return (
    <li className="border rounded p-3" data-testid={`inbox-part-${messageId}-${part.part_id || "body"}`}>
      <p className="font-medium">{part.kind === "body" ? "Email text" : part.filename || "Attachment"} <span className="text-sm opacity-70">{part.mime_type} · {formatSize(part.size)}</span></p>
      {!part.importable ? <p className="text-sm">{part.reason || "This part can't be imported."}</p>
        : !state ? (
          <div className="flex flex-wrap gap-2 items-center mt-2">
            <label className="text-sm">Import as{" "}
              <select value={type} onChange={(e) => setType(e.target.value)} disabled={busy} aria-label={`Import ${named} as`}>
                {IMPORT_TYPES.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
              </select>
            </label>
            <button className={button} disabled={busy} onClick={doImport} aria-label={`Import ${named}`}>Import</button>
          </div>
        ) : (
          <div className="mt-2 text-sm space-y-2">
            <p>{state.already ? `Already imported${state.sourceType ? ` as ${typeLabel(state.sourceType)}` : ""}.` : "Imported as a private AI source."} Nothing is an official record until you review it.</p>
            {isPdf && <button className={button} disabled={busy} onClick={openPdf} aria-label={`Open the imported PDF ${named}`}>Open the Imported PDF</button>}
            {state.reviewRequired && !state.confirmed && <ReceiptIntakeReview sourceId={state.sourceId} sourceType={state.sourceType} manualSourceId={state.manualSourceId}
              showOriginal={false}
              onManualSelected={id => setState(prev => ({ ...prev, manualSourceId: id }))}
              onConfirmed={result => setState({ ...state, confirmed: result })} />}
            {state.confirmed && !state.priorRequest && !state.removed && <><p>Confirmed for private AI drafts in barn {state.confirmed.barn_id}.</p>
              <button type="button" disabled={busy} onClick={() => setState({ ...state, confirmed: null })}>Review Destination Again</button></>}
            {state.priorRequest && !state.drafted && <button className={button} disabled={busy} onClick={() => runOnce(() => readPriorDraft(state, state.priorRequest))}>Check Earlier Draft Receipt</button>}
            {state.removed && <p>The earlier draft output was removed.</p>}
            {!state.drafted && !state.priorRequest && !state.removed && (!state.reviewRequired || state.confirmed) && <button className={button} disabled={busy} onClick={createDraft} aria-label={`Create AI draft from ${named}`}>Create AI Draft</button>}
            {state.drafted && <p>{state.replayed ? "A draft for this file was already started." : "Draft started."} <Link className="underline" to="/ai-automation">Review it in AI Assistant</Link>.</p>}
          </div>
        )}
      {error && <p role="alert" className="text-sm mt-2">{error}</p>}
    </li>
  );
}

function MessageList({ messages, emptyText, onDismiss }) {
  const [imported, setImported] = useState(() => new Set());
  if (!messages.length) return <p className="text-sm">{emptyText}</p>;
  const markImported = (messageId) => setImported((prev) => new Set(prev).add(messageId));
  return (
    <ul className="space-y-3">
      {messages.map((m) => (
        <li key={m.id || m.message_id}>
          <Card hover={false}>
            <p className="font-medium">{m.subject || "(no subject)"}</p>
            <p className="text-sm opacity-80">{m.sender || "unknown sender"}{m.date ? ` · ${new Date(m.date).toLocaleDateString()}` : ""}</p>
            <ul className="space-y-2 mt-3">
              {(m.parts || []).map((p) => <PartRow key={p.part_id} messageId={m.message_id} subject={m.subject} part={p} onImported={markImported} />)}
              {!(m.parts || []).length && <li className="text-sm">No attachment or plain text to import.</li>}
            </ul>
            {onDismiss && !imported.has(m.message_id) && (
              <button className={`${button} mt-3`} onClick={() => onDismiss(m.id)} aria-label={`Dismiss ${m.subject || "message"}`}>Dismiss</button>
            )}
          </Card>
        </li>
      ))}
    </ul>
  );
}

function DailyCheck({ caps, conn, busy, onSave }) {
  const rec = conn.recurrence || {};
  const [senders, setSenders] = useState((rec.filters?.senders || []).join(", "));
  const [subject, setSubject] = useState(rec.filters?.subject_contains || "");
  const active = conn.status === "active";
  return (
    <Card className="mt-4" hover={false}>
      <h2 className="font-display text-xl">Daily Check (Optional)</h2>
      <p className="text-sm mt-1">Once a day, EquineSync looks for new messages with attachments from these senders and lists them below. It never imports on its own.</p>
      {!caps.recurrence_job_enabled && <p className="text-sm mt-1">The daily check is not running in this environment yet; your choice is saved.</p>}
      <p className="mt-2">Status: {rec.state === "on" ? "On" : rec.state === "paused" ? `Paused because ${PAUSE_REASONS[rec.paused_reason] || "it could not run"}` : "Off"}
        {rec.last_run_at ? ` · last checked ${new Date(rec.last_run_at).toLocaleString()}` : ""}</p>
      {rec.last_truncated && <p className="text-sm">More messages matched than the daily check lists. Use search above to see them all.</p>}
      <div className="grid gap-2 mt-2">
        {active && <>
          <label>Senders to watch<input className="block w-full" value={senders} onChange={(e) => setSenders(e.target.value)} /></label>
          <label>Subject words (optional)<input className="block w-full" value={subject} onChange={(e) => setSubject(e.target.value)} /></label>
        </>}
        <div className="flex gap-2">
          {active && <button className="btn-primary" disabled={busy || !parseSenders(senders).length}
            onClick={() => onSave(true, senders, subject)}>{rec.state === "on" ? "Save Daily Check" : "Turn On Daily Check"}</button>}
          {rec.enabled && <button className={button} disabled={busy} onClick={() => onSave(false, senders, subject)}>Turn Off Daily Check</button>}
        </div>
      </div>
    </Card>
  );
}

export default function InboxGmail() {
  const location = useLocation();
  const navigate = useNavigate();
  const [caps, setCaps] = useState(undefined);
  const [notice, setNotice] = useState(location.state?.notice || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [filters, setFilters] = useState({ senders: "", after: "", before: "", subject: "", attachment: true });
  const [results, setResults] = useState(null);
  const [candidates, setCandidates] = useState([]);

  useEffect(() => {  // a one-time notice should not come back on reload
    if (location.state?.notice) navigate(location.pathname, { replace: true, state: null });
  }, [location.pathname, location.state, navigate]);

  const load = useCallback(async () => {
    const data = await inboxCapabilities();
    setCaps(data);
    if (data?.available && data?.connection?.status === "active") {
      try { const { data: c } = await api.get("/inbox/gmail/candidates"); setCandidates(c?.candidates || []); }
      catch (_) { setCandidates([]); }
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const connect = async () => {
    setError(""); setBusy(true);
    // The device rules and the check that the address is Google's live in startGmailConnect, shared with
    // guided migration. A sign-in started here returns here, so no other place is remembered.
    const outcome = await startGmailConnect(caps);
    if (outcome.error) setError(outcome.error);
    if (!outcome.leaving) setBusy(false);
  };
  const disconnect = async () => {
    if (!window.confirm("Disconnect Gmail? EquineSync will ask Google to remove its access and delete messages the daily check found. Files you already imported stay.")) return;
    setBusy(true); setError("");
    try {
      const { data } = await api.delete("/inbox/gmail/connection");
      setNotice(data.revocation_confirmed ? "Gmail is disconnected and Google confirmed the access was removed."
        : "Gmail is disconnected here. Google did not confirm removing access; you can also remove it in your Google account.");
      setResults(null); setCandidates([]); await load();
    } catch (e) { setError(errorText(e, "Gmail could not be disconnected; try again.")); }
    finally { setBusy(false); }
  };
  const search = async (event) => {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      const { data } = await api.post("/inbox/gmail/search", {
        senders: parseSenders(filters.senders), after: filters.after || null, before: filters.before || null,
        has_attachment: filters.attachment, subject_contains: filters.subject || null,
      });
      setResults(data.messages || []);
    } catch (e) { setError(errorText(e, "The search could not be completed.")); }
    finally { setBusy(false); }
  };
  const saveRecurrence = async (enabled, senders, subject) => {
    setBusy(true); setError("");
    try {
      await api.put("/inbox/gmail/recurrence", { enabled, senders: parseSenders(senders), subject_contains: subject || null, has_attachment: true });
      setNotice(enabled ? "Daily check is on. New matching messages will be listed here for you to import." : "Daily check is off.");
      await load();
    } catch (e) { setError(errorText(e, "The daily check could not be changed.")); }
    finally { setBusy(false); }
  };
  const dismiss = async (id) => {
    try { await api.post(`/inbox/gmail/candidates/${encodeURIComponent(id)}/dismiss`); setCandidates((rows) => rows.filter((r) => r.id !== id)); }
    catch (e) { setError(errorText(e, "That message could not be dismissed.")); }
  };

  const header = <PageHeader eyebrow="Imports" title="Import From Gmail" subtitle="Read-only. EquineSync never sends, changes or deletes your mail, and nothing you import becomes an official record until you review it." />;
  if (caps === undefined) return <div>{header}<p role="status">Loading…</p></div>;
  const conn = caps?.connection;
  const messages = <>{notice && <p role="status" className="mt-3">{notice}</p>}{error && <p role="alert" className="mt-3">{error}</p>}</>;
  if (!caps || !caps.available) {
    return <div>{header}{messages}<Card className="mt-4" hover={false}>
      <p>{caps?.reason || "Gmail import is unavailable here."}</p>
      <p className="mt-2">You can still upload a file or paste email text on the <Link className="underline" to="/ai-automation">AI Assistant</Link> page.</p>
      {/* A connection made earlier can always be removed, even while the feature is unavailable. */}
      {conn && <p className="mt-2">Gmail ({conn.account_email}) is still connected.{" "}
        <button className={button} disabled={busy} onClick={disconnect}>Disconnect Gmail</button></p>}
    </Card></div>;
  }
  return (
    <div>
      {header}
      {messages}
      <Card className="mt-4" hover={false}>
        <h2 className="font-display text-xl">Connection</h2>
        {!conn ? (
          <div className="space-y-2 mt-2">
            <p>Connect your Gmail account with read-only access. You choose what to search and what to import; nothing is imported on its own.</p>
            {!caps.can_connect ? <p>Your role can't import into AI drafts.</p>
              : <button className="btn-primary" disabled={busy} onClick={connect}>Connect Gmail</button>}
          </div>
        ) : (
          <div className="space-y-2 mt-2">
            <p>{conn.account_email} <StatusPill tone={conn.status === "active" ? "success" : "warning"}>{conn.status === "active" ? "Connected" : "Needs reconnecting"}</StatusPill></p>
            {conn.status !== "active" && <button className="btn-primary" disabled={busy} onClick={connect}>Connect Gmail Again</button>}
            <button className={button} disabled={busy} onClick={disconnect}>Disconnect Gmail</button>
          </div>
        )}
      </Card>
      {conn?.status === "active" && (
        <Card className="mt-4" hover={false}>
          <h2 className="font-display text-xl">Search Your Inbox</h2>
          <form className="grid gap-2 mt-2" onSubmit={search}>
            <label>Senders (addresses or @domain, comma separated)<input className="block w-full" value={filters.senders} onChange={(e) => setFilters({ ...filters, senders: e.target.value })} /></label>
            <label>From date<input type="date" className="block" value={filters.after} onChange={(e) => setFilters({ ...filters, after: e.target.value })} /></label>
            <label>Before date<input type="date" className="block" value={filters.before} onChange={(e) => setFilters({ ...filters, before: e.target.value })} /></label>
            <label>Subject words<input className="block w-full" value={filters.subject} onChange={(e) => setFilters({ ...filters, subject: e.target.value })} /></label>
            <label className="flex gap-2"><input type="checkbox" checked={filters.attachment} onChange={(e) => setFilters({ ...filters, attachment: e.target.checked })} />Only messages with attachments</label>
            <button className="btn-primary" type="submit" disabled={busy}>Search Gmail</button>
          </form>
          {results && <div className="mt-4"><p className="text-sm mb-2">Showing up to {caps.limits?.max_results || 25} messages.</p>
            <MessageList messages={results} emptyText="No messages matched." /></div>}
        </Card>
      )}
      {/* Shown for an inactive connection too, so a daily check that is on can always be turned off. */}
      {conn && (conn.status === "active" || conn.recurrence?.enabled) && (
        <DailyCheck key={`${conn.id}-${conn.recurrence?.state}`} caps={caps} conn={conn} busy={busy} onSave={saveRecurrence} />
      )}
      {conn?.status === "active" && (
        <Card className="mt-4" hover={false}>
          <h2 className="font-display text-xl">Daily Check Results</h2>
          {/* An imported message stays until the next load, so its "Create AI Draft" step stays reachable. */}
          <MessageList messages={candidates} emptyText="Nothing waiting." onDismiss={dismiss} />
        </Card>
      )}
    </div>
  );
}

export function InboxGmailCallback() {
  const navigate = useNavigate();
  const location = useLocation();
  const handled = useRef(null);
  const [message, setMessage] = useState("Finishing Gmail sign-in…");
  // FF-05-R005: a sign-in started from guided migration goes back there. When it didn't finish, the place is
  // still taken (so it can't be followed by a later, unrelated sign-in) and offered as a link instead.
  const [back, setBack] = useState(null);
  useEffect(() => {
    const offerWayBack = () => { const place = takeGmailReturn(); if (place) setBack(place); };
    // Each return is handled once (StrictMode runs effects twice); clearing the code navigates to the bare
    // path, which is not a new return. A later return to the page already on screen is handled too.
    if (handled.current !== null && !location.search) return;
    if (handled.current === location.search) return;
    handled.current = location.search;
    const params = new URLSearchParams(location.search);
    const code = params.get("code"), state = params.get("state"), denied = params.get("error");
    // The code is single-use and must not stay in the address bar, history or the router's location.
    navigate(location.pathname, { replace: true });
    if (denied || !code || !state) {
      offerWayBack();
      setMessage(gmailReturnProblem(denied));
      return;
    }
    setMessage("Finishing Gmail sign-in…");
    api.post("/inbox/gmail/connect/complete", { code, state })
      .then(() => {
        // Setup's guide reads the connection itself and says so; only the Gmail import page shows this notice.
        const place = takeGmailReturn();
        navigate(place || INBOX_HOME, { replace: true, state: place ? null : { notice: "Gmail is connected (read-only)." } });
      })
      .catch((e) => { offerWayBack(); setMessage(errorText(e, GMAIL_NOT_CONFIRMED)); });
  }, [location.pathname, location.search, navigate]);
  return (
    <div>
      <PageHeader eyebrow="Imports" title="Import From Gmail" />
      <p role="status" className="mt-4">{message}</p>
      {back && <p className="mt-2"><Link className="underline" to={back}>Back to setup</Link></p>}
      <p className="mt-2"><Link className="underline" to={INBOX_HOME}>Back to Gmail import</Link></p>
    </div>
  );
}
