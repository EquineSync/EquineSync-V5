import React, { useState } from "react";

// FF-28-R011: a corrected message says so, and every earlier version stays
// one tap away, original first. Text, never colour alone, marks the change.
export function CorrectionLineage({ versions, correctedAt, formatTime, testId }) {
  const [open, setOpen] = useState(false);
  if (!Array.isArray(versions) || versions.length < 2 || !versions.every(v => v && typeof v.body === "string" && Number.isInteger(v.version))) return null;
  const earlier = versions.slice(0, -1);
  return (
    <div className="mt-2 text-[12.5px]" data-testid={testId}>
      <span>Corrected{correctedAt ? ` ${formatTime(correctedAt)}` : ""} · version {versions.length}</span>
      <button type="button" className="ml-2 underline min-h-11 sm:min-h-0" aria-expanded={open} onClick={() => setOpen(value => !value)}>
        {open ? "Hide earlier versions" : earlier.length === 1 ? "Show original" : "Show earlier versions"}
      </button>
      {open && (
        <ol className="mt-2 space-y-2 border-l pl-3">
          {earlier.map(v => (
            <li key={v.version}>
              <div>{v.version === 1 ? "Original" : `Version ${v.version}`}{v.at ? ` · ${formatTime(v.at)}` : ""}{v.reason ? ` · ${v.reason}` : ""}</div>
              <p className="whitespace-pre-wrap">{v.body}</p>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

const newRequestId = () => globalThis.crypto?.randomUUID?.() || `correction-${Date.now()}-${Math.random().toString(36).slice(2)}`;

function refusal(err) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || detail?.notice?.title || "The correction was not saved.";
}

// The author's editor. Only the wording changes: recipients, subject and
// anything the message is about stay as they were.
export function MessageCorrectionEditor({ message, post, onSaved, onStale, onCancel }) {
  const [body, setBody] = useState(message.body || "");
  const [reason, setReason] = useState("");
  const [requestId, setRequestId] = useState(newRequestId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const unchanged = !body.trim() || body === message.body;
  const save = async (e) => {
    e.preventDefault();
    if (busy || unchanged) return;
    setBusy(true); setError(null);
    try {
      await post(`/messages/${message.id}/corrections`, {
        body, expected_version: message.correction_version || 1, request_id: requestId,
        ...(reason.trim() ? { reason: reason.trim() } : {}),
      });
      onSaved();
    } catch (err) {
      setError(refusal(err));
      // The message changed under the editor: reload it so the next save
      // carries the current version; the corrected text stays in the editor.
      if (err?.response?.status === 409) onStale?.();
    } finally { setBusy(false); }
  };
  return (
    <form onSubmit={save} className="mt-2 space-y-2" data-testid={`message-correction-form-${message.id}`}>
      <label className="block text-[12px]">Corrected message
        <textarea value={body} rows={4} maxLength={10000} disabled={busy}
          onChange={e => { setBody(e.target.value); setRequestId(newRequestId()); }}
          className="mt-1 w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory" />
      </label>
      <label className="block text-[12px]">Reason (optional, shown with the correction)
        <input value={reason} maxLength={300} disabled={busy} onChange={e => { setReason(e.target.value); setRequestId(newRequestId()); }}
          className="mt-1 w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory" />
      </label>
      <p className="text-[12px]">Recipients see that the message was corrected and can read the original. Correcting it does not approve or change anything the message is about.</p>
      {error && <p role="alert" className="text-[12px]">{error}</p>}
      <div className="flex gap-2">
        <button className="btn-primary text-[12px] !py-1.5 !px-3 disabled:opacity-50" disabled={busy || unchanged}>{busy ? "Saving…" : "Save correction"}</button>
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}
