// Owner transparency T3 (founder, 31 Oct 2026 15:21Z): every care note is the owner's to read; a note the barn
// keeps from the owner is a staff note, written here and never in a care note. Barn staff read and write them;
// the author or barn management edits and archives. The panel is left out when the server does not offer it.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { LockKeyhole } from "lucide-react";
import { api, fmtDateTime } from "../lib/api";
import useCareRead from "../hooks/useCareRead";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card } from "./Primitives";

const MANAGEMENT = new Set(["admin", "barn_owner", "barn_manager"]);
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13.5px]";
const newRequestId = () => `note-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const problem = (err, fallback) => err?.response?.data?.detail?.message || fallback;

export default function StaffNotesPanel({ horseId, userId, role, className = "" }) {
  const [state, setState] = useState({ rows: null, hidden: false, failed: false });
  const [draft, setDraft] = useState("");
  const draftId = useRef(newRequestId());  // kept until the note is saved, so a resend replays
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const epoch = useRef(0);
  const clear = useCallback(() => { epoch.current += 1; setState({ rows: null, hidden: false, failed: false }); setEditing(null); }, []);
  const scope = useOperationalContext(clear);
  const read = useCareRead(clear, horseId);
  const base = `/horses/${encodeURIComponent(horseId)}/staff-notes`;

  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    try {
      const { data } = await read(base);
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data?.items)) throw new Error("not a list");
      setState({ rows: data.items, hidden: false, failed: false });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      setState({ rows: null, hidden: status === 403 || status === 404, failed: !(status === 403 || status === 404) });
    }
  }, [read, base]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);

  const send = async (call, done, refused) => {
    const current = scope.capture();
    if (scope.locked || !current()) return;
    setBusy(true); setMessage("");
    try {
      await call(scope.requestConfig);
      if (!current()) return;
      done();
      await load();
    } catch (err) {
      if (!current()) return;
      const detail = err?.response?.data?.detail;
      if (!refused?.(detail)) setMessage(problem(err, "The note was not saved. Try again."));
      if (["staff_note_changed", "staff_note_archived", "staff_note_id_reused"].includes(detail?.code)) await load();
    } finally { setBusy(false); }
  };

  const write = (e) => {
    e.preventDefault();
    if (!draft.trim()) return;
    send((config) => api.post(base, { request_id: draftId.current, text: draft }, config),
      () => { setDraft(""); draftId.current = newRequestId(); },
      (detail) => {
        if (detail?.code !== "staff_note_id_reused") return false;
        // An earlier attempt was saved with other text: show the list, and this text saves as a new note.
        draftId.current = newRequestId();
        setMessage("An earlier version of this note was already saved; it is in the list. Your text is kept: save it again to add it.");
        return true;
      });
  };
  // An edit names the version it was opened on. When someone else changed the note meanwhile, its current
  // text is shown above the editor first; only then does a save go to that newer version.
  const saveEdit = (note) => send((config) => api.patch(`${base}/${encodeURIComponent(note.id)}`,
    { version: editing.version, text: editing.text }, config), () => setEditing(null),
    (detail) => {
      if (detail?.code !== "staff_note_changed" || !detail.note) return false;
      if (detail.note.archived) { setEditing(null); setMessage("This note was archived meanwhile; your change was not saved."); return true; }
      setEditing((e) => ({ ...e, version: detail.note.version, current: detail.note }));
      setMessage("Someone changed this note since you opened it. Its current text is shown above yours; save again to replace it.");
      return true;
    });
  const archive = (note) => send((config) => api.post(`${base}/${encodeURIComponent(note.id)}/archive`,
    { version: note.version }, config), () => setEditing(null));

  const shown = !!horseId && !state.hidden && !!(state.rows || state.failed);
  // A care-note hint links here (owner transparency T3): the panel renders after its list loads, so the browser's own
  // jump to #staff-notes finds nothing; scroll once it is on the page.
  const scrolled = useRef(false);  // once per arrival, not on every later reload of the list
  useEffect(() => {
    if (!shown || scrolled.current || window.location.hash !== "#staff-notes") return;
    scrolled.current = true;
    document.getElementById("staff-notes")?.scrollIntoView?.({ block: "start" });
  }, [shown]);

  if (!shown) return null;
  const mayChange = (note) => note.written_by?.user_id === userId || MANAGEMENT.has(role);
  return (
    <Card id="staff-notes" className={className} data-testid="staff-notes">
      <div className="label-eyebrow mb-1">Staff only</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><LockKeyhole className="w-5 h-5 text-equine-lilac" /> Staff notes (the owner never sees these)</h3>
      <p className="text-[12.5px] text-equine-inkMuted mt-1 mb-3">Care notes are the owner's to read. Write here only what the barn keeps from the owner.</p>
      {state.failed && <div className="mb-3"><p className="text-[13px] text-equine-inkMuted" role="status">Staff notes could not be loaded. They are not shown, not missing.</p>
        <button type="button" className="text-[13px] text-equine-ink underline" onClick={load}>Try loading staff notes again</button></div>}
      {state.rows && <form onSubmit={write} className="mb-4 space-y-2" data-testid="staff-note-form">
        <label className="block"><div className="label-eyebrow mb-1.5">New staff note</div>
          <textarea className={input} rows={2} maxLength={2000} value={draft} disabled={busy} onChange={(e) => setDraft(e.target.value)} data-testid="staff-note-text" /></label>
        <button type="submit" className="btn-primary disabled:opacity-40" disabled={busy || !draft.trim()} data-testid="staff-note-save">Save staff note</button>
      </form>}
      <p className={message ? "text-[13px] text-equine-ivory mb-3" : "sr-only"} role="status" data-testid="staff-note-message">{message}</p>
      {state.rows && state.rows.length === 0 && <p className="text-[13px] text-equine-inkMuted" role="status">No staff notes for this horse.</p>}
      {(state.rows || []).map((note) => (
        <div key={note.id} className="py-3 hairline" data-testid={`staff-note-${note.id}`}>
          {editing?.id === note.id ? (
            <div className="space-y-2">
              {editing.current && <div className="text-[13px] text-equine-inkMuted" data-testid="staff-note-current">
                <span className="label-eyebrow">Now reads ({editing.current.written_by?.name || "barn staff"}'s note, changed {fmtDateTime(editing.current.updated_at)})</span>
                <p className="text-equine-ivory whitespace-pre-wrap">{editing.current.text}</p></div>}
              <label className="block"><span className="sr-only">Edit staff note</span>
                <textarea className={input} rows={2} maxLength={2000} value={editing.text} disabled={busy} onChange={(e) => setEditing({ ...editing, text: e.target.value })} data-testid="staff-note-edit-text" /></label>
              <div className="flex gap-3 text-[13px]">
                <button type="button" className="text-equine-ink underline disabled:opacity-40" disabled={busy || !editing.text.trim()} onClick={() => saveEdit(note)}>Save changes</button>
                <button type="button" className="text-equine-inkMuted underline" disabled={busy} onClick={() => setEditing(null)}>Cancel</button>
              </div>
            </div>
          ) : <p className="text-equine-ivory text-[13.5px] whitespace-pre-wrap">{note.text}</p>}
          <div className="text-[12.5px] text-equine-inkMuted mt-0.5 flex flex-wrap gap-x-3">
            <span>{note.written_by?.name || "Barn staff"} · {fmtDateTime(note.created_at)}{note.version > 1 ? " · edited" : ""}</span>
            {mayChange(note) && editing?.id !== note.id && <>
              <button type="button" className="text-equine-ink underline" disabled={busy} aria-label={`Edit the staff note from ${fmtDateTime(note.created_at)}`}
                onClick={() => setEditing({ id: note.id, text: note.text, version: note.version, current: null })}>Edit</button>
              <button type="button" className="text-equine-ink underline" disabled={busy} aria-label={`Archive the staff note from ${fmtDateTime(note.created_at)}`}
                onClick={() => archive(note)}>Archive</button>
            </>}
          </div>
        </div>
      ))}
    </Card>
  );
}
