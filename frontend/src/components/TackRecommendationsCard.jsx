import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// Founder B7 phase 2 (FACILITY_FEATURES=tack_recommendations): a horse's trainer
// sees its owners' tack (never their notes) and recommends tack with an outside
// purchase link. The notice goes through the horse-care message path; nothing is
// ordered. The owner marks a recommendation bought (it joins their tack list) or
// not needed.
const newId = () => `rec-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const label = (v) => String(v || "").replace(/_/g, " ");
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

export function OutsideLink({ url, site }) {
  if (!url) return null;
  // Shown as a plain link, labelled as an outside site; opened only by the person, never fetched by EquineSync.
  return (
    <div className="text-[12.5px]">
      <span className="text-equine-inkMuted">Outside site ({site}): </span>
      <a href={url} target="_blank" rel="noopener noreferrer nofollow" className="underline break-all">{url}</a>
    </div>
  );
}

export function TrainerTackCard({ horseId }) {
  const [caps, setCaps] = useState(null);
  const [view, setView] = useState(undefined);  // undefined: loading; null: not available
  const [form, setForm] = useState({ owner: "", item: "", category: "other", note: "", url: "" });
  const [busy, setBusy] = useState(false);
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get("/tack-recommendations/client-tack", { params: { horse_id: horseId } });
      if (!live.current) return;
      setView(data);
      setForm((f) => ({ ...f, owner: f.owner || (data.owners?.[0]?.user_id ?? "") }));
    } catch {
      if (live.current) setView(null);
    }
  }, [horseId]);
  useEffect(() => {
    live.current = true;
    api.get("/tack-recommendations/capabilities").then(({ data }) => {
      if (!live.current) return;
      setCaps(data);
      if (data?.enabled && data?.may_advise) load();
    }).catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, [load]);
  // Hidden unless this person advises on this horse (its trainer or barn management).
  if (!caps?.enabled || !caps?.may_advise || view === null) return null;

  const send = async () => {
    if (busy || !form.owner || !form.item.trim()) return;
    const body = { horse_id: horseId, owner_user_id: form.owner, item_name: form.item.trim(), category: form.category,
      note: form.note.trim() || null, purchase_url: form.url.trim() || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    try {
      const { data } = await api.post("/tack-recommendations", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      const reached = data?.notice?.outcome === "sent";
      toast[reached ? "success" : "error"](reached ? "Recommendation sent." : "Saved, but the owner could not be messaged about it.");
      setForm((f) => ({ ...f, item: "", note: "", url: "" }));
    } catch (err) {
      toast.error(refusal(err, "Could not send the recommendation."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card hover={false} className="mt-4" data-testid="trainer-tack">
      <div className="label-eyebrow-muted mb-1">Owners' tack</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">What this horse's owners have recorded, so you can check what training needs. Read only.</div>
      {view === undefined && <div className="text-[13px] text-equine-inkMuted" role="status">Loading…</div>}
      {view && view.owners.length === 0 && <div className="text-[13px] text-equine-inkMuted">No owner you can reach has recorded tack.</div>}
      {view && view.owners.map((o) => (
        <div key={o.user_id} className="mb-3" data-testid={`trainer-tack-owner-${o.user_id}`}>
          <div className="text-[13px] text-equine-ink font-medium">{o.name}</div>
          {o.items.length === 0 ? <div className="text-[12.5px] text-equine-inkMuted">No tack recorded.</div> : (
            <ul className="text-[12.5px] text-equine-inkMuted">
              {o.items.map((i) => <li key={i.id}>{i.name} · {label(i.category)} · {i.condition ? label(i.condition) : "condition not recorded"}</li>)}
            </ul>
          )}
        </div>
      ))}
      {view && view.owners_not_shown > 0 && (
        <div className="text-[12px] text-equine-inkMuted mb-3">{view.owners_not_shown} owner(s) can't be reached here, for example a minor without a verified guardian.</div>
      )}
      {view && view.owners.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-2 border-t border-equine-hairline pt-3">
          <div className="sm:col-span-2 text-[13px] text-equine-ink">Recommend tack</div>
          <select className="input" value={form.owner} aria-label="Recommend to" onChange={(e) => setForm((f) => ({ ...f, owner: e.target.value }))}>
            {view.owners.map((o) => <option key={o.user_id} value={o.user_id}>{o.name}</option>)}
          </select>
          <input className="input" value={form.item} maxLength={120} placeholder="Item, e.g. Half pad" aria-label="Recommended item"
            onChange={(e) => setForm((f) => ({ ...f, item: e.target.value }))} />
          <input className="input sm:col-span-2" value={form.note} maxLength={1000} placeholder="Why (optional)" aria-label="Why this item"
            onChange={(e) => setForm((f) => ({ ...f, note: e.target.value }))} />
          <input className="input sm:col-span-2" value={form.url} maxLength={500} placeholder="https:// shop link (optional)" aria-label="Purchase link"
            onChange={(e) => setForm((f) => ({ ...f, url: e.target.value }))} />
          <button type="button" className="btn-primary" disabled={busy || !form.item.trim()} onClick={send} data-testid="trainer-tack-send">Send recommendation</button>
        </div>
      )}
    </Card>
  );
}

export function MyTackRecommendations() {
  const [caps, setCaps] = useState(null);
  const [rows, setRows] = useState(undefined);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const load = useCallback(async () => {
    try {
      const { data } = await api.get("/tack-recommendations");
      if (live.current) setRows(Array.isArray(data) ? data : []);
    } catch {
      if (live.current) setRows(null);
    }
  }, []);
  useEffect(() => {
    live.current = true;
    api.get("/tack-recommendations/capabilities").then(({ data }) => {
      if (!live.current) return;
      setCaps(data);
      if (data?.enabled) load();
    }).catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, [load]);
  if (!caps?.enabled || !rows || rows.length === 0) return null;

  const decide = async (row, status) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.post(`/tack-recommendations/${row.id}/decision`, { status });
      toast.success(status === "bought" ? "Added to the tack list." : "Marked not needed.");
    } catch (err) {
      toast.error(refusal(err, "Could not save. Refreshed."));
    } finally {
      await load();
      setBusy(false);
    }
  };

  return (
    <Card hover={false} className="mt-4" data-testid="my-tack-recommendations">
      <div className="label-eyebrow-muted mb-1">Tack recommendations</div>
      <ul className="space-y-3">
        {rows.map((r) => (
          <li key={r.id} className="text-[13px]" data-testid={`tack-rec-${r.id}`}>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-equine-ink font-medium">{r.item_name}</span>
              <span className="text-equine-inkMuted">for {r.horse_name} · from {r.from_name}</span>
              <StatusPill tone={r.status === "open" ? "info" : "neutral"}>{r.status === "open" ? "Open" : r.status === "bought" ? "Bought" : "Not needed"}</StatusPill>
            </div>
            {r.note && <div className="text-equine-inkMuted">{r.note}</div>}
            <OutsideLink url={r.purchase_url} site={r.purchase_site} />
            {r.status === "open" && !caps.read_only && (
              <div className="flex gap-2 mt-1">
                <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => decide(r, "bought")}>I bought it</button>
                <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => decide(r, "not_needed")}>Not needed</button>
              </div>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}
