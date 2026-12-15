import useCareRead from "../hooks/useCareRead";
// G1 WS-E care (ES-FEAT-CARE-017 missed care, -007 stall rest) on Today:
// what was not done and needs a word from a manager, and which horses are
// on stall rest with their restrictions, so nobody turns one out.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import { requestRecoveryLeave } from "../lib/recoveryLifecycle";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertOctagon, BedDouble } from "lucide-react";
import { toast } from "sonner";
import { fmtDate, fmtTime } from "../lib/api";
import { can } from "../lib/permissions";
import { useAuth } from "../context/AuthContext";
import { Card, StatusPill } from "./Primitives";
import OwnerReadsHint from "./OwnerReadsHint";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13px]";
const humanize = (v) => String(v || "").replace(/_/g, " ");
export const restrictionText = (r) => {
  if (!r) return "";
  const turnout = r.turnout === "none" ? "no turnout" : r.turnout === "hand_walk" ? `hand walk ${r.hand_walk_minutes || "?"} min/day` : r.turnout === "small_paddock" ? "small paddock only" : humanize(r.turnout);
  return [turnout, r.notes].filter(Boolean).join(" · ");
};

// onAcknowledged (FF-29-R005 section 2): told once a miss's acknowledgment is kept, so Today's manager pulse reads again.
export default function CareWatch({ recoveryMissId, onAcknowledged }) {
  const { user } = useAuth();
  const canAck = can(user, "care:acknowledge_miss");
  const [misses, setMisses] = useState([]);
  const [orders, setOrders] = useState([]);
  const [ackFor, setAckFor] = useState(recoveryMissId || null);
  useEffect(()=>setAckFor(recoveryMissId || null),[recoveryMissId]);

  // FF-01-R006 (lead, 22 Nov 2026): a read that fails is said, never shown as an empty list.
  // - Only the server's refusal leaves the card out: any 403 ("Staff only", or the barn's own access gates). These
  //   routes never answer 404.
  // - Each read gives up after 15 s, so a hung connection ends in the failure line, not "Checking…" for ever.
  // - A failed refresh keeps the last rows shown, marked as possibly out of date: hiding horses on stall rest is the
  //   unsafe direction. An answer that is not a list is a failed read.
  // - Only the latest read of each list counts; answers from before a context lock, or an unmount, are ignored.
  // - While the first stall-rest read is slow, the card says it is still checking rather than nothing.
  const NONE = { missed: false, rest: false };
  const [failed, setFailed] = useState(NONE);
  const [settled, setSettled] = useState(NONE);   // the list's first read has answered, one way or another
  const [slow, setSlow] = useState(false);
  const [sealed, setSealed] = useState(false);
  const [pending, setPending] = useState(NONE);   // a read of the list is out: a retry says "Trying again…"
  const epoch = useRef(0);
  const latest = useRef({ missed: 0, rest: 0 });
  const read=useCareRead(()=>{epoch.current+=1;setSealed(true);setMisses([]);setOrders([]);setFailed(NONE);setSettled(NONE);setPending(NONE);setAckFor(null);});
  const load = useCallback(() => {
    const attempt = epoch.current;
    const one = (path, field, set, key) => {
      const seq = ++latest.current[key];
      const mine = () => attempt === epoch.current && seq === latest.current[key];
      setPending((p) => ({ ...p, [key]: true }));
      return read(path, { timeout: 15000 })
        .then((r) => {
          if (!mine()) return;
          const rows = r.data?.[field];
          if (!Array.isArray(rows)) throw new Error(`${path} did not answer with a list`);
          set(rows); setFailed((f) => ({ ...f, [key]: false })); setSettled((s) => ({ ...s, [key]: true }));
          setPending((p) => ({ ...p, [key]: false }));
        })
        .catch((err) => {
          if (!mine()) return;
          const refused = err?.response?.status === 403;
          if (refused) set([]);
          setFailed((f) => ({ ...f, [key]: !refused })); setSettled((s) => ({ ...s, [key]: true }));
          setPending((p) => ({ ...p, [key]: false }));
        });
    };
    return Promise.all([one("/care/missed", "misses", setMisses, "missed"), one("/care/stall-rest", "orders", setOrders, "rest")]);
  }, [read]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load,read]);
  useEffect(() => {
    if (settled.rest) return undefined;
    const timer = setTimeout(() => setSlow(true), 1500);
    return () => clearTimeout(timer);
  }, [settled.rest]);
  const checking = slow && !settled.rest;
  // A kept acknowledgment arrives here twice (the editor's onSuccess, then MissAcknowledgement's own onDone): Today is
  // told once for each miss.
  const told = useRef(null);
  const acknowledged = (id) => {
    setMisses((list) => list.filter((m) => m.id !== id)); setAckFor(null); load();
    if (told.current !== id) { told.current = id; onAcknowledged?.(); }
  };

  if (sealed || (misses.length === 0 && orders.length === 0 && !failed.missed && !failed.rest && !checking)) return null;
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-6" data-testid="care-watch">
      {(misses.length > 0 || failed.missed) && (
        <Card hover={false} data-testid="care-missed-card">
          <div className="label-eyebrow mb-1 flex items-center gap-2"><AlertOctagon className="w-3.5 h-3.5 text-equine-clay" /> Missed care</div>
          <div className="text-[12.5px] text-equine-inkMuted mb-2">Tasks whose window closed without being done. Barn management or a trainer records why and what was done about it.</div>
          {failed.missed && <ReadFailure testid={misses.length ? "care-missed-stale" : "care-missed-failed"} onRetry={load} retrying={pending.missed}>
            {misses.length ? "Missed care could not be refreshed, so this list may be out of date."
              : "Missed care could not be loaded. Check your connection before assuming nothing was missed."}</ReadFailure>}
          {misses.map((m) => (
            <div key={m.id} className="py-2 hairline" data-testid={`care-miss-${m.id}`}>
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-equine-ivory text-[13.5px] truncate">{m.task_title || humanize(m.category)}{m.horse_names?.length ? ` · ${m.horse_names.join(", ")}` : ""}</div>
                  <div className="text-[12px] text-equine-inkMuted">Due {fmtDate(m.scheduled_at)} {fmtTime(m.scheduled_at)} · missed {fmtDate(m.missed_at)} {fmtTime(m.missed_at)}</div>
                </div>
                {canAck && ackFor !== m.id && <button type="button" onClick={() => requestRecoveryLeave(() => setAckFor(m.id))} data-testid={`care-miss-ack-${m.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3 whitespace-nowrap">Acknowledge</button>}
              </div>
              {canAck && ackFor === m.id && (
                <MissAcknowledgement key={m.id} miss={m} onDone={() => acknowledged(m.id)} onClose={() => setAckFor(null)} />
              )}
            </div>
          ))}
        </Card>
      )}
      {(orders.length > 0 || failed.rest || checking) && (
        <Card hover={false} data-testid="care-stall-rest-card">
          <div className="label-eyebrow mb-1 flex items-center gap-2"><BedDouble className="w-3.5 h-3.5 text-equine-lilac" /> On stall rest</div>
          {checking && <div role="status" className="text-[13px] text-equine-inkMuted py-2" data-testid="care-stall-rest-checking">Checking which horses are on stall rest…</div>}
          {failed.rest && <ReadFailure testid={orders.length ? "care-stall-rest-stale" : "care-stall-rest-failed"} onRetry={load} retrying={pending.rest}>
            {orders.length ? "Stall rest could not be refreshed, so this list may be out of date. Check each horse's page before turnout."
              : "Stall rest could not be loaded. Check each horse's page before turnout; don't assume none is on rest."}</ReadFailure>}
          {orders.map((o) => (
            <div key={o.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`care-stall-rest-${o.horse_id}`}>
              <div className="min-w-0">
                <div className="text-equine-ivory text-[13.5px]">{o.horse_name || o.horse_id}</div>
                <div className="text-[12px] text-equine-inkMuted">{restrictionText(o.restrictions)}{o.review_date ? ` · review ${fmtDate(o.review_date)}` : ""}</div>
                <div className="text-[12px] text-equine-inkMuted">{o.reason}</div>
              </div>
              <StatusPill tone="critical">stall rest</StatusPill>
            </div>
          ))}
        </Card>
      )}
    </div>
  );
}

// The care screens' shape for a read that didn't answer (FF-10-R009): said in words, as an alert, with Try again.
// While a retry is out the words stay (nothing new is known yet) and the button says so and waits.
function ReadFailure({ testid, onRetry, retrying = false, children }) {
  return (
    <div role="alert" className="text-equine-clay text-[13px] py-2 flex items-center gap-3 flex-wrap" data-testid={testid}>
      <span>{children}</span>
      <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry} disabled={retrying} aria-busy={retrying || undefined}>
        {retrying ? "Trying again…" : "Try again"}
      </button>
    </div>
  );
}

function MissAcknowledgement({ miss, onDone, onClose }) {
  const [form, setForm] = useState({ reason: "", action: "" });
  const editor = useCareEditor({ name: "miss", subjectId: miss.id, form, setForm, label: "Missed-care explanation", onSuccess: () => onDone() });
  const save = async () => {
    if (!form.reason.trim() || !form.action.trim() || editor.disabled) return;
    if (await editor.execute("acknowledge", { reason: form.reason.trim(), action_taken: form.action.trim() })) { toast.success("Missed care acknowledged"); onDone(); }
  };
  return <div className="mt-2 space-y-2">
    <CareEditorStatus editor={editor} />
    <input disabled={editor.busy || editor.pending || editor.locked} value={form.reason || ""} onChange={e => setForm({ ...form, reason: e.target.value })} placeholder="Why it was missed" data-testid={`care-miss-reason-${miss.id}`} className={input} />
    <input disabled={editor.busy || editor.pending || editor.locked} value={form.action || ""} onChange={e => setForm({ ...form, action: e.target.value })} placeholder="What was done about it" data-testid={`care-miss-action-${miss.id}`} className={input} />
    <OwnerReadsHint horseId={miss.horse_ids?.length === 1 ? miss.horse_ids[0] : null} />
    <div className="flex gap-2"><button type="button" disabled={!form.reason.trim() || !form.action.trim() || editor.disabled} onClick={save} data-testid={`care-miss-confirm-${miss.id}`} className="btn-primary">Record</button>
    <button type="button" onClick={() => editor.guardLeave(onClose)} className="btn-secondary">Cancel</button></div>
  </div>;
}
