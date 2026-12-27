// FF-05-R005 (R005-A): the inbox step inside guided migration (docs/INBOX_GMAIL_IMPORT.md).
// The server says whether Gmail import is on (HLC_FEATURES=inbox_gmail), whether this person's role may use it and
// whether they have connected; the guide never assumes any of the three. The person searches their own inbox and
// chooses one email part; the assistant never searches. With the switch off the only thing that runs is the one
// capabilities read, and the guide says what it said before this step existed.
import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api } from "../../lib/api";
import {
  GMAIL_NOT_CONFIRMED, IMPORT_TYPES, connectionProblem, errorText, finishGmailReturnAt, formatSize, gmailReturnProblem,
  inboxCapabilities, parseSenders, startGmailConnect,
} from "../../lib/inboxGmail";

const button = "btn-secondary";
const input = "input w-full border rounded p-2";

// Word for word what the guide said before this step existed, and still what it says whenever inbox search can't
// be offered: the switch is off, the answer couldn't be read, or this role may not import.
export const INBOX_UNAVAILABLE = "Inbox search is unavailable here. No email account is connected through this guide. Inbox access requires a separately authorized connection; you can supply selected email text or screenshots yourself.";

// How long after leaving for Google the page counts as still here (see MigrationInboxNote).
export const STILL_HERE_MS = 5000;

// What the guide may offer, from the server's own answer. Anything but a clear yes is "unavailable". A connection
// can exist and still be unusable here (the switch is on but Gmail import isn't configured, or the person's role
// changed); the guide then doesn't say that no account is connected. With the switch off the server reports none.
export function inboxOffer(caps) {
  if (!caps || caps.available !== true || caps.can_connect !== true) return { state: "unavailable", onFile: caps?.connection ? caps.connection.account_email || "" : null };
  const conn = caps.connection;
  if (!conn) return { state: "connect" };
  if (conn.status !== "active") return { state: "reconnect", email: conn.account_email || "" };
  return { state: "connected", email: conn.account_email || "", limit: Number(caps.limits?.max_results) || 25 };
}

// A source can take a Gmail file only while Gmail is connected and its kind is one Gmail import allows.
export const inboxSearchable = (offer, sourceType) => offer?.state === "connected" && IMPORT_TYPES.some(([value]) => value === sourceType);

// What the assistant can see, said on a care source. Unavailable keeps the earlier sentence word for word.
export const inboxBoundary = (offer) => (offer?.state === "connected"
  ? "Only this supplied source is available to the assistant. It never searches your inbox itself; an email reaches it only when you choose its file or text for a source."
  : offer?.state === "connect" || offer?.state === "reconnect"
    ? "Only this supplied source is available to the assistant. Inbox search needs your own Gmail connection, and none is active."
    : "Only this supplied source is available to the assistant. Inbox searches require a separately authorized connection and are unavailable here.");

// The server's answer, read once when the guided-migration panel opens and never for any other panel. null until
// it lands and whenever it can't be read; the guide treats both as unavailable.
// It is not read again. What the server says later already tells what became of the connection, so `amend` changes
// the guide's own copy: the connection a finished sign-in returned, "reconnect" when a search or import was refused
// because it must be made again, "gone" when there is none any more. A second read could fail, and one refusal (a
// stored token that can't be opened) leaves the stored status as it was.
export function useMigrationInbox(wanted) {
  const [caps, setCaps] = useState(null);
  useEffect(() => {
    if (!wanted) { setCaps(null); return undefined; }
    let live = true;
    inboxCapabilities().then((data) => { if (live) setCaps(data); });
    return () => { live = false; };
  }, [wanted]);
  const amend = useCallback((change) => setCaps((old) => {
    if (!old) return old;
    if (change === "gone") return { ...old, connection: null };
    if (change === "reconnect") return old.connection ? { ...old, connection: { ...old.connection, status: "needs_reconnect" } } : old;
    return change && typeof change === "object" ? { ...old, connection: change } : old;
  }), []);
  return [caps, amend];
}

const CONNECTED_HERE = "Gmail is connected (read-only).";

