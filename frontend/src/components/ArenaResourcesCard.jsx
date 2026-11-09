import React, { useRef, useState } from "react";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import ArenaRecurrencePreview from "./ArenaRecurrencePreview";

// FF-19-R002 (FACILITY_FEATURES=arena_resources): each arena's booking mode
// and limit come from its own record. The board says which arenas have none
// and which zone the times are in; it never fills in a default.
const MODE_LABEL = { exclusive: "One booking at a time", shared_arena: "Shared" };

const detailText = (err) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || "The arena could not be saved.";
};

export default function ArenaResourcesCard({ board, canManage, onSaved }) {
  const [form, setForm] = useState({ name: "", booking_mode: "exclusive", capacity_limit: "" });
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  // The same arena sent again after a lost response reuses its id.
  const attempt = useRef({ body: "", id: "" });
  if (!board || !Array.isArray(board.resources)) return null;
  const unconfigured = board.unconfigured_arenas || [];

  const submit = async (event) => {
    event.preventDefault();
    const cap = String(form.capacity_limit).trim();
    const body = { name: form.name, booking_mode: form.booking_mode, capacity_limit: cap === "" ? null : Number(cap) };
    const fingerprint = JSON.stringify(body);
    if (attempt.current.body !== fingerprint) {
      attempt.current = { body: fingerprint, id: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}` };
    }
    setSaving(true);
    setError("");
    try {
      await api.post("/arena-resources", { request_id: attempt.current.id, ...body });
      attempt.current = { body: "", id: "" };
      setForm({ name: "", booking_mode: "exclusive", capacity_limit: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { body: "", id: "" };
      setError(detailText(err));
      setSaving(false);
      return;
    }
    setSaving(false);
    // Saved: a failed refresh is the page's to report, not a failed save.
    if (onSaved) onSaved();
  };

  return (
    <Card hover={false} className="mb-6" data-testid="arena-resources">
      <div className="flex items-center justify-between gap-3 flex-wrap mb-3">
        <div className="label-eyebrow-muted">Arenas</div>
        <div className="text-[12px] text-equine-inkMuted" data-testid="arena-timezone">
          Times are {board.timezone}{board.timezone_configured ? "" : " (barn timezone not set; using the default)"}
        </div>
      </div>
      {board.resources.length === 0 ? (
        <div className="text-[13px] text-equine-inkMuted mb-3">No arenas are set up yet.</div>
      ) : (
        <div className="space-y-2 mb-3">
          {board.resources.map((row) => (
            <div key={row.name} className="flex items-center gap-2 flex-wrap text-[13px]" data-testid={`arena-resource-${row.name}`}>
              <span className="text-equine-ink font-medium">{row.name}</span>
              <StatusPill tone={row.booking_mode === "shared_arena" ? "info" : "neutral"}>{MODE_LABEL[row.booking_mode] || row.booking_mode}</StatusPill>
              <span className="text-equine-inkMuted">
                {row.capacity_limit ? `Up to ${row.capacity_limit} at once` : "No limit set"}
              </span>
            </div>
          ))}
        </div>
      )}
      {unconfigured.length > 0 && (
        <div className="text-[13px] text-equine-clay mb-3" data-testid="arena-unconfigured">
          Not set up: {unconfigured.join(", ")}. Bookings in these arenas have no mode or limit from the barn.
        </div>
      )}
      {canManage && (
        <form onSubmit={submit} className="flex flex-wrap items-end gap-2" data-testid="arena-resource-form">
          <label className="text-[12px] text-equine-inkMuted">Arena
            <input className="input block" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required maxLength={80} />
          </label>
          <label className="text-[12px] text-equine-inkMuted">Booking
            <select className="input block" value={form.booking_mode} onChange={(e) => setForm({ ...form, booking_mode: e.target.value })}>
              <option value="exclusive">One booking at a time</option>
              <option value="shared_arena">Shared</option>
            </select>
          </label>
          <label className="text-[12px] text-equine-inkMuted">Limit
            <input className="input block w-24" type="number" min={1} max={200} value={form.capacity_limit}
              onChange={(e) => setForm({ ...form, capacity_limit: e.target.value })} placeholder="None" />
          </label>
          <button type="submit" className="btn-primary" disabled={saving}>{saving ? "Saving..." : "Save arena"}</button>
          {error && <div className="w-full text-[13px] text-equine-clay" role="alert">{error}</div>}
        </form>
      )}
      {canManage && <ArenaRecurrencePreview arenas={board.resources.map((row) => row.name)} />}
    </Card>
  );
}
