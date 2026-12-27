import React, { useCallback, useEffect, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import { dayLabel } from "../lib/providerVisits";

// FF-46-R003 C3: an inquiry records its contact, the dates wanted, the horse or rider and the needs, as
// POST /service-openings/{id}/interests takes them (routes/service_openings.py InterestIn). A horse or rider is one of
// this barn's records (the server refuses any other); a priority is one of core/service_openings.PRIORITIES.
const EMPTY = { contact_name: "", contact_email: "", horse_id: "", rider_id: "", desired_start: "", desired_end: "", needs: "", priority: "normal" };
const OPTIONAL = ["contact_email", "horse_id", "rider_id", "desired_start", "desired_end", "needs"];
const PRIORITY = { high: "High", normal: "Normal", low: "Low" };
// The server's queue order (core/service_openings.opening_view): priority, then first come, then id. A saved inquiry
// takes its place in it, so a high priority recorded after a normal one goes above it, as a refresh would show.
const RANK = { high: 0, normal: 1, low: 2 };
const before = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const inQueueOrder = (a, b) => ((RANK[a.priority] ?? 1) - (RANK[b.priority] ?? 1)) || before(a.createdAt, b.createdAt)
  || before(a.id, b.id);
// A save naming a horse or rider that has left this barn since its list was read (core/service_openings.add_interest).
const GONE = { "Horse not found in this barn": "horse_id", "Rider not found in this barn": "rider_id" };
const DATES = { min: "2000-01-01", max: "2099-12-31" };   // the server takes 2000 to 2099 (core/service_openings._date)
const FIELD = "rounded border border-equine-hairline p-2";

function waitingContact(row, openingId) {
  if (!row?.id || row.opening_id !== openingId || row.state !== "waiting" || typeof row.contact_name !== "string") {
    throw new Error("Unexpected inquiry response");
  }
  return { id: row.id, name: row.contact_name, email: row.contact_email || null, horseId: row.horse_id || null,
    riderId: row.rider_id || null, start: row.desired_start || null, end: row.desired_end || null,
    needs: row.needs || null, priority: row.priority || "normal", createdAt: row.created_at || "" };
}

// The barn's horses or riders by id, or null when the list could not be read (no picker then, and no names).
const named = (answer, label) => (Array.isArray(answer?.data)
  ? new Map(answer.data.filter((row) => row?.id).map((row) => [row.id, row[label] || "Unnamed"])) : null);

const wanted = (row) => (row.start && row.end ? `Wanted ${dayLabel(row.start)} to ${dayLabel(row.end)}`
  : row.start ? `Wanted from ${dayLabel(row.start)}` : row.end ? `Wanted until ${dayLabel(row.end)}` : null);

function details(row, horses, riders) {
  return [row.email, row.horseId && horses?.get(row.horseId) && `Horse: ${horses.get(row.horseId)}`,
    row.riderId && riders?.get(row.riderId) && `Rider: ${riders.get(row.riderId)}`, wanted(row),
    row.priority !== "normal" && PRIORITY[row.priority] && `${PRIORITY[row.priority]} priority`].filter(Boolean).join(" · ");
}

export default function ServiceOpeningInquiries({ opening, onWritingChange }) {
  const { barnId, capture, requestConfig, locked } = useOperationalContext();
  const path = "/service-openings/" + encodeURIComponent(opening.id);
  const [phase, setPhase] = useState("loading");
  const [contacts, setContacts] = useState([]);
  const [horses, setHorses] = useState(null);
  const [riders, setRiders] = useState(null);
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
      // The barn's horses and riders, for the pickers and the names in the queue; either failing leaves the queue.
      const [horseList, riderList, { data }] = await Promise.all([api.get("/horses", requestConfig).catch(() => null),
        api.get("/riders", requestConfig).catch(() => null), api.get(path, requestConfig)]);
      if (!accepts()) return;
      if (data?.id !== opening.id || data.barn_id !== barnId || data.service !== opening.service || !Array.isArray(data.queue)) {
        throw new Error("Unexpected opening detail");
      }
      setContacts(data.queue.map(row => waitingContact(row, opening.id)));
      setHorses(named(horseList, "name"));
      setRiders(named(riderList, "full_name"));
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
    const name = draft?.contact_name.trim();
    if (!current() || writing.current || phase !== "ready" || !open || !name) return;
    if (draft.desired_start && draft.desired_end && draft.desired_end < draft.desired_start) {
      setAlert("The end date can't be before the start date.");
      return;
    }
    const body = { contact_name: name, priority: draft.priority };
    for (const key of OPTIONAL) { const value = draft[key].trim(); if (value) body[key] = value; }
    writing.current = true;
    onWritingChange(true);
    setPhase("saving");
    setAlert("");
    setNotice("");
    try {
      const { data } = await api.post(path + "/interests", body, requestConfig);
      if (!current()) return;
      const contact = waitingContact(data, opening.id);
      setContacts(previous => [...previous.filter(row => row.id !== contact.id), contact].sort(inQueueOrder));
      setDraft(null);
      setPhase("ready");
      setNotice("Inquiry recorded.");
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      const gone = status === 404 ? GONE[error?.response?.data?.detail] : null;
      if (status === 422) {
        setPhase("ready");
        setAlert("Check the inquiry and try again.");
      } else if (gone && body[gone]) {
        // The opening still stands: keep what was typed, take that horse or rider out of its picker, and say so.
        (gone === "horse_id" ? setHorses : setRiders)(previous => {
          const next = new Map(previous || []);
          next.delete(body[gone]);
          return next;
        });
        setDraft(previous => ({ ...previous, [gone]: "" }));
        setPhase("ready");
        // True whether or not another choice is left (the picker goes when none is).
        setAlert(gone === "horse_id" ? "That horse is no longer in this barn and has been taken off the inquiry."
          : "That rider is no longer in this barn and has been taken off the inquiry.");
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
        contacts.length ? (
          <ul className="list-inside list-disc">{contacts.map(row => {
            const more = details(row, horses, riders);
            return (
              <li key={row.id}><span>{row.name}</span>
                {more && <span className="block text-sm text-equine-inkMuted">{more}</span>}
                {row.needs && <span className="block text-sm text-equine-inkMuted">Needs: {row.needs}</span>}
              </li>
            );
          })}</ul>
        )
          : phase !== "uncertain" && <p>No waiting inquiries.</p>
      )}
      {draft !== null ? (
        <form className="grid gap-2" onSubmit={save}>
          <label className="grid gap-1">Contact name
            <input className={FIELD} value={draft.contact_name} maxLength={120} required
              disabled={phase === "saving"} onChange={event => setDraft({ ...draft, contact_name: event.target.value })} />
          </label>
          <label className="grid gap-1">Contact email (optional)
            <input className={FIELD} type="email" value={draft.contact_email} maxLength={200}
              disabled={phase === "saving"} onChange={event => setDraft({ ...draft, contact_email: event.target.value })} />
          </label>
          {horses && horses.size > 0 && (
            <label className="grid gap-1">Horse (optional)
              <select className={FIELD} value={draft.horse_id} disabled={phase === "saving"}
                onChange={event => setDraft({ ...draft, horse_id: event.target.value })}>
                <option value="">No horse</option>
                {[...horses].map(([id, horseName]) => <option key={id} value={id}>{horseName}</option>)}
              </select>
            </label>
          )}
          {riders && riders.size > 0 && (
            <label className="grid gap-1">Rider (optional)
              <select className={FIELD} value={draft.rider_id} disabled={phase === "saving"}
                onChange={event => setDraft({ ...draft, rider_id: event.target.value })}>
                <option value="">No rider</option>
                {[...riders].map(([id, riderName]) => <option key={id} value={id}>{riderName}</option>)}
              </select>
            </label>
          )}
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="grid gap-1">Wanted from (optional)
              <input className={FIELD} type="date" value={draft.desired_start} {...DATES} disabled={phase === "saving"}
                onChange={event => setDraft({ ...draft, desired_start: event.target.value })} />
            </label>
            <label className="grid gap-1">Wanted until (optional)
              <input className={FIELD} type="date" value={draft.desired_end} {...DATES}
                min={draft.desired_start || DATES.min} disabled={phase === "saving"}
                onChange={event => setDraft({ ...draft, desired_end: event.target.value })} />
            </label>
          </div>
          <label className="grid gap-1">Needs (optional)
            <textarea className={FIELD} rows={3} value={draft.needs} maxLength={2000} disabled={phase === "saving"}
              onChange={event => setDraft({ ...draft, needs: event.target.value })} />
          </label>
          <label className="grid gap-1">Priority
            <select className={FIELD} value={draft.priority} disabled={phase === "saving"}
              onChange={event => setDraft({ ...draft, priority: event.target.value })}>
              {Object.entries(PRIORITY).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <div className="flex flex-wrap gap-2">
            <button type="submit" className="btn-primary" disabled={phase !== "ready" || !draft.contact_name.trim()}>Save inquiry</button>
            <button type="button" className="btn-secondary" disabled={phase === "saving"}
              onClick={() => { setDraft(null); setAlert(""); }}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap gap-2">
          {open && (phase === "ready" || phase === "uncertain") && (
            <button type="button" className="btn-primary" disabled={phase !== "ready"}
              onClick={() => { setDraft(EMPTY); setNotice(""); }}>Record inquiry</button>
          )}
          <button type="button" className="btn-secondary" onClick={load} disabled={phase === "loading"}>Refresh inquiries</button>
        </div>
      )}
    </section>
  );
}
