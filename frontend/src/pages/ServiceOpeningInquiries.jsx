import React, { useCallback, useEffect, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";

function waitingContact(row, openingId) {
  if (!row?.id || row.opening_id !== openingId || row.state !== "waiting" || typeof row.contact_name !== "string") {
    throw new Error("Unexpected inquiry response");
  }
  return { id: row.id, name: row.contact_name };
}

export default function ServiceOpeningInquiries({ opening, onWritingChange }) {
  const { barnId, capture, requestConfig, locked } = useOperationalContext();
  const path = "/service-openings/" + encodeURIComponent(opening.id);
  const [phase, setPhase] = useState("loading");
  const [contacts, setContacts] = useState([]);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(null);
  const [alert, setAlert] = useState("");
  const [notice, setNotice] = useState("");
  const writing = useRef(false);
  const sequence = useRef(0);

  const load = useCallback(async () => {
    const current = capture();
    if (writing.current || !current()) return;
    const attempt = ++sequence.current;
    const accepts = () => attempt === sequence.current && current();
    setPhase("loading");
    setOpen(false);
    setContacts([]);
    setDraft(null);
    setAlert("");
    setNotice("");
    try {
      const { data } = await api.get(path, requestConfig);
      if (!accepts()) return;
      if (data?.id !== opening.id || data.barn_id !== barnId || data.service !== opening.service || !Array.isArray(data.queue)) {
        throw new Error("Unexpected opening detail");
      }
      setContacts(data.queue.map(row => waitingContact(row, opening.id)));
      setOpen(data.status === "open" && opening.status === "open");
      setPhase("ready");
    } catch (error) {
      if (!accepts()) return;
      setPhase("error");
      setAlert([401, 403, 404].includes(error?.response?.status)
        ? "This opening is unavailable." : "Could not load inquiries. Refresh to try again.");
    }
  }, [barnId, capture, opening.id, opening.service, opening.status, path, requestConfig]);

  useEffect(() => { load(); }, [load]);

  async function save(event) {
    event.preventDefault();
    const current = capture();
    const name = draft?.trim();
    if (!current() || writing.current || phase !== "ready" || !open || !name) return;
    writing.current = true;
    onWritingChange(true);
    setPhase("saving");
    setAlert("");
    setNotice("");
    try {
      const { data } = await api.post(path + "/interests", { contact_name: name }, requestConfig);
      if (!current()) return;
      const contact = waitingContact(data, opening.id);
      setContacts(previous => [...previous.filter(row => row.id !== contact.id), contact]);
      setDraft(null);
      setPhase("ready");
      setNotice("Inquiry recorded.");
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (status === 422) {
        setPhase("ready");
        setAlert("Check the contact name and try again.");
      } else if ([401, 403, 404, 409].includes(status)) {
        setContacts([]);
        setDraft(null);
        setPhase("error");
        setAlert(status === 409 ? "This opening is closed. Refresh inquiries to see its waiting list." : "This opening is unavailable.");
      } else {
        setDraft(null);
        setPhase("uncertain");
        setAlert("We could not confirm the inquiry was recorded. Refresh inquiries to check before recording another.");
      }
    } finally {
      writing.current = false;
      if (current()) onWritingChange(false);
    }
  }

  if (locked) return <p role="alert">This opening is unavailable.</p>;
  return (
    <section className="mt-4 grid gap-3 border-t border-equine-hairline pt-4" aria-label={"Inquiries for " + opening.label}>
      <h3 className="font-serif text-lg text-equine-ink">Waiting inquiries</h3>
      {phase === "loading" && <p role="status">Loading inquiries…</p>}
      {alert && <p role="alert">{alert}</p>}
      {notice && <p role="status">{notice}</p>}
      {["ready", "saving", "uncertain"].includes(phase) && (
        contacts.length ? <ul className="list-inside list-disc">{contacts.map(row => <li key={row.id}>{row.name}</li>)}</ul>
          : phase !== "uncertain" && <p>No waiting inquiries.</p>
      )}
      {draft !== null ? (
        <form className="grid gap-2" onSubmit={save}>
          <label className="grid gap-1">Contact name
            <input className="rounded border border-equine-hairline p-2" value={draft} maxLength={120} required
              disabled={phase === "saving"} onChange={event => setDraft(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-2">
            <button type="submit" className="btn-primary" disabled={phase !== "ready" || !draft.trim()}>Save inquiry</button>
            <button type="button" className="btn-secondary" disabled={phase === "saving"}
              onClick={() => { setDraft(null); setAlert(""); }}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap gap-2">
          {open && (phase === "ready" || phase === "uncertain") && (
            <button type="button" className="btn-primary" disabled={phase !== "ready"}
              onClick={() => { setDraft(""); setNotice(""); }}>Record inquiry</button>
          )}
          <button type="button" className="btn-secondary" onClick={load} disabled={phase === "loading"}>Refresh inquiries</button>
        </div>
      )}
    </section>
  );
}
