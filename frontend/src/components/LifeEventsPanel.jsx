import React, { useEffect, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";

// FF-06-R006: birth, retirement, disappearance, return and death as recorded
// facts. Each keeps what happened, whether it was seen or reported, the date
// it is said to have happened and where the claim comes from. Nothing is
// inferred; a correction is a new record and the original stays visible.

const EVENT_COPY = {
  birth: "Birth", retirement: "Retirement", return_to_work: "Return to work",
  disappearance: "Disappearance", found: "Found", death: "Death",
};
const STATUS_COPY = { unknown: "No life events recorded", alive: "Living", retired: "Retired", missing: "Missing", deceased: "Deceased" };
const input = "w-full rounded bg-equine-black/40 border border-equine-inkMuted/20 p-2 text-sm text-equine-ink placeholder:text-equine-inkMuted";
const button = "min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/20 text-equine-inkMuted hover:text-equine-ink px-4 py-2 rounded disabled:opacity-40";
const newId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => d?.msg).filter(Boolean).join(" ") || fallback;
  return detail?.message || fallback;
};
const wellFormed = (data) => Boolean(data && Array.isArray(data.facts) && data.effective && Array.isArray(data.events));
const EMPTY = { event: "retirement", source: "reported", asserted_date: "", source_detail: "", note: "", reason: "" };

