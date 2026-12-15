import React, { useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";

const blank = { horse_id: "", location_id: "", start: "", end: "", revision: 0 };

export default function FacilityPlacements({ board, reload }) {
  const [draft, setDraft] = useState(blank);
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const attempt = useRef(null);
  const field = (name) => ({
    value: draft[name], required: true,
    onChange: (e) => setDraft({ ...draft, [name]: e.target.value }),
  });
  async function save(event) {
    event.preventDefault();
    if (saving) return;
    const { placement_id: id, horse_id, location_id, start, end, revision } = draft;
    const body = { horse_id, location_id, start, end, revision };
    const key = JSON.stringify([id, body]);
    if (attempt.current?.key !== key) attempt.current = { key, id: globalThis.crypto?.randomUUID?.() || `placement-${Date.now()}-${Math.random().toString(36).slice(2)}` };
    body.request_id = attempt.current.id;
    setSaving(true);
    try {
      const root = "/facility-locations/placements";
      const { data } = id ? await api.put(root + "/" + encodeURIComponent(id), body) : await api.post(root, body);
      setMessage(data.state === "approved" ? "Placement approved." : "Placement pending approval.");
      setDraft(blank);
      attempt.current = null;
      await reload();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setMessage(typeof detail === "string" ? detail : detail?.message || "Save unconfirmed. Retry this placement.");
    } finally { setSaving(false); }
  }
  return <Card hover={false} className="mb-6 space-y-3">
    <h2 className="font-display text-xl">Planned occupancy</h2>
    <p>As of {new Date(board.at).toLocaleString()}. Earlier records without a dated approval are unverified.</p>
    {board.locations.map((r) => <p key={r.location_id}>{r.location} · {r.approved} approved · {r.pending} pending{!r.complete && " · Incomplete records"}</p>)}
    {!board.locations.length && <p>No dated placements are visible.</p>}
    {board.actual && <section aria-label="Recorded occupancy">
      <h2 className="font-display text-xl">Recorded occupancy</h2>
      {board.actual.locations.map(r => <p key={r.location}>{r.location} · {r.horses} recorded</p>)}
      {!board.actual.locations.length && <p>No current location confirmed.</p>}
      <p>Location unknown · {board.actual.unknown} · Stale · {board.actual.stale} · Recorded away · {board.actual.away}</p>
    </section>}
    {board.placements && <form onSubmit={save}><fieldset disabled={saving} className="grid gap-2">
      <label>Placement <select value={draft.placement_id || ""} onChange={(e) => setDraft(board.placements.find(p => p.placement_id === e.target.value) || blank)}>
        <option value="">New placement</option>
        {board.placements.map(p => <option key={p.placement_id} value={p.placement_id}>{board.horses.find(h => h.id === p.horse_id)?.name} · {board.places.find(l => l.id === p.location_id)?.name} · {p.start} · {p.state}</option>)}
      </select></label>
      <label>Horse <select {...field("horse_id")}><option value="">Choose horse</option>
        {board.horses.map(h => <option key={h.id} value={h.id}>{h.name} ({h.id})</option>)}</select></label>
      <label>Location <select {...field("location_id")}><option value="">Choose location</option>
        {board.places.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
      <label>Start with time zone <input {...field("start")} placeholder="2027-02-01T08:00:00-06:00" /></label>
      <label>End with time zone <input {...field("end")} placeholder="2027-02-01T09:00:00-06:00" /></label>
      <button type="submit" className="btn-primary">Save placement</button>
    </fieldset></form>}
    {message && <p role="status">{message}</p>}
  </Card>;
}
