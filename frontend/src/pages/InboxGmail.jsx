import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import {
  INBOX_HOME, IMPORT_TYPES, PAUSE_REASONS, draftKey, errorText, formatSize, importRequestId,
  inboxCapabilities, parseSenders,
} from "../lib/inboxGmail";

const button = "btn-secondary";

function PartRow({ messageId, part, onImported }) {
  const [type, setType] = useState(IMPORT_TYPES[0][0]);
  const [state, setState] = useState(part.imported_source_id ? { sourceId: part.imported_source_id } : null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const label = part.kind === "body" ? "Email text" : part.filename || "Attachment";
  const doImport = async () => {
    setBusy(true); setError("");
    try {
      const { data } = await api.post("/inbox/gmail/import", {
        request_id: importRequestId(messageId, part.part_id), message_id: messageId, part_id: part.part_id, source_type: type,
      });
      setState({ sourceId: data.source.id, sourceType: data.source.source_type, already: data.already_imported });
      onImported?.(messageId);
    } catch (e) {
      setError(errorText(e, "The import could not be confirmed. Nothing was saved as an official record; try again."));
    } finally { setBusy(false); }
  };
  const createDraft = async () => {
    setBusy(true); setError("");
    try {
      await api.post("/ai/draft-jobs", { idempotency_key: draftKey(state.sourceId), source_type: state.sourceType || type, source_id: state.sourceId });
      setState((s) => ({ ...s, drafted: true }));
    } catch (e) {
      setError(errorText(e, "The draft could not be started. The imported file is kept; try again from here."));
    } finally { setBusy(false); }
  };
  return (
    <li className="border rounded p-3" data-testid={`inbox-part-${messageId}-${part.part_id || "body"}`}>
      <p className="font-medium">{label} <span className="text-sm opacity-70">{part.mime_type} · {formatSize(part.size)}</span></p>
      {!part.importable ? <p className="text-sm">{part.reason || "This part can't be imported."}</p>
        : !state ? (
          <div className="flex flex-wrap gap-2 items-center mt-2">
            <label className="text-sm">Import as{" "}
              <select value={type} onChange={(e) => setType(e.target.value)} disabled={busy} aria-label={`Import ${label} as`}>
                {IMPORT_TYPES.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
              </select>
            </label>
            <button className={button} disabled={busy} onClick={doImport}>Import {label}</button>
          </div>
        ) : (
          <div className="mt-2 text-sm space-y-2">
            <p>{state.already ? "Already imported." : "Imported as a private AI source."} Nothing is an official record until you review it.</p>
            {!state.drafted && state.sourceType && <button className={button} disabled={busy} onClick={createDraft}>Create AI draft</button>}
            {state.drafted && <p>Draft started. <Link className="underline" to="/ai-automation">Review it in AI drafts</Link>.</p>}
            {!state.sourceType && <p><Link className="underline" to="/ai-automation">Open AI drafts</Link></p>}
          </div>
        )}
      {error && <p role="alert" className="text-sm mt-2">{error}</p>}
    </li>
  );
}

function MessageList({ messages, emptyText, onImported, onDismiss }) {
  if (!messages.length) return <p className="text-sm">{emptyText}</p>;
  return (
    <ul className="space-y-3">
      {messages.map((m) => (
        <li key={m.id || m.message_id}>
          <Card hover={false}>
            <p className="font-medium">{m.subject || "(no subject)"}</p>
            <p className="text-sm opacity-80">{m.sender || "unknown sender"}{m.date ? ` · ${new Date(m.date).toLocaleDateString()}` : ""}</p>
            <ul className="space-y-2 mt-3">
              {(m.parts || []).map((p) => <PartRow key={p.part_id} messageId={m.message_id} part={p} onImported={onImported} />)}
              {!(m.parts || []).length && <li className="text-sm">No attachment or plain text to import.</li>}
            </ul>
            {onDismiss && <button className={`${button} mt-3`} onClick={() => onDismiss(m.id)}>Dismiss</button>}
          </Card>
        </li>
      ))}
    </ul>
  );
}

export default function InboxGmail() {
  const location = useLocation();
  const [caps, setCaps] = useState(undefined);
  const [notice, setNotice] = useState(location.state?.notice || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [filters, setFilters] = useState({ senders: "", after: "", before: "", subject: "", attachment: true });
  const [results, setResults] = useState(null);
  const [recur, setRecur] = useState({ senders: "", subject: "" });
  const [candidates, setCandidates] = useState([]);

  const load = useCallback(async () => {
    const data = await inboxCapabilities();
    setCaps(data);
    const rec = data?.connection?.recurrence;
    if (rec?.filters) setRecur({ senders: (rec.filters.senders || []).join(", "), subject: rec.filters.subject_contains || "" });
    if (data?.available && data?.connection?.status === "active") {
      try { const { data: c } = await api.get("/inbox/gmail/candidates"); setCandidates(c?.candidates || []); }
      catch (_) { setCandidates([]); }
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const connect = async () => {
    setBusy(true); setError("");
    try {
      const { data } = await api.post("/inbox/gmail/connect/start");
      window.location.assign(data.authorization_url);
    } catch (e) { setError(errorText(e, "Gmail sign-in could not be started.")); setBusy(false); }
  };
  const disconnect = async () => {
    if (!window.confirm("Disconnect Gmail? EquineSync will ask Google to remove its access. Files you already imported stay.")) return;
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
  const saveRecurrence = async (enabled) => {
    setBusy(true); setError("");
    try {
      await api.put("/inbox/gmail/recurrence", { enabled, senders: parseSenders(recur.senders), subject_contains: recur.subject || null, has_attachment: true });
      setNotice(enabled ? "Daily check is on. New matching messages will be listed here for you to import." : "Daily check is off.");
      await load();
    } catch (e) { setError(errorText(e, "The daily check could not be changed.")); }
    finally { setBusy(false); }
  };
  const dismiss = async (id) => {
    try { await api.post(`/inbox/gmail/candidates/${encodeURIComponent(id)}/dismiss`); setCandidates((rows) => rows.filter((r) => r.id !== id)); }
    catch (e) { setError(errorText(e, "That message could not be dismissed.")); }
  };

  const header = <PageHeader eyebrow="Imports" title="Import from Gmail" subtitle="Read-only. EquineSync never sends, changes or deletes your mail, and nothing you import becomes an official record until you review it." />;
  if (caps === undefined) return <div>{header}<p role="status">Loading…</p></div>;
  if (!caps || !caps.available) {
    return <div>{header}<Card className="mt-4" hover={false}>
      <p>{caps?.reason || "Gmail import is unavailable here."}</p>
      <p className="mt-2">You can still upload a file or paste email text on the <Link className="underline" to="/ai-automation">AI drafts</Link> page.</p>
    </Card></div>;
  }
  const conn = caps.connection;
  const rec = conn?.recurrence;
  return (
    <div>
      {header}
      {notice && <p role="status" className="mt-3">{notice}</p>}
      {error && <p role="alert" className="mt-3">{error}</p>}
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
            {conn.status !== "active" && <button className="btn-primary" disabled={busy} onClick={connect}>Connect Gmail again</button>}
            <button className={button} disabled={busy} onClick={disconnect}>Disconnect Gmail</button>
          </div>
        )}
      </Card>
      {conn?.status === "active" && (
        <>
          <Card className="mt-4" hover={false}>
            <h2 className="font-display text-xl">Search your inbox</h2>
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
          <Card className="mt-4" hover={false}>
            <h2 className="font-display text-xl">Daily check (optional)</h2>
            <p className="text-sm mt-1">Once a day, EquineSync looks for new messages from these senders and lists them below. It never imports on its own.</p>
            {!caps.recurrence_job_enabled && <p className="text-sm mt-1">The daily check is not running in this environment yet; your choice is saved.</p>}
            <p className="mt-2">Status: {rec?.state === "on" ? "On" : rec?.state === "paused" ? `Paused because ${PAUSE_REASONS[rec.paused_reason] || "it could not run"}` : "Off"}
              {rec?.last_run_at ? ` · last checked ${new Date(rec.last_run_at).toLocaleString()}` : ""}</p>
            {rec?.last_truncated && <p className="text-sm">More messages matched than the daily check lists. Use search above to see them all.</p>}
            <div className="grid gap-2 mt-2">
              <label>Senders to watch<input className="block w-full" value={recur.senders} onChange={(e) => setRecur({ ...recur, senders: e.target.value })} /></label>
              <label>Subject words (optional)<input className="block w-full" value={recur.subject} onChange={(e) => setRecur({ ...recur, subject: e.target.value })} /></label>
              <div className="flex gap-2">
                <button className="btn-primary" disabled={busy || !parseSenders(recur.senders).length} onClick={() => saveRecurrence(true)}>{rec?.state === "on" ? "Save daily check" : "Turn on daily check"}</button>
                {rec?.enabled && <button className={button} disabled={busy} onClick={() => saveRecurrence(false)}>Turn off daily check</button>}
              </div>
            </div>
          </Card>
          <Card className="mt-4" hover={false}>
            <h2 className="font-display text-xl">Found by the daily check</h2>
            {/* An imported message stays until the next load, so its "Create AI draft" step stays reachable. */}
            <MessageList messages={candidates} emptyText="Nothing waiting." onDismiss={dismiss} />
          </Card>
        </>
      )}
    </div>
  );
}

export function InboxGmailCallback() {
  const navigate = useNavigate();
  const location = useLocation();
  const started = useRef(false);
  const [message, setMessage] = useState("Finishing Gmail sign-in…");
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const params = new URLSearchParams(location.search);
    const code = params.get("code"), state = params.get("state"), denied = params.get("error");
    // The code is single-use and must not stay in the address bar or history.
    window.history.replaceState(null, "", location.pathname);
    if (denied || !code || !state) {
      setMessage(denied === "access_denied" ? "You didn't allow access, so nothing was connected." : "Gmail sign-in didn't finish, so nothing was connected.");
      return;
    }
    api.post("/inbox/gmail/connect/complete", { code, state })
      .then(() => navigate(INBOX_HOME, { replace: true, state: { notice: "Gmail is connected (read-only)." } }))
      .catch((e) => setMessage(errorText(e, "Gmail sign-in could not be confirmed, so nothing was connected.")));
  }, [location.pathname, location.search, navigate]);
  return (
    <div>
      <PageHeader eyebrow="Imports" title="Import from Gmail" />
      <p role="status" className="mt-4">{message}</p>
      <p className="mt-2"><Link className="underline" to={INBOX_HOME}>Back to Gmail import</Link></p>
    </div>
  );
}
