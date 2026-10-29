import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { OutsideLink } from "./TackRecommendationsCard";
import { WhoseList, forUser } from "./WhoseList";

// Founder B7 phase 4 (FACILITY_FEATURES=consumable_recommendations): a horse's
// trainer, barn management, or staff caring for it recommend a recurring
// supplement, medication or specialized feed. The notice goes through the
// horse-care message path; nothing is ordered. Bought puts it on the owner's
// own Recurring orders list. Founder B7-4: the recommendation carries its care
// instructions; after purchase they show pending, and take effect when delivery
// is confirmed (a medication only by barn management or the care lead). Care
// keeps the instruction's state; these cards show it.
const KINDS = ["supplement", "medication", "feed"];
const KIND_LABEL = { supplement: "Supplement", medication: "Medication", feed: "Specialized feed" };
const newId = (prefix) => `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

// Where the care instructions stand (Care's state, as Facilities last heard it).
export function careLabel(rec) {
  const care = rec?.care;
  if (!care?.state) return null;
  if (care.held_reason === "medication_awaits_lead_confirmation") return "Awaiting barn confirmation";
  return { drafted: "Instructions recommended", pending_delivery: "Instructions pending delivery",
    active: "In the care plan", withdrawn: "Instructions withdrawn" }[care.state] || null;
}

function RecDetails({ rec }) {
  const care = careLabel(rec);
  return (
    <>
      {rec.instructions && <div className="text-equine-ink/80"><span className="text-equine-inkMuted">Care instructions: </span>{rec.instructions}</div>}
      {rec.note && <div className="text-equine-inkMuted">{rec.note}</div>}
      {care && <StatusPill tone={rec.care.state === "active" ? "success" : "neutral"}>{care}</StatusPill>}
    </>
  );
}

export function StaffSuppliesCard({ horseId }) {
  const [caps, setCaps] = useState(null);
  const [view, setView] = useState(undefined);  // undefined: loading; null: not available
  const [form, setForm] = useState({ owner: "", item: "", kind: "supplement", often: "", instructions: "", note: "", url: "" });
  const [recs, setRecs] = useState([]);
  const [busy, setBusy] = useState(false);
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);
  const epoch = useRef(0);

  const load = useCallback(async () => {
    const mine = ++epoch.current;  // a late answer for a previous horse is dropped
    try {
      const [{ data }, sent] = await Promise.all([
        api.get("/consumable-recommendations/owners", { params: { horse_id: horseId } }),
        api.get("/consumable-recommendations", { params: { horse_id: horseId } })]);
      if (!live.current || mine !== epoch.current) return;
      setView(data);
      setRecs(Array.isArray(sent.data) ? sent.data : []);
      setForm((f) => ({ ...f, owner: f.owner || (data.owners?.[0]?.user_id ?? "") }));
    } catch {
      if (live.current && mine === epoch.current) setView(null);
    }
  }, [horseId]);
  useEffect(() => {
    live.current = true;
    api.get("/consumable-recommendations/capabilities").then(({ data }) => {
      if (!live.current) return;
      setCaps(data);
      if (data?.enabled && data?.may_advise) load();
    }).catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, [load]);
  // Hidden unless this person may recommend for this horse.
  if (!caps?.enabled || !caps?.may_advise || view === null) return null;

  const ready = form.owner && form.item.trim() && form.often.trim() && form.instructions.trim();
  const send = async () => {
    if (busy || !ready) return;
    const body = { horse_id: horseId, owner_user_id: form.owner, item_name: form.item.trim(), kind: form.kind,
      how_often: form.often.trim(), instructions: form.instructions.trim(), note: form.note.trim() || null,
      purchase_url: form.url.trim() || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("crec") };
    setBusy(true);
    try {
      const { data } = await api.post("/consumable-recommendations", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      const reached = data?.notice?.outcome === "sent";
      toast[reached ? "success" : "error"](reached ? "Recommendation sent." : "Saved, but the owner could not be messaged about it.");
      setForm((f) => ({ ...f, item: "", often: "", instructions: "", note: "", url: "" }));
    } catch (err) {
      toast.error(refusal(err, "Could not send the recommendation."));
    } finally {
      await load();
      setBusy(false);
    }
  };
  const confirm = async (rec) => {
    if (busy) return;
    setBusy(true);
    try {
      const { data } = await api.post(`/consumable-recommendations/${rec.id}/delivered`);
      toast.success(careLabel(data) || "Delivery recorded.");
    } catch (err) {
      toast.error(refusal(err, "Could not record the delivery. Refreshed."));
    } finally {
      await load();
      setBusy(false);
    }
  };
  // A bought item waits for delivery; a medication someone else reported waits for a barn lead.
  const action = (r) => {
    if (r.status !== "bought") return null;
    if (!r.delivered_by) return "Confirm delivered";
    if (r.kind === "medication" && !r.lead_confirmed_by && caps.may_confirm_medication
      && r.care?.state !== "active") return "Confirm medication arrived";
    return null;
  };

  return (
    <Card hover={false} className="mt-4" data-testid="staff-supplies">
      <div className="label-eyebrow-muted mb-1">Recommend a recurring supply</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">A supplement, medication or specialized feed this horse needs regularly. The owner is messaged; nothing is ordered.</div>
      {view === undefined && <div className="text-[13px] text-equine-inkMuted" role="status">Loading…</div>}
      {view && view.owners.length === 0 && <div className="text-[13px] text-equine-inkMuted">No owner you can reach about this horse.</div>}
      {view && view.owners_not_shown > 0 && (
        <div className="text-[12px] text-equine-inkMuted mb-3">{view.owners_not_shown} owner(s) can't be reached here, for example a minor without a verified guardian.</div>
      )}
      {view && view.owners.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-2">
          <select className="input" value={form.owner} aria-label="Recommend to" onChange={(e) => setForm((f) => ({ ...f, owner: e.target.value }))}>
            {view.owners.map((o) => <option key={o.user_id} value={o.user_id}>{o.name}</option>)}
          </select>
          <select className="input" value={form.kind} aria-label="Kind of supply" onChange={(e) => setForm((f) => ({ ...f, kind: e.target.value }))}>
            {KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
          <input className="input" value={form.item} maxLength={120} placeholder="Item, e.g. Joint supplement" aria-label="Recommended supply"
            onChange={(e) => setForm((f) => ({ ...f, item: e.target.value }))} />
          <input className="input" value={form.often} maxLength={120} placeholder="How often, e.g. one scoop daily" aria-label="How often"
            onChange={(e) => setForm((f) => ({ ...f, often: e.target.value }))} />
          <textarea className="input sm:col-span-2" value={form.instructions} maxLength={2000} rows={3}
            placeholder="Care instructions, e.g. one scoop in the evening feed" aria-label="Care instructions"
            onChange={(e) => setForm((f) => ({ ...f, instructions: e.target.value }))} />
          <input className="input sm:col-span-2" value={form.note} maxLength={1000} placeholder="Why (optional)" aria-label="Why this supply"
            onChange={(e) => setForm((f) => ({ ...f, note: e.target.value }))} />
          <input className="input sm:col-span-2" value={form.url} maxLength={500} placeholder="https:// shop link (optional)" aria-label="Purchase link"
            onChange={(e) => setForm((f) => ({ ...f, url: e.target.value }))} />
          <button type="button" className="btn-primary" disabled={busy || !ready} onClick={send} data-testid="staff-supplies-send">Send recommendation</button>
        </div>
      )}
      {recs.length > 0 && (
        <ul className="space-y-2 mt-4 border-t border-equine-hairline pt-3" aria-label="Recommended for this horse">
          {recs.map((r) => (
            <li key={r.id} className="text-[13px]" data-testid={`staff-supply-rec-${r.id}`}>
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-equine-ink font-medium">{r.item_name}</span>
                <span className="text-equine-inkMuted">{KIND_LABEL[r.kind] || r.kind} · {r.how_often} · {r.status === "open" ? "awaiting the owner" : r.status === "bought" ? (r.delivered_by ? "delivered" : "bought") : "not needed"}</span>
                {action(r) && <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => confirm(r)}>{action(r)}</button>}
              </div>
              <RecDetails rec={r} />
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export function RecurringOrdersCard({ horses = [] }) {
  const [caps, setCaps] = useState(null);
  const [orders, setOrders] = useState(undefined);  // undefined: loading; null: could not load
  const [recs, setRecs] = useState([]);
  const [form, setForm] = useState({ item: "", kind: "supplement", often: "", horse: "", url: "" });
  const [busy, setBusy] = useState(false);
  const [whose, setWhose] = useState("");  // "": my own list; otherwise a minor I am the verified guardian for
  const whoseRef = useRef("");
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);
  const epoch = useRef(0);

  const load = useCallback(async () => {
    const mine = ++epoch.current;  // a late answer for the other list is dropped
    try {
      // Always the list shown now, even when a reload started before the switch.
      const [o, r] = await Promise.all([api.get("/recurring-orders", ...forUser(whoseRef.current)),
        api.get("/consumable-recommendations")]);
      if (!live.current || mine !== epoch.current) return;
      setOrders(Array.isArray(o.data) ? o.data : []);
      setRecs(Array.isArray(r.data) ? r.data : []);
    } catch {
      if (live.current && mine === epoch.current) setOrders(null);
    }
  }, []);
  const switchTo = (next) => {
    whoseRef.current = next;
    attempt.current = { key: "", id: "" };
    setForm((f) => ({ ...f, horse: "" }));  // a horse from one list never rides along to another
    setWhose(next);
    setOrders(undefined);
    load();
  };
  useEffect(() => {
    live.current = true;
    api.get("/consumable-recommendations/capabilities").then(({ data }) => {
      if (live.current) setCaps(data);
    }).catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, []);
  useEffect(() => {
    if (caps?.enabled) load();
  }, [caps, load]);
  if (!caps?.enabled) return null;
  const readOnly = Boolean(caps.read_only) && !whose;  // a minor reads their own list; their guardian manages it
  const minor = (caps.managed_minors || []).find((m) => m.user_id === whose);
  const listHorses = whose ? [] : horses;  // the page lists my horses, not the minor's: the server checks the minor's own

  const run = async (call, ok, fallback) => {
    if (busy) return;
    setBusy(true);
    try {
      const result = await call();
      const message = typeof ok === "function" ? ok(result) : ok;
      if (message) toast.success(message);
    } catch (err) {
      toast.error(refusal(err, fallback));
    } finally {
      await load();
      setBusy(false);
    }
  };
  const delivered = (row) => run(() => api.post(`/consumable-recommendations/${row.id}/delivered`),
    (res) => careLabel(res?.data) || "Delivery recorded.", "Could not record the delivery. Refreshed.");
  const decide = (row, status) => run(() => api.post(`/consumable-recommendations/${row.id}/decision`, { status }),
    (res) => status !== "bought" ? "Marked not needed."
      : res?.data?.recurring_order_id ? "Added to the recurring orders." : "Marked bought. It will be added to the recurring orders shortly.",
    "Could not save. Refreshed.");
  const archive = (order) => run(() => api.post(`/recurring-orders/${order.id}/archive`, { version: order.version }, ...forUser(whose)),
    "Removed from your recurring orders.", "Could not remove it. Refreshed.");
  const ready = form.item.trim() && form.often.trim();
  const add = () => {
    if (!ready) return;
    const body = { item_name: form.item.trim(), kind: form.kind, how_often: form.often.trim(), horse_id: form.horse || null,
      purchase_url: form.url.trim() || null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("order") };
    return run(async () => {
      await api.post("/recurring-orders", { request_id: attempt.current.id, ...body }, ...forUser(whose));
      attempt.current = { key: "", id: "" };
      setForm((f) => ({ ...f, item: "", often: "", url: "" }));
    }, "Added to your recurring orders.", "Could not add it.");
  };
  // Only the recommendations for the list shown: a minor's on theirs, everything else on mine.
  const minorIds = (caps.managed_minors || []).map((m) => m.user_id);
  // Still to act on, or a medication delivered but waiting for the barn to confirm it (shown as pending).
  const waiting = (r) => r.status === "bought" && (!r.delivered_by || (r.kind === "medication" && r.care?.state !== "active"));
  const open = recs.filter((r) => (r.status === "open" || waiting(r))
    && (whose ? r.owner_user_id === whose : !minorIds.includes(r.owner_user_id)));

  return (
    <Card hover={false} className="mt-4" data-testid="recurring-orders">
      <div className="label-eyebrow-muted mb-1">{minor ? `${minor.name}'s recurring orders` : "Recurring orders"}</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">{readOnly ? "Your guardian keeps this list for you."
        : "Supplements, medication and specialized feed your horses need regularly. Your list; it goes with you."}</div>
      <WhoseList caps={caps} whose={whose} setWhose={switchTo} mine="My recurring orders" label="Whose recurring orders" />
      {open.length > 0 && (
        <ul className="space-y-3 mb-4" aria-label="Recommended supplies">
          {open.map((r) => (
            <li key={r.id} className="text-[13px]" data-testid={`supply-rec-${r.id}`}>
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-equine-ink font-medium">{r.item_name}</span>
                <span className="text-equine-inkMuted">{KIND_LABEL[r.kind] || r.kind} · {r.how_often} · for {r.horse_name} · from {r.from_name}</span>
                <StatusPill tone="info">{r.status === "open" ? "Recommended" : "Bought"}</StatusPill>
              </div>
              <RecDetails rec={r} />
              <OutsideLink url={r.purchase_url} site={r.purchase_site} />
              {!caps.read_only && r.status === "open" && (
                <div className="flex gap-2 mt-1">
                  <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => decide(r, "bought")}>I bought it</button>
                  <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => decide(r, "not_needed")}>Not needed</button>
                </div>
              )}
              {!caps.read_only && r.status === "bought" && !r.delivered_by && (
                <button type="button" className="btn-secondary text-[12px] mt-1" disabled={busy} onClick={() => delivered(r)}>It has arrived</button>
              )}
            </li>
          ))}
        </ul>
      )}
      {orders === undefined && <div className="text-[13px] text-equine-inkMuted" role="status">Loading…</div>}
      {orders === null && <div className="text-[13px] text-equine-inkMuted" role="alert">Your recurring orders could not be loaded.</div>}
      {orders && orders.length === 0 && <div className="text-[13px] text-equine-inkMuted">No recurring orders yet.</div>}
      {orders && orders.length > 0 && (
        <ul className="space-y-2 mb-4">
          {orders.map((o) => (
            <li key={o.id} className="text-[13px]" data-testid={`recurring-order-${o.id}`}>
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-equine-ink font-medium">{o.item_name}</span>
                <span className="text-equine-inkMuted">{KIND_LABEL[o.kind] || o.kind} · {o.how_often}{o.horse_name ? ` · for ${o.horse_name}` : ""}</span>
                {!readOnly && <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => archive(o)}>Remove</button>}
              </div>
              <OutsideLink url={o.purchase_url} site={o.purchase_site} />
            </li>
          ))}
        </ul>
      )}
      {orders && !readOnly && (
        <div className="grid gap-2 sm:grid-cols-2 border-t border-equine-hairline pt-3">
          <input className="input" value={form.item} maxLength={120} placeholder="Item, e.g. Senior feed" aria-label="Supply"
            onChange={(e) => setForm((f) => ({ ...f, item: e.target.value }))} />
          <select className="input" value={form.kind} aria-label="Kind" onChange={(e) => setForm((f) => ({ ...f, kind: e.target.value }))}>
            {KINDS.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
          <input className="input" value={form.often} maxLength={120} placeholder="How often, e.g. two bags a month" aria-label="How often"
            onChange={(e) => setForm((f) => ({ ...f, often: e.target.value }))} />
          <select className="input" value={form.horse} aria-label="For horse" onChange={(e) => setForm((f) => ({ ...f, horse: e.target.value }))}>
            <option value="">No particular horse</option>
            {listHorses.map((h) => <option key={h.id} value={h.id}>{h.name || "Horse"}</option>)}
          </select>
          <input className="input sm:col-span-2" value={form.url} maxLength={500} placeholder="https:// shop link (optional)" aria-label="Shop link"
            onChange={(e) => setForm((f) => ({ ...f, url: e.target.value }))} />
          <button type="button" className="btn-primary" disabled={busy || !ready} onClick={add} data-testid="recurring-order-add">Add recurring order</button>
        </div>
      )}
    </Card>
  );
}
