import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, StatusPill } from "./Primitives";
import { WhoseList, forUser } from "./WhoseList";

// Founder B7 phase 1 (FACILITY_FEATURES=owner_tack): a person's own tack list,
// kept with them, not with a barn. The barn where an item is kept sees its name
// and condition (never the notes) while the owner still belongs there.
const newId = () => `tack-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const label = (v) => String(v || "").replace(/_/g, " ");

export function OwnerTackCard({ className = "mt-4" }) {
  const { user } = useAuth();
  const [caps, setCaps] = useState(null);
  const [items, setItems] = useState(undefined);  // undefined: loading; null: could not load
  const [form, setForm] = useState({ name: "", category: "saddle", condition: "good", notes: "", keptHere: user?.workspace !== "private" });
  const [busy, setBusy] = useState(false);
  const [whose, setWhose] = useState("");  // "": my own list; otherwise a minor I am the verified guardian for
  const whoseRef = useRef("");
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);
  const epoch = useRef(0);
  // A private workspace (FD-44) is not a barn: there is nowhere there to keep tack.
  const barnId = user?.workspace === "private" ? null : (activeBarn.get() || user?.barn_id || null);

  const load = useCallback(async () => {
    const mine = ++epoch.current;  // a late answer for the other list is dropped
    try {
      // Always the list shown now, even when a reload started before the switch.
      const { data } = await api.get("/owner-tack", ...forUser(whoseRef.current));
      if (live.current && mine === epoch.current) setItems(Array.isArray(data) ? data : []);
    } catch {
      if (live.current && mine === epoch.current) setItems(null);
    }
  }, []);
  const switchTo = (next) => {
    whoseRef.current = next;
    attempt.current = { key: "", id: "" };
    setWhose(next);
    setItems(undefined);
    load();
  };
  useEffect(() => {
    live.current = true;
    api.get("/owner-tack/capabilities").then(({ data }) => {
      if (live.current) setCaps(data);
    }).catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, []);
  useEffect(() => {
    if (caps?.enabled) load();
  }, [caps, load]);
  if (!caps?.enabled) return null;
  const readOnly = Boolean(caps.read_only) && !whose;  // a minor reads their own list; their guardian manages it
  const whoseName = (caps.managed_minors || []).find((m) => m.user_id === whose)?.name;

  const add = async () => {
    if (busy || !form.name.trim()) return;
    const body = { name: form.name.trim(), category: form.category, condition: form.condition, notes: form.notes.trim() || null,
      kept_at_barn_id: form.keptHere ? barnId : null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    try {
      await api.post("/owner-tack", { request_id: attempt.current.id, ...body }, ...forUser(whose));
      attempt.current = { key: "", id: "" };
      setForm({ name: "", category: form.category, condition: "good", notes: "", keptHere: form.keptHere });
      await load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || "Could not add the item.");
    } finally {
      setBusy(false);
    }
  };
  const change = async (item, patch) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.patch(`/owner-tack/${item.id}`, { version: item.version, ...patch }, ...forUser(whose));
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || "Could not save. Refreshed.");
    } finally {
      await load();
      setBusy(false);
    }
  };
  const archive = async (item) => {
    if (busy || !window.confirm(`Remove ${item.name} from your tack list?`)) return;
    setBusy(true);
    try {
      await api.post(`/owner-tack/${item.id}/archive`, { version: item.version }, ...forUser(whose));
    } catch {
      toast.error("Could not remove it. Refreshed.");
    } finally {
      await load();
      setBusy(false);
    }
  };

  return (
    <Card hover={false} className={className} data-testid="owner-tack">
      <div className="label-eyebrow-muted mb-1">{whoseName ? `${whoseName}'s tack` : "My tack"}</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">
        {readOnly ? "Your guardian keeps this list for you." : "Your own tack goes with you. The barn where you keep an item sees its name and condition, never your notes."}
      </div>
      <WhoseList caps={caps} whose={whose} setWhose={switchTo} mine="My tack" label="Whose tack" />
      {items === undefined && <div className="text-[13px] text-equine-inkMuted mb-2" role="status">Loading your tack…</div>}
      {items === null && <div className="text-[13px] text-equine-clay mb-2" role="alert">Your tack list could not be loaded.</div>}
      {items && items.length === 0 && <div className="text-[13px] text-equine-inkMuted mb-2">No tack recorded yet.</div>}
      {items && items.length > 0 && (
        <ul className="space-y-2 mb-4">
          {items.map((it) => (
            <li key={it.id} className="flex items-center gap-2 flex-wrap text-[13px]" data-testid={`owner-tack-${it.id}`}>
              <span className="text-equine-ink font-medium">{it.name}</span>
              <span className="text-equine-inkMuted capitalize">{label(it.category)}</span>
              <StatusPill tone="neutral">{it.kept_at_barn_id ? (it.kept_at_barn_id === barnId ? "Kept at this barn" : "Kept at another barn") : "Kept with me"}</StatusPill>
              {readOnly ? <span className="text-equine-inkMuted">{it.condition ? label(it.condition) : "condition not recorded"}</span> : <>
              <select className="input text-[12px]" value={it.condition || ""} disabled={busy} aria-label={`Condition of ${it.name}`}
                onChange={(e) => change(it, { condition: e.target.value || null })}>
                <option value="">Condition not recorded</option>
                {(caps.conditions || []).map((c) => <option key={c} value={c}>{label(c)}</option>)}
              </select>
              {barnId && it.kept_at_barn_id !== barnId && (
                <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => change(it, { kept_at_barn_id: barnId })}>Keep at this barn</button>
              )}
              {it.kept_at_barn_id && (
                <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => change(it, { kept_at_barn_id: null })}>Keep with me</button>
              )}
              <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => archive(it)}>Remove</button>
              </>}
            </li>
          ))}
        </ul>
      )}
      {!readOnly && <div className="grid gap-2 sm:grid-cols-2">
        <input className="input" value={form.name} maxLength={120} placeholder="Item, e.g. Close-contact saddle" aria-label="Tack item name"
          onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />
        <select className="input" value={form.category} aria-label="Tack category" onChange={(e) => setForm((f) => ({ ...f, category: e.target.value }))}>
          {(caps.categories || []).map((c) => <option key={c} value={c}>{label(c)}</option>)}
        </select>
        <input className="input sm:col-span-2" value={form.notes} maxLength={1000} placeholder="Notes for you (fit, size, care)" aria-label="Tack notes"
          onChange={(e) => setForm((f) => ({ ...f, notes: e.target.value }))} />
        <label className="flex items-center gap-2 text-[13px]">
          <input type="checkbox" checked={form.keptHere && Boolean(barnId)} disabled={!barnId}
            onChange={(e) => setForm((f) => ({ ...f, keptHere: e.target.checked }))} /> Kept at this barn
        </label>
        <button type="button" className="btn-primary" disabled={busy || !form.name.trim()} onClick={add} data-testid="owner-tack-add">{whoseName ? `Add to ${whoseName}'s tack` : "Add to my tack"}</button>
      </div>}
    </Card>
  );
}

