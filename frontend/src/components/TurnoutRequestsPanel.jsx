import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { api } from "../lib/api";
import { newRequestId } from "../lib/riderAssessments";
import { Card, StatusPill } from "./Primitives";

// C72 (FACILITY_FEATURES=turnout_plans,trainer_authority). Founder, 3 Nov 2026: a trainer's change to a horse's
// turnout is a request the horse's owner approves, or the barn where the owner has given it standing care
// authority; the barn changes turnout directly only under that authority, and the owner is told. Owners "can send
// requests for changes in turnout times, but cannot change turnout location". The server says what each person may
// ask for and do with each request; this panel only shows it. Renders nothing when the switches are off or the
// person has no part in the horse's turnout.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const STATE = { pending: ["Waiting", "warning"], approved: ["Approved", "success"], declined: ["Declined", "critical"],
  withdrawn: ["Withdrawn", "neutral"], lapsed: ["Lapsed", "neutral"] };
const SCHEDULE_LABEL = { day: "Day (out after morning feed)", night: "Night (out after evening feed)" };
const shown = (field, value) => (value == null || value === "" ? "none"
  : field === "turnout_schedule" ? (SCHEDULE_LABEL[value] || value) : value);

export function TurnoutRequestRow({ row, busy, onDecide, onWithdraw, showHorse = false }) {
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
  const [label, tone] = STATE[row.state] || [row.state, "neutral"];
  return (
    <div className="rounded-lg border border-equine-graphite/60 p-3 mb-2" data-testid={`turnout-request-${row.id}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="text-[14px] text-equine-ivory">
          {showHorse && <><Link to={`/horses/${row.horse_id}`} className="text-equine-lilac">{row.horse_name || "Horse"}</Link> · </>}
          {row.field_label}: {shown(row.field, row.base)} → <span data-testid={`turnout-request-value-${row.id}`}>{shown(row.field, row.value)}</span>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      <div className="text-[12.5px] text-equine-platinum/60 mt-1">Asked by {row.requested_by_name}{row.reason ? ` · ${row.reason}` : ""}</div>
      {(row.can_decide || row.can_withdraw) && (
        <div className="flex flex-wrap gap-2 mt-2">
          {row.can_decide && !declining && <>
            <button type="button" className="btn-primary" disabled={busy} onClick={() => onDecide(row, "approve")}
              data-testid={`turnout-request-approve-${row.id}`}>Approve</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => setDeclining(true)}
              data-testid={`turnout-request-decline-${row.id}`}>Decline</button>
          </>}
          {row.can_decide && declining && (
            <form className="flex flex-wrap gap-2 items-end w-full" onSubmit={(e) => { e.preventDefault(); onDecide(row, "decline", reason); }}>
              <label className="text-[12px] text-equine-platinum/70 flex-1 min-w-[12rem]">Why (the person who asked sees this)
                <input className="input block w-full" required maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)}
                  data-testid={`turnout-request-reason-${row.id}`} />
              </label>
              <button type="submit" className="btn-primary" disabled={busy || !reason.trim()} data-testid={`turnout-request-decline-send-${row.id}`}>Decline</button>
              <button type="button" className="btn-secondary" onClick={() => { setDeclining(false); setReason(""); }}>Cancel</button>
            </form>
          )}
          {row.can_withdraw && <button type="button" className="btn-secondary" disabled={busy} onClick={() => onWithdraw(row)}
            data-testid={`turnout-request-withdraw-${row.id}`}>Withdraw</button>}
        </div>
      )}
    </div>
  );
}

// Decide and withdraw, shared with the inbox page. `after` reloads whatever the caller shows.
export function useTurnoutRequestActions(after) {
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const act = async (fn, done) => {  // true when the change was saved
    if (busy) return false;
    setBusy(true);
    let saved = false;
    try { await fn(); saved = true; toast.success(done); }
    catch (err) { toast.error(refusal(err, "The change could not be saved.")); }
    finally { if (live.current) setBusy(false); await after(); }
    return saved;
  };
  const decide = (row, decision, reason) => act(() => api.post(`/trainer-authority/turnout-requests/${row.id}/decide`,
    { decision, version: row.version, ...(decision === "decline" ? { reason } : {}) }),
    decision === "approve" ? "Approved. The horse's turnout is updated." : "Declined.");
  const withdraw = (row) => act(() => api.post(`/trainer-authority/turnout-requests/${row.id}/withdraw`, { version: row.version }),
    "Request withdrawn.");
  return { busy, act, decide, withdraw };
}

export default function TurnoutRequestsPanel({ horseId }) {
  const [panel, setPanel] = useState(null);
  const [form, setForm] = useState(null);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const load = useCallback(async () => {
    try {
      const caps = await api.get("/trainer-authority/capabilities");
      if (!caps.data?.turnout_requests) { if (live.current) setPanel(null); return; }
      const { data } = await api.get(`/trainer-authority/horses/${horseId}/turnout`);
      if (live.current) setPanel(data);
    } catch { if (live.current) setPanel(null); }
  }, [horseId]);
  useEffect(() => { load(); }, [load]);
  const { busy, act, decide, withdraw } = useTurnoutRequestActions(load);
  if (!panel) return null;

  const authority = panel.authority;
  const ask = async (e) => {
    e.preventDefault();
    // A failed send keeps the form and its request id, so trying again cannot make a second request.
    if (await act(() => api.post(`/trainer-authority/horses/${horseId}/turnout-requests`,
      { field: form.field, value: form.value, request_id: form.request_id }), "Request sent.") && live.current) setForm(null);
  };
  const setAuthority = (granted) => act(() => api.put(`/trainer-authority/horses/${horseId}/facility-care`,
    { granted, version: authority.version }), granted ? "The barn may now change turnout and tell you." : "The barn will ask you first.");
  const startAsk = () => setForm({ field: panel.may_ask[0].field, value: "", request_id: newRequestId() });

  return (
    <Card className="mb-6" data-testid="turnout-requests-panel">
      <div className="flex items-start justify-between gap-3 mb-3">
        <h3 className="font-display text-2xl text-equine-ivory">Turnout changes</h3>
        <Link to="/turnout-requests" className="text-equine-lilac text-[13px]" data-testid="turnout-requests-inbox-link">All turnout requests</Link>
      </div>
      {authority && (
        <div className="text-[13px] text-equine-platinum/70 mb-3" data-testid="turnout-authority">
          {authority.granted
            ? `The barn may change ${panel.horse_name || "this horse"}'s turnout without asking first; the owner is told each time.`
            : `The owner approves each change to ${panel.horse_name || "this horse"}'s turnout.`}
          {authority.by_default && authority.granted && " (The barn's default until the owner chooses.)"}
          {panel.can_set_authority && (
            <button type="button" className="btn-secondary ml-2" disabled={busy} onClick={() => setAuthority(!authority.granted)}
              data-testid="turnout-authority-toggle">
              {authority.granted ? "Ask me before each change" : "Let the barn decide turnout"}</button>
          )}
        </div>
      )}
      {panel.may_ask.length > 0 && !form && (
        <button type="button" className="btn-secondary mb-3" onClick={startAsk} data-testid="turnout-request-new">
          {panel.may_ask.length === 1 && panel.may_ask[0].field === "turnout_schedule" ? "Request a turnout time change" : "Request a turnout change"}
        </button>
      )}
      {form && (
        <form onSubmit={ask} className="rounded-lg border border-equine-graphite/60 p-3 mb-3 flex flex-wrap gap-2 items-end" data-testid="turnout-request-form">
          {panel.may_ask.length > 1 && (
            <label className="text-[12px] text-equine-platinum/70">Change
              <select className="input block" value={form.field} data-testid="turnout-request-field"
                onChange={(e) => setForm({ ...form, field: e.target.value, value: "" })}>
                {panel.may_ask.map((f) => <option key={f.field} value={f.field}>{f.label}</option>)}
              </select>
            </label>
          )}
          <label className="text-[12px] text-equine-platinum/70">
            {panel.may_ask.find((f) => f.field === form.field)?.label} (now {shown(form.field, panel.turnout[form.field])})
            {form.field === "turnout_schedule" ? (
              <select className="input block" required value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })}
                data-testid="turnout-request-value">
                <option value="">Choose…</option>
                {panel.schedules.filter((s) => s !== panel.turnout.turnout_schedule).map((s) => <option key={s} value={s}>{SCHEDULE_LABEL[s] || s}</option>)}
              </select>
            ) : (
              <input className="input block" required maxLength={200} value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })}
                data-testid="turnout-request-value" />
            )}
          </label>
          <button type="submit" className="btn-primary" disabled={busy || !form.value.trim()} data-testid="turnout-request-send">Send request</button>
          <button type="button" className="btn-secondary" onClick={() => setForm(null)}>Cancel</button>
        </form>
      )}
      {panel.requests.length === 0
        ? <div className="text-[13px] text-equine-platinum/60">No turnout requests for this horse.</div>
        : panel.requests.map((r) => <TurnoutRequestRow key={r.id} row={r} busy={busy} onDecide={decide} onWithdraw={withdraw} />)}
    </Card>
  );
}
