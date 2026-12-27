import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { refusalText } from "../lib/recordWrites";
import { Card, StatusPill } from "./Primitives";

// FF-18-R001/R002/R008 (FACILITY_FEATURES=locations): the barn's places, each
// with a stable id, kind, parent, capacity and a status kept apart from who
// is in it. A status change says why and tells the staff. FF-37-R003: a place's
// capacity can be set or cleared after it was added, by the version read, so a
// kind's usable capacity isn't left unknown for good; the server refuses less
// than the place already holds.
const STATUS_TONE = { active: "success", restricted: "warning", quarantined: "critical", unavailable: "critical", retired: "neutral" };
const label = (value) => String(value || "").replace(/_/g, " ");

export default function FacilityLocationsCard({ caps, canManage }) {
  const [rows, setRows] = useState([]);
  const [form, setForm] = useState({ name: "", kind: "stall", parent_id: "", capacity: "" });
  const [change, setChange] = useState({ id: "", status: "active", reason: "" });
  const [resize, setResize] = useState({ id: "", capacity: "" });
  const [busy, setBusy] = useState(false);
  const attempt = useRef({ body: "", id: "" });

  const load = useCallback(async () => {
    try { setRows((await api.get("/facility-locations")).data || []); }
    catch (err) { toast.error(refusalText(err, "Locations are unavailable.")); }
  }, []);
  useEffect(() => { if (caps?.enabled && caps?.can_list) load(); }, [caps, load]);
  if (!caps?.enabled) return null;
  const nameOf = (id) => rows.find((r) => r.id === id)?.name;

  const add = async (event) => {
    event.preventDefault();
    const cap = String(form.capacity).trim();
    const body = { name: form.name, kind: form.kind, parent_id: form.parent_id || null, capacity: cap === "" ? null : Number(cap) };
    const fingerprint = JSON.stringify(body);
    if (attempt.current.body !== fingerprint) {
      attempt.current = { body: fingerprint, id: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}` };
    }
    setBusy(true);
    try {
      await api.post("/facility-locations", { request_id: attempt.current.id, ...body });
      attempt.current = { body: "", id: "" };
      setForm({ name: "", kind: "stall", parent_id: "", capacity: "" });
      await load();
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { body: "", id: "" };
      toast.error(refusalText(err, "The location could not be saved."));
    } finally { setBusy(false); }
  };

  const changeStatus = async (event) => {
    event.preventDefault();
    const row = rows.find((r) => r.id === change.id);
    if (!row) return;
    setBusy(true);
    try {
      const saved = (await api.patch(`/facility-locations/${row.id}`, { version: row.version, status: change.status, reason: change.reason })).data;
      toast.success(`${saved.name} is ${label(saved.status)}. ${saved.notified || 0} staff told.`);
      setChange({ id: "", status: "active", reason: "" });
      await load();
    } catch (err) {
      toast.error(refusalText(err, "The status could not be changed."));
      await load();
    } finally { setBusy(false); }
  };

  const changeCapacity = async (event) => {
    event.preventDefault();
    const row = rows.find((r) => r.id === resize.id);
    if (!row) return;
    const cap = String(resize.capacity).trim();
    setBusy(true);
    try {
      const saved = (await api.patch(`/facility-locations/${row.id}`, { version: row.version, capacity: cap === "" ? null : Number(cap) })).data;
      toast.success(saved.capacity ? `${saved.name} holds ${saved.capacity}.` : `${saved.name} has no capacity set.`);
      setResize({ id: "", capacity: "" });
      await load();
    } catch (err) {
      toast.error(refusalText(err, "The capacity could not be changed."));
      await load();
    } finally { setBusy(false); }
  };

  return (
    <Card hover={false} className="mb-6" data-testid="facility-locations">
      <div className="label-eyebrow-muted mb-3">Locations</div>
      {rows.length === 0 ? <div className="text-sm text-equine-inkMuted mb-3">No locations are set up yet.</div> : (
        <div className="space-y-1 mb-3">
          {rows.map((row) => (
            <div key={row.id} className="flex items-center gap-2 flex-wrap text-sm" data-testid={`location-${row.name}`}>
              <span className="text-equine-ink font-medium">{row.name}</span>
              <span className="text-equine-inkMuted">{label(row.kind)}{row.parent_id ? ` in ${nameOf(row.parent_id) || "another location"}` : ""}{row.capacity ? ` · holds ${row.capacity}` : ""}</span>
              <StatusPill tone={STATUS_TONE[row.status] || "neutral"}>{label(row.status)}</StatusPill>
              {row.status !== "active" && row.status_reason && <span className="text-equine-inkMuted">{row.status_reason}</span>}
            </div>
          ))}
        </div>
      )}
      {(caps.unlinked_stalls || []).length > 0 && (
        <div className="text-sm text-equine-clay mb-3" data-testid="locations-unlinked">
          Stalls on the map with no location: {caps.unlinked_stalls.join(", ")}. Their capacity and status are not checked.
        </div>
      )}
      {canManage && (
        <>
          <form onSubmit={add} className="flex flex-wrap items-end gap-2 mb-3" data-testid="location-add">
            <label className="text-sm text-equine-inkMuted">Name
              <input className="input block" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required maxLength={80} />
            </label>
            <label className="text-sm text-equine-inkMuted">Kind
              <select className="input block" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
                {(caps.kinds || []).map((k) => <option key={k} value={k}>{label(k)}</option>)}
              </select>
            </label>
            <label className="text-sm text-equine-inkMuted">Inside
              <select className="input block" value={form.parent_id} onChange={(e) => setForm({ ...form, parent_id: e.target.value })}>
                <option value="">Nothing</option>
                {rows.filter((r) => r.status !== "retired").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
              </select>
            </label>
            <label className="text-sm text-equine-inkMuted">Holds
              <input className="input block w-20" type="number" min={1} max={500} value={form.capacity} placeholder="—"
                onChange={(e) => setForm({ ...form, capacity: e.target.value })} />
            </label>
            <button type="submit" className="btn-primary" disabled={busy}>Add Location</button>
          </form>
          {rows.length > 0 && (
            <form onSubmit={changeStatus} className="flex flex-wrap items-end gap-2" data-testid="location-status">
              <label className="text-sm text-equine-inkMuted">Location
                <select className="input block" value={change.id} required
                  onChange={(e) => setChange({ ...change, id: e.target.value, status: rows.find((r) => r.id === e.target.value)?.status || "active" })}>
                  <option value="">Choose</option>
                  {rows.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
              </label>
              <label className="text-sm text-equine-inkMuted">Status
                <select className="input block" value={change.status} onChange={(e) => setChange({ ...change, status: e.target.value })}>
                  {(caps.statuses || []).map((s) => <option key={s} value={s}>{label(s)}</option>)}
                </select>
              </label>
              <label className="text-sm text-equine-inkMuted flex-1">Why
                <input className="input block w-full" value={change.reason} onChange={(e) => setChange({ ...change, reason: e.target.value })} required maxLength={500} />
              </label>
              <button type="submit" className="btn-secondary" disabled={busy}>Change Status</button>
            </form>
          )}
          {rows.length > 0 && (
            <form onSubmit={changeCapacity} className="flex flex-wrap items-end gap-2 mt-3" data-testid="location-capacity">
              <label className="text-sm text-equine-inkMuted">Set capacity for
                <select className="input block" value={resize.id} required
                  onChange={(e) => { const r = rows.find((x) => x.id === e.target.value); setResize({ id: e.target.value, capacity: r?.capacity ? String(r.capacity) : "" }); }}>
                  <option value="">Choose</option>
                  {rows.filter((r) => r.status !== "retired").map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
                </select>
              </label>
              <label className="text-sm text-equine-inkMuted">It holds
                <input className="input block w-20" type="number" min={1} max={500} value={resize.capacity} placeholder="—"
                  onChange={(e) => setResize({ ...resize, capacity: e.target.value })} />
              </label>
              <button type="submit" className="btn-secondary" disabled={busy}>Change Capacity</button>
            </form>
          )}
        </>
      )}
    </Card>
  );
}