// The guide's inbox paragraph. Connecting is the existing Gmail sign-in (read-only); it returns to Setup.
export function MigrationInboxNote({ caps, onConnection }) {
  const offer = inboxOffer(caps);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const starting = useRef(false);
  const leaveTimer = useRef(null);
  const statusRef = useRef(null);
  const release = useCallback(() => {
    window.clearTimeout(leaveTimer.current); leaveTimer.current = null;
    starting.current = false; setBusy(false);
  }, []);
  const connect = async () => {
    if (starting.current) return;
    starting.current = true; setBusy(true); setError(""); setStatus("");
    const outcome = await startGmailConnect(caps, "migration");
    if (outcome.error) setError(outcome.error);
    if (!outcome.leaving) { release(); return; }
    // The website is leaving for Google, so the button stays off. If this page is still here a few seconds on (the
    // browser's "Leave site?" prompt for unsaved Setup input was declined, or the page never left), the sign-in
    // can be started again. The place stays remembered: a slow departure must still come back here, and any later
    // start replaces it.
    leaveTimer.current = window.setTimeout(release, STILL_HERE_MS);
  };
  useEffect(() => () => window.clearTimeout(leaveTimer.current), []);
  // Back from Google's page can bring this page back exactly as it was left (the browser's back/forward cache),
  // with the button still off. The sign-in was not finished, so it can be started again.
  useEffect(() => {
    const shown = (event) => { if (event.persisted) release(); };
    window.addEventListener("pageshow", shown);
    return () => window.removeEventListener("pageshow", shown);
  }, [release]);
  // The iOS app: Google opened in a sheet over this page, so the sign-in is finished here, with no route change
  // (lib/inboxGmail.js finishGmailReturnAt). The server's answer names the connection; nothing is read again.
  useEffect(() => finishGmailReturnAt("migration", async ({ code, state, error: denied } = {}) => {
    if (denied || !code || !state) { release(); setStatus(""); setError(gmailReturnProblem(denied)); return; }
    starting.current = true; setBusy(true); setError(""); setStatus("Finishing Gmail sign-in…");
    try {
      const { data } = await api.post("/inbox/gmail/connect/complete", { code, state });
      if (data?.connection) { onConnection?.(data.connection); setStatus(CONNECTED_HERE); } else setStatus("");
    } catch (e) { setStatus(""); setError(errorText(e, GMAIL_NOT_CONFIRMED)); }
    finally { release(); }
  }), [onConnection, release]);
  // The button that held focus goes away once connected, so focus moves to the line that says so. Only then:
  // focus is never taken from a field the person moved to while the sign-in was finishing.
  useEffect(() => {
    const active = document.activeElement;
    if (status === CONNECTED_HERE && (active == null || active === document.body)) statusRef.current?.focus();
  }, [status]);
  if (offer.state === "unavailable") {
    return offer.onFile === null ? <p>{INBOX_UNAVAILABLE}</p>
      : <p>Inbox search is unavailable here. The Gmail connection made earlier{offer.onFile ? ` (${offer.onFile})` : ""} can't be searched from this guide. You can supply selected email text or screenshots yourself.</p>;
  }
  const connected = offer.state === "connected";
  // "Gmail is connected" is said only while it is: a later refusal changes the offer, and the line goes with it.
  const said = status === CONNECTED_HERE && !connected ? "" : status;
  return <div data-testid="migration-inbox" className="space-y-2">
    {connected
      ? <p>Gmail is connected (read-only){offer.email ? ` as ${offer.email}` : ""}. Where a source offers Search Gmail, you can find one of your emails and use a file from it, or its text, as that source. The assistant never searches your inbox itself; it sees only what you choose. You can disconnect from Import From Gmail on the AI Assistant page.</p>
      : offer.state === "connect"
        ? <p>Inbox search needs your own permission. Connect your Gmail account (read-only) to search it for a source's file; nothing in your mailbox is read until you do. You choose what to search and which file to use, and you can still supply selected email text or screenshots yourself.</p>
        : <p>Gmail{offer.email ? ` (${offer.email})` : ""} needs reconnecting before it can be searched, and nothing in your mailbox is read until you do. Connecting again gives read-only access. You can still supply selected email text or screenshots yourself.</p>}
    {!connected && <button type="button" className={button} disabled={busy} onClick={connect}>{offer.state === "connect" ? "Connect Gmail" : "Connect Gmail Again"}</button>}
    <p ref={statusRef} role="status" tabIndex={-1} className={said ? undefined : "sr-only"}>{said}</p>
    {error && <p role="alert">{error}</p>}
  </div>;
}

const partName = (part) => (part.kind === "body" ? "email text" : part.filename || "attachment");
const partLabel = (part) => (part.kind === "body" ? "Email Text" : part.filename || "Attachment");   // on its button