export default function LifeEventsPanel({ horseId, onShown }) {
  const [state, setState] = useState(null);
  const [form, setForm] = useState(EMPTY);
  const [correcting, setCorrecting] = useState(null);
  const [attempt, setAttempt] = useState(null);
  const [error, setError] = useState(null);
  const [working, setWorking] = useState(false);

  const current = useRef(horseId);
  current.current = horseId;

  useEffect(() => {
    let live = true;
    // A different horse starts clean: nothing typed for one goes to another.
    setState(null);
    setForm(EMPTY);
    setCorrecting(null);
    setAttempt(null);
    setError(null);
    Promise.resolve()
      .then(() => api.get(`/horses/${horseId}/life-facts`))
      .then((response) => { if (live) setState(wellFormed(response?.data) ? response.data : null); })
      .catch(() => { if (live) setState(null); });
    return () => { live = false; };
  }, [horseId]);

  // FF-06-R003: a page offers a link to this panel only while it shows.
  const shown = Boolean(state);
  useEffect(() => { if (typeof onShown === "function") onShown(shown); }, [shown, onShown]);

  if (!state) return null; // switched off here, or not this person's horse

  const set = (patch) => {
    setForm((f) => ({ ...f, ...patch }));
    setAttempt(null); // a changed entry is a new attempt
  };

  const submit = async () => {
    if (working) return;
    const forHorse = horseId;
    const id = attempt || newId();
    setAttempt(id);
    setWorking(true);
    setError(null);
    try {
      const response = correcting
        ? await api.post(`/horses/${horseId}/life-facts/${correcting}/correct`, {
          request_id: id, reason: form.reason, event: form.event, source: form.source,
          asserted_date: form.asserted_date, source_detail: form.source_detail, note: form.note })
        : await api.post(`/horses/${horseId}/life-facts`, {
          request_id: id, event: form.event, source: form.source, asserted_date: form.asserted_date,
          source_detail: form.source_detail, note: form.note || null });
      if (current.current !== forHorse) return; // the page moved to another horse meanwhile
      if (wellFormed(response?.data)) setState(response.data);
      setForm(EMPTY);
      setCorrecting(null);
      setAttempt(null);
    } catch (e) {
      if (current.current === forHorse) setError(errorText(e, "Not saved. Your entry is kept; try again."));
    } finally {
      setWorking(false);
    }
  };

  const startCorrection = (fact) => {
    setCorrecting(fact.id);
    setAttempt(null);
    setForm({ ...EMPTY, event: fact.event, source: fact.source, asserted_date: fact.asserted_date,
      source_detail: fact.source_detail, note: fact.note || "" });
  };

  return (
    <section className="space-y-3" data-testid="life-events-panel" aria-labelledby="life-events-title">
      <h2 id="life-events-title" className="label-eyebrow">Life events</h2>
      <p className="text-sm text-equine-ink" data-testid="life-status">
        {STATUS_COPY[state.effective.life_status] || state.effective.life_status}
        {state.effective.meaning ? `. ${state.effective.meaning}` : ""}
      </p>
      <ul className="grid gap-2">
        {state.facts.map((fact) => (
          <li key={fact.id} data-testid={`life-fact-${fact.id}`}
            className={`rounded border border-equine-inkMuted/10 p-2 text-sm ${fact.superseded_by ? "border-dashed !border-equine-graphite" : ""}`}>
            <div className="text-equine-ink">
              {EVENT_COPY[fact.event] || fact.event} · {fact.asserted_date} · {fact.source === "observed" ? "seen" : "reported"}
            </div>
            <div className="text-equine-inkMuted">
              Source: {fact.source_detail}. Recorded by {fact.recorded_by_name} {fmtDate(fact.recorded_at)}.
              {fact.correction_reason ? ` Corrects an earlier record: ${fact.correction_reason}.` : ""}
              {fact.superseded_by ? " Corrected by a later record." : ""}
            </div>
            {state.can_record && !fact.superseded_by ? (
              <button type="button" className="text-equine-ink underline text-sm mt-1" onClick={() => startCorrection(fact)}
                data-testid={`life-fact-correct-${fact.id}`}>Correct</button>
            ) : null}
          </li>
        ))}
      </ul>
      {state.can_record ? (
        <fieldset className="grid gap-2 sm:grid-cols-2" data-testid="life-event-form">
          <legend className="text-sm text-equine-inkMuted">{correcting ? "Correct this record" : "Record a life event"}</legend>
          <select className={input} aria-label="Event" value={form.event} onChange={(e) => set({ event: e.target.value })}>
            {state.events.map((ev) => <option key={ev} value={ev}>{EVENT_COPY[ev] || ev}</option>)}
          </select>
          <select className={input} aria-label="Seen or reported" value={form.source} onChange={(e) => set({ source: e.target.value })}>
            <option value="observed">I saw it</option>
            <option value="reported">It was reported to me</option>
          </select>
          <input className={input} aria-label="Date it happened" placeholder="Year, month or day: 2019, 2019-05, 2019-05-14"
            value={form.asserted_date} data-testid="life-event-date" onChange={(e) => set({ asserted_date: e.target.value })} />
          <input className={input} aria-label="Where this comes from" placeholder="Where this comes from (vet's report…)"
            maxLength={500} value={form.source_detail} data-testid="life-event-source"
            onChange={(e) => set({ source_detail: e.target.value })} />
          <input className={input} aria-label="Note" placeholder="Note (optional)" maxLength={1000} value={form.note}
            onChange={(e) => set({ note: e.target.value })} />
          {correcting ? (
            <input className={input} aria-label="Reason for the correction" placeholder="Reason for the correction"
              maxLength={500} value={form.reason} data-testid="life-event-reason" onChange={(e) => set({ reason: e.target.value })} />
          ) : null}
          <div className="flex gap-2">
            <button type="button" className={button} onClick={submit} data-testid="life-event-save"
              disabled={working || !form.asserted_date || !form.source_detail.trim() || (correcting && !form.reason.trim())}>
              {working ? "Saving…" : correcting ? "Save correction" : "Record"}
            </button>
            {correcting ? (
              <button type="button" className={button} onClick={() => { setCorrecting(null); setForm(EMPTY); setAttempt(null); }}>Cancel</button>
            ) : null}
          </div>
          {error ? <p role="alert" className="text-sm text-equine-clay sm:col-span-2">{error}</p> : null}
        </fieldset>
      ) : null}
    </section>
  );
}