// Barn staff: client tack kept here by people who still belong to this barn.
export function ClientTackKeptHere({ className = "mt-4" }) {
  const [caps, setCaps] = useState(null);
  const [rows, setRows] = useState(undefined);  // undefined: loading; null: could not load
  useEffect(() => {
    let live = true;
    api.get("/owner-tack/capabilities").then(({ data }) => {
      if (!live) return;
      setCaps(data);
      if (data?.enabled && data?.may_see_barn_list) {
        api.get("/owner-tack/kept-here").then((r) => { if (live) setRows(Array.isArray(r.data) ? r.data : []); })
          .catch(() => { if (live) setRows(null); });
      }
    }).catch(() => { if (live) setCaps(null); });
    return () => { live = false; };
  }, []);
  if (!caps?.enabled || !caps?.may_see_barn_list) return null;
  return (
    <Card hover={false} className={className} data-testid="client-tack-kept-here">
      <div className="label-eyebrow-muted mb-1">Client tack kept here</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">Owned by your clients and recorded by them. It leaves this list if they leave the barn.</div>
      {rows === undefined && <div className="text-[13px] text-equine-inkMuted" role="status">Loading client tack…</div>}
      {rows === null && <div className="text-[13px] text-equine-clay" role="alert">Client tack could not be loaded.</div>}
      {rows && rows.length === 0 && <div className="text-[13px] text-equine-inkMuted">No client tack recorded here.</div>}
      {rows && rows.length > 0 && (
        <ul className="space-y-1">
          {rows.map((r) => (
            <li key={r.id} className="text-[13px]">
              <span className="text-equine-ink font-medium">{r.name}</span>
              <span className="text-equine-inkMuted"> · {label(r.category)} · {r.condition ? label(r.condition) : "condition not recorded"} · {r.owner_name}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export default OwnerTackCard;