// One source's own inbox search. Found is not imported: a part is imported only when the person chooses it, and
// `onUse` (the workflow editor) decides whether it may become the source's file. `onUse` resolves null, or says
// what went wrong. `onConnection` is told when a refusal is about the connection itself (it must be made again, or
// is gone): the guide then offers the sign-in instead and this search goes away.
export function MigrationInboxPicker({ label, limit = 25, onUse, onConnection }) {
  const [open, setOpen] = useState(false);
  const [senders, setSenders] = useState("");
  const [subject, setSubject] = useState("");
  const [attachments, setAttachments] = useState(true);
  const [results, setResults] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const hint = useId();
  const inFlight = useRef(false);
  const live = useRef(true);
  const opener = useRef(null);
  const firstField = useRef(null);
  const backToOpener = useRef(false);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  // Opening moves focus into the search; closing it by hand puts focus back on the button that opened it. After a
  // file is chosen the editor's own outcome line takes focus instead, as it does for every other action there.
  useEffect(() => {
    if (open) firstField.current?.focus();
    else if (backToOpener.current) opener.current?.focus();
    backToOpener.current = false;
  }, [open]);
  const once = async (work) => {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true); setError("");
    try { await work(); } finally { inFlight.current = false; if (live.current) setBusy(false); }
  };
  const search = (event) => {
    event.preventDefault();
    once(async () => {
      try {
        const { data } = await api.post("/inbox/gmail/search", {
          senders: parseSenders(senders), after: null, before: null, has_attachment: attachments, subject_contains: subject.trim() || null,
        });
        if (live.current) setResults(Array.isArray(data?.messages) ? data.messages : []);
      } catch (e) {
        const words = errorText(e, "The search could not be completed. Nothing was imported.");
        const kind = connectionProblem(e);
        if (kind) onConnection?.(words, kind);
        if (live.current) setError(words);
      }
    });
  };
  const use = (mail, part) => once(async () => {
    const problem = await onUse(mail, part);
    if (!live.current) return;
    if (problem) setError(problem); else { setResults(null); setOpen(false); }
  });
  if (!open) return <button ref={opener} type="button" className={button} onClick={() => setOpen(true)}>Search Gmail for {label}</button>;
  return <fieldset aria-label={`Search Gmail for ${label}`} className="border rounded p-3 space-y-2">
    <p className="text-sm">Read-only. You search your own inbox; nothing is imported until you choose one file or one email's text, and nothing is extracted until you request it.</p>
    <form className="space-y-2" onSubmit={search}>
      <label className="block">Senders for {label}<input ref={firstField} className={input} value={senders} aria-describedby={hint} onChange={(event) => setSenders(event.target.value)} /></label>
      <p id={hint} className="text-sm">Addresses or @domain, separated by commas. Leave blank for any sender.</p>
      <label className="block">Subject words for {label}<input className={input} value={subject} onChange={(event) => setSubject(event.target.value)} /></label>
      <label className="flex gap-2"><input type="checkbox" checked={attachments} onChange={(event) => setAttachments(event.target.checked)} />Only messages with attachments, for {label}</label>
      <div className="flex gap-2 flex-wrap">
        <button type="submit" className={button} disabled={busy}>Search Gmail</button>
        <button type="button" className={button} disabled={busy} onClick={() => { backToOpener.current = true; setOpen(false); }}>Close Gmail Search for {label}</button>
      </div>
    </form>
    {error && <p role="alert">{error}</p>}
    {results && <div className="space-y-2">
      <p role="status" className="text-sm">{results.length ? `${results.length === 1 ? "1 message" : `${results.length} messages`} found; at most ${limit} are shown. Nothing is imported until you choose.` : "No messages matched. Nothing was imported."}</p>
      <ul className="space-y-2">{results.map((mail) => {
        const parts = Array.isArray(mail.parts) ? mail.parts : [];
        return <li key={mail.message_id} className="border rounded p-2">
          <p className="font-semibold [overflow-wrap:anywhere]">{mail.subject || "(no subject)"}</p>
          <p className="text-sm [overflow-wrap:anywhere]">{mail.sender || "unknown sender"}{mail.date ? ` · ${new Date(mail.date).toLocaleDateString()}` : ""}</p>
          <ul className="space-y-1 mt-1">
            {parts.map((part) => {
              const name = partName(part);
              return <li key={part.part_id || part.kind} className="text-sm [overflow-wrap:anywhere]">
                {part.importable
                  ? <><button type="button" className={button} disabled={busy} onClick={() => use(mail, part)} aria-label={`Use ${name} (${mail.subject || "no subject"}) for ${label}`}>Use {partLabel(part)}</button>{" "}{formatSize(part.size)}{part.imported_source_id ? " · imported before" : ""}</>
                  : <>{name} · {formatSize(part.size)} — {part.reason || "This part can't be imported."}</>}
              </li>;
            })}
            {!parts.length && <li className="text-sm">No attachment or plain text to use.</li>}
          </ul>
        </li>;
      })}</ul>
    </div>}
  </fieldset>;
}
