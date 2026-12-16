import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { useMaintenanceCapabilities } from "../lib/maintenanceCapability";

// FF-25-R004/R005 (FACILITY_FEATURES=tack_loans), QR-085: lending needs the
// item owner's or a named custodian's permission; one item is out to one
// person at a time; a return is its own record with the actual time and
// condition, and never changes the item's condition or any restriction.
const CONDITION = { as_lent: "As lent", needs_review: "Needs review", damaged: "Damaged", incomplete: "Incomplete", unknown: "Unknown" };
// The words carry the waiting review, because the label's dot can't.
const returnWords = (loan) => {
  const condition = loan.return?.condition;
  const word = CONDITION[condition] || condition;
  if (condition === "needs_review") return loan.review_needed ? word : "Reviewed";
  return loan.review_needed ? `${word} · awaiting review` : word;
};
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = (prefix) => `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

// reloadKey: a page that changes the items (Equipment) passes a new value to have the items and loans read again.
export default function TackLoansCard({ className = "mb-6", reloadKey }) {
  const [caps, setCaps] = useState(null);
  // B7 (equipment_owner): the owner is recorded on the item itself, so these settings never record one.
  const [ownerOnRecord, setOwnerOnRecord] = useState(false);
  const [items, setItems] = useState([]);
  const [loans, setLoans] = useState(null);
  const [members, setMembers] = useState([]);
  const [loadError, setLoadError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [lending, setLending] = useState(null);
  const [form, setForm] = useState({ holder_user_id: "", use_location: "", context: "", expected_return_at: "" });
  const [returning, setReturning] = useState(null);
  const [ret, setRet] = useState({ returned_at: "", condition: "as_lent", notes: "" });
  const [correcting, setCorrecting] = useState(null);
  const [fix, setFix] = useState({ condition: "", notes: "", reason: "" });
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  // "Report a problem" only for people who can open maintenance (riders cannot).
  const maintenance = useMaintenanceCapabilities();
  const canReport = Boolean(maintenance?.enabled && maintenance?.can_report);
  const reads = useRef(0);  // only the newest reading is shown: an older one answering last can't undo it
  const load = useCallback(async () => {
    const mine = ++reads.current;
    const newest = () => live.current && mine === reads.current;
    try {
      const [i, l] = await Promise.all([api.get("/tack-loans/items"), api.get("/tack-loans")]);
      if (!newest()) return;
      setItems(i.data || []); setLoans(l.data || []); setLoadError(false);
      if ((i.data || []).length) api.get("/tack-loans/members").then((m) => { if (live.current) setMembers(m.data || []); }).catch(() => {});
    } catch {
      // A failed read says so; it never claims nothing is on loan.
      if (newest()) setLoadError(true);
    }
  }, []);
  useEffect(() => {
    api.get("/tack-loans/capabilities").then((r) => {
      if (!live.current) return;
      setCaps(r.data);
      if (r.data?.enabled) load();
    }).catch(() => { if (live.current) setCaps(null); });
    api.get("/equipment-ownership/capabilities")
      .then((r) => { if (live.current) setOwnerOnRecord(Boolean(r?.data?.enabled)); })
      .catch(() => { if (live.current) setOwnerOnRecord(false); });
  }, [load]);
  const enabled = Boolean(caps?.enabled);
  const shownKey = useRef(reloadKey);
  useEffect(() => {
    if (!enabled || shownKey.current === reloadKey) return;
    shownKey.current = reloadKey;
    load();
  }, [enabled, reloadKey, load]);
  if (!caps?.enabled || (loans !== null && !loadError && items.length === 0 && loans.length === 0)) return null;

  const saveProfile = async (item, change) => {
    if (busy) return;
    setBusy(true);
    try { await api.put(`/tack-loans/items/${item.item_id}`, { version: item.version, ...change }); }
    catch (err) { toast.error(refusal(err, "The loan settings could not be saved.")); }
    finally { if (live.current) setBusy(false); }
    load();
  };
  const lend = async (event) => {
    event.preventDefault();
    const body = { item_id: lending.item_id, holder_user_id: form.holder_user_id, use_location: form.use_location || null,
      context: form.context || null, expected_return_at: form.expected_return_at ? new Date(form.expected_return_at).toISOString() : null };
    const key = JSON.stringify(body);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("tln") };
    try {
      await api.post("/tack-loans", { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setLending(null); setForm({ holder_user_id: "", use_location: "", context: "", expected_return_at: "" });
      load();
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The loan could not be recorded."));
      if (err?.response?.status === 409) load();
    }
  };
  const giveBack = async (event) => {
    event.preventDefault();
    // Blank means now, stamped by the server (a device clock ahead of it is never "in the future").
    const body = { returned_at: ret.returned_at ? new Date(ret.returned_at).toISOString() : null, condition: ret.condition, notes: ret.notes || null };
    const key = JSON.stringify([returning.id, body]);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("tlr") };
    try {
      await api.post(`/tack-loans/${returning.id}/return`, { request_id: attempt.current.id, ...body });
      attempt.current = { key: "", id: "" };
      setReturning(null); setRet({ returned_at: "", condition: "as_lent", notes: "" });
      load();
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The return could not be recorded."));
      if (err?.response?.status === 409) { setReturning(null); load(); }
    }
  };

  const correct = async (event) => {
    event.preventDefault();
    const body = { reason: fix.reason, ...(fix.condition ? { condition: fix.condition } : {}), ...(fix.notes ? { notes: fix.notes } : {}) };
    const key = JSON.stringify([correcting.id, correcting.version, body]);
    if (attempt.current.key !== key) attempt.current = { key, id: newId("tlc") };
    try {
      await api.post(`/tack-loans/${correcting.id}/corrections`, { request_id: attempt.current.id, version: correcting.version, ...body });
      attempt.current = { key: "", id: "" };
      setCorrecting(null); setFix({ condition: "", notes: "", reason: "" });
    } catch (err) {
      if (err?.response?.status >= 400 && err?.response?.status < 500) attempt.current = { key: "", id: "" };
      toast.error(refusal(err, "The correction could not be recorded."));
      if (err?.response?.status === 409) setCorrecting(null);
    }
    load();
  };
  const runOverdue = async () => {
    try { const { data } = await api.post("/tack-loans/overdue/run"); toast.success(`${data.stats.overdue_noticed} overdue notice(s) sent.`); }
    catch (err) { toast.error(refusal(err, "Overdue notices could not be sent.")); }
    load();
  };
  const markReady = async (loan) => {
    if (busy || !window.confirm(`Record ${loan.item_name} as checked and ready to lend again?`)) return;
    setBusy(true);
    try { await api.post(`/tack-loans/${loan.id}/review`, { outcome: "ready" }); }
    catch (err) { toast.error(refusal(err, "The review could not be recorded.")); }
    finally { if (live.current) setBusy(false); }
    load();
  };

  return (
    <Card hover={false} className={className} data-testid="tack-loans">
      <div className="label-eyebrow-muted mb-3">Loans</div>
      {loadError && <div className="text-[13px] text-equine-clay mb-2" role="alert">Loans could not be loaded. Refresh before acting.</div>}
      {loans === null && !loadError && <div className="text-[13px] text-equine-inkMuted">Loading…</div>}
      {items.length > 0 && (
        <div className="space-y-2 mb-4" data-testid="tack-loan-items">
          {items.map((item) => (
            <div key={item.item_id} className="flex items-center gap-2 flex-wrap text-[13px]" data-testid={`tack-loan-item-${item.item_id}`}>
              <span className="text-equine-ink font-medium">{item.item_name}</span>
              <StatusPill tone="neutral">{item.ownership === "client" ? `Owned by ${item.owner?.name || "a client"}` : "Barn item"}</StatusPill>
              {item.ownership_unresolved && <StatusPill tone="warning">Owner not recorded on the item</StatusPill>}
              {item.active_loan ? <StatusPill tone="info">Out with {item.active_loan.holder?.name}</StatusPill>
                : !item.loanable ? <span className="text-equine-inkMuted">Not lent</span>
                : item.lend_blocked ? <span className="text-equine-inkMuted">Lendable, but {item.lend_blocked}</span>
                : <span className="text-equine-inkMuted">Lendable</span>}
              {item.may_edit && (
                <button type="button" className="btn-secondary text-[12px]" disabled={busy}
                  onClick={() => saveProfile(item, { loanable: !item.loanable })}>{item.loanable ? "Stop lending" : "Allow lending"}</button>
              )}
              {item.may_edit && !ownerOnRecord && item.ownership === "barn" && members.length > 0 && !item.active_loan && (
                <select className="input text-[12px]" value="" disabled={busy} aria-label={`Record owner of ${item.item_name}`}
                  onChange={(e) => e.target.value && window.confirm("Record this person as the item's owner? Only they will decide how it is lent.")
                    && saveProfile(item, { ownership: "client", owner_user_id: e.target.value })}>
                  <option value="">Owned by a client…</option>
                  {members.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                </select>
              )}
              {item.may_edit && !ownerOnRecord && item.ownership === "client" && !item.active_loan && (
                <button type="button" className="btn-secondary text-[12px]" disabled={busy}
                  onClick={() => window.confirm("Release this item to the barn? Barn management will decide how it is lent.")
                    && saveProfile(item, { ownership: "barn" })}>Release to barn</button>
              )}
              {item.may_edit && members.length > 0 && (
                <select className="input text-[12px]" value="" disabled={busy} aria-label={`Add a custodian for ${item.item_name}`}
                  onChange={(e) => e.target.value && saveProfile(item, { custodian_user_ids: [...(item.custodians || []).map((c) => c.id), e.target.value] })}>
                  <option value="">Add custodian…</option>
                  {members.filter((m) => m.id !== item.owner?.id && !(item.custodians || []).some((c) => c.id === m.id))
                    .map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                </select>
              )}
              {(item.custodians || []).map((c) => (
                <span key={c.id} className="text-equine-inkMuted">
                  · {c.name}{item.may_edit && (
                    <button type="button" className="ml-1 underline text-[12px]" disabled={busy} aria-label={`Remove custodian ${c.name}`}
                      onClick={() => saveProfile(item, { custodian_user_ids: item.custodians.filter((x) => x.id !== c.id).map((x) => x.id) })}>remove</button>
                  )}
                </span>
              ))}
              {item.may_lend && !item.active_loan && !item.lend_blocked && (
                <button type="button" className="btn-primary text-[12px]" onClick={() => setLending(item)}>Lend</button>
              )}
            </div>
          ))}
        </div>
      )}
      {lending && (
        <form onSubmit={lend} className="flex flex-wrap items-end gap-2 mb-4" data-testid="tack-loan-lend">
          <div className="w-full text-[13px] text-equine-ink">Lend {lending.item_name}</div>
          <label className="text-[12px] text-equine-inkMuted">To
            <select className="input block" required value={form.holder_user_id} onChange={(e) => setForm({ ...form, holder_user_id: e.target.value })}>
              <option value="">Choose…</option>
              {members.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
          </label>
          <label className="text-[12px] text-equine-inkMuted">Where it is used
            <input className="input block" maxLength={120} value={form.use_location} onChange={(e) => setForm({ ...form, use_location: e.target.value })} />
          </label>
          <label className="text-[12px] text-equine-inkMuted">For
            <input className="input block" maxLength={300} value={form.context} onChange={(e) => setForm({ ...form, context: e.target.value })} />
          </label>
          <label className="text-[12px] text-equine-inkMuted">Expected back (optional)
            <input type="datetime-local" className="input block" value={form.expected_return_at} onChange={(e) => setForm({ ...form, expected_return_at: e.target.value })} />
          </label>
          <button type="submit" className="btn-primary">Record loan</button>
          <button type="button" className="btn-secondary" onClick={() => setLending(null)}>Cancel</button>
        </form>
      )}
      {loans && loans.length > 0 && (
        <div className="space-y-2" data-testid="tack-loan-list">
          {loans.map((loan) => (
            <div key={loan.id} className="text-[13px]" data-testid={`tack-loan-${loan.id}`}>
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-equine-ink font-medium">{loan.item_name}</span>
                <span className="text-equine-inkMuted">with {loan.holder?.name} · lent by {loan.lender?.name} {fmtDate(loan.checked_out_at)}</span>
                {loan.use_location && <span className="text-equine-inkMuted">· {loan.use_location}</span>}
                {loan.expected_return_at && <span className="text-equine-inkMuted">· expected back {fmtDate(loan.expected_return_at)}</span>}
                {loan.state === "out" ? <StatusPill tone="info">Out</StatusPill> : (
                  <StatusPill tone={loan.review_needed ? "warning" : "neutral"}>
                    Returned {fmtDate(loan.return?.returned_at)} · {returnWords(loan)}
                  </StatusPill>
                )}
                {loan.may_record_return && (
                  <button type="button" className="btn-secondary text-[12px]" onClick={() => setReturning(loan)}>Record return</button>
                )}
                {loan.may_correct && (
                  <button type="button" className="btn-secondary text-[12px]" onClick={() => { setCorrecting(loan); setFix({ condition: "", notes: "", reason: "" }); }}>Correct return</button>
                )}
                {loan.may_review && (
                  <button type="button" className="btn-secondary text-[12px]" disabled={busy} onClick={() => markReady(loan)}>Ready to lend</button>
                )}
                {loan.review?.outcome === "ready" && <span className="text-equine-inkMuted">· checked by {loan.review.by?.name}</span>}
                {loan.review_needed && canReport && (
                  <Link className="underline text-[12px]" to={`/maintenance?kind=equipment_item&target=${encodeURIComponent(loan.item_id)}&label=${encodeURIComponent(loan.item_name || "")}`}>
                    Report a problem
                  </Link>
                )}
              </div>
              {loan.return?.notes && <div className="text-equine-inkMuted">{loan.return.notes}</div>}
              {(loan.corrections || []).map((c, i) => (
                <div key={i} className="text-[12px] text-equine-inkMuted" data-testid={`tack-loan-correction-${loan.id}-${i}`}>
                  Corrected by {c.by?.name} ({c.reason}): was {CONDITION[c.before?.condition] || c.before?.condition}, now {CONDITION[c.after?.condition] || c.after?.condition}.
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
      {returning && (
        <form onSubmit={giveBack} className="flex flex-wrap items-end gap-2 mt-3" data-testid="tack-loan-return">
          <div className="w-full text-[13px] text-equine-ink">Return of {returning.item_name} from {returning.holder?.name}</div>
          <label className="text-[12px] text-equine-inkMuted">Returned at (blank for now)
            <input type="datetime-local" className="input block" value={ret.returned_at} onChange={(e) => setRet({ ...ret, returned_at: e.target.value })} />
          </label>
          <label className="text-[12px] text-equine-inkMuted">Condition
            <select className="input block" value={ret.condition} onChange={(e) => setRet({ ...ret, condition: e.target.value })}>
              {(caps.return_conditions || Object.keys(CONDITION)).map((c) => <option key={c} value={c}>{CONDITION[c] || c}</option>)}
            </select>
          </label>
          <label className="text-[12px] text-equine-inkMuted">Notes
            <input className="input block" maxLength={1000} value={ret.notes} onChange={(e) => setRet({ ...ret, notes: e.target.value })} />
          </label>
          <button type="submit" className="btn-primary">Record return</button>
          <button type="button" className="btn-secondary" onClick={() => setReturning(null)}>Cancel</button>
        </form>
      )}
      {correcting && (
        <form onSubmit={correct} className="flex flex-wrap items-end gap-2 mt-3" data-testid="tack-loan-correct">
          <div className="w-full text-[13px] text-equine-ink">Correct the return of {correcting.item_name} (the original stays in its history)</div>
          <label className="text-[12px] text-equine-inkMuted">Condition
            <select className="input block" value={fix.condition} onChange={(e) => setFix({ ...fix, condition: e.target.value })}>
              <option value="">Unchanged</option>
              {(caps.return_conditions || Object.keys(CONDITION)).map((c) => <option key={c} value={c}>{CONDITION[c] || c}</option>)}
            </select>
          </label>
          <label className="text-[12px] text-equine-inkMuted">Notes
            <input className="input block" maxLength={1000} value={fix.notes} onChange={(e) => setFix({ ...fix, notes: e.target.value })} />
          </label>
          <label className="text-[12px] text-equine-inkMuted">Why
            <input className="input block" required maxLength={500} value={fix.reason} onChange={(e) => setFix({ ...fix, reason: e.target.value })} />
          </label>
          <button type="submit" className="btn-primary">Record correction</button>
          <button type="button" className="btn-secondary" onClick={() => setCorrecting(null)}>Cancel</button>
        </form>
      )}
      {caps.can_run_overdue && (loans || []).some((l) => l.state === "out" && l.expected_return_at) && (
        <button type="button" className="btn-secondary text-[12px] mt-3" onClick={runOverdue}>Send overdue notices now</button>
      )}
      <div className="text-[12px] text-equine-inkMuted mt-3">
        A return does not change the item's condition or clear a repair hold. An item back in any condition but "as lent" is not lent again until it is checked. {Object.values(caps.unavailable || {}).join(" ")}
      </div>
    </Card>
  );
}
