import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { amountMatcher } from "../lib/doseOutcomes";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { Card } from "./Primitives";

// Founder C54 (3 Nov 2026): a medication order is quick to enter (medicine, dose, how often, route, times) and nothing
// is filled in for the person: route and times stay empty unless typed. Offered only where the server says this person
// may enter an order for this horse (GET /care/order-entry, decided as the write decides it; 404 while
// CARE_ORDER_QUICK_ENTRY_ENABLED is off, and then nothing shows). Who may give the medicine comes with C56.
export const ORDER_ENTRY = "/care/order-entry";
// FF-10-R010 PR 1 (CARE_ORDER_OPERATIONS_ENABLED; the probe answers operations: true): every save carries a request id,
// kept in this form's private draft before it is sent, so a retry or a reload sends the same order again and the server
// makes it once, after deciding again that this person may order for this horse. Off, the form works as before.
export const ORDER_DRAFT = "medication_order";
const UNCONFIRMED = "This order's save wasn't confirmed. Save it again to send the same order; it won't be made twice.";
// The server's coded 409s for a save whose request already made an order (core/medication_orders): that save is settled,
// so the draft is cleared and the save is never sent again; the person is told why.
const SETTLED = {
  medication_request_reused: "This save had already made an order, so nothing new was saved. Check the medication list before entering it again.",
};
// The user's answers of 15 Dec (#1700). A save still waiting can be given up on, once the person is told it may have
// been made. A save made before the horse moved barns (409 medication_request_other_barn) offers the copy the move
// carried to the barn the horse is in now, when there is one, or a new order there under a new request.
const OTHER_BARN = "medication_request_other_barn";
const STOP_WARNING = "This save may already have been made. If you stop waiting, nothing more is sent for it.";
const STOPPED = "Stopped waiting for that save. It may already have been made: check the medication list before entering it again.";
const CANT_STOP = "Stopping didn't go through. Don't save this order again; try Stop waiting again in a moment.";
// The barn the horse is in now may be the one the order was made in, if it has come back since.
const MOVED = "This save had already made an order before the horse moved.";
const SECOND_THERE = "The barn it is in now already has the copy the move carried, so saving it again makes a second order there.";
const USED_COPY = "The copy the move carried is in the medication list. Nothing new was saved.";
// A save sent again returns the order it made, which a list loaded since may already hold: it is listed once.
export const withOrder = (list, order) => [order, ...(list || []).filter((o) => !order?.id || o?.id !== order.id)];
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `order-${Date.now()}-${Math.random().toString(36).slice(2)}`;

const FIELD = "mt-1 w-full bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink";

function OrderForm({ horseId, answer, requestConfig, onCreated, onSettled, onClose }) {
  const operations = answer.operations === true;
  const [name, setName] = useState("");
  const [dosage, setDosage] = useState("");
  const [frequency, setFrequency] = useState("");
  const [route, setRoute] = useState("");
  const [times, setTimes] = useState([]);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(null);
  const [touched, setTouched] = useState(false);   // what is missing is said once the person has started, not on open
  const [submission, setSubmission] = useState(null);   // the save sent whose outcome isn't known yet (operations on)
  // The request the form holds now, read when an answer lands: another copy of the draft chosen meanwhile is its own
  // save, and an answer to the one sent before is not applied to it.
  const held = useRef(null);
  const hold = (value) => { held.current = value?.request_id || null; setSubmission(value); };
  const [moved, setMoved] = useState(null);   // { copy, requestId }: that save was made before the horse moved barns
  const [stopping, setStopping] = useState(false);   // the person asked to stop waiting and is asked to confirm
  const gate = useRef(false);   // one save at a time, from the first press: keeping the draft is awaited before sending
  const form = { name, dosage, frequency, route, times };
  const recovery = useProtectedDraft({ adapter: ORDER_DRAFT, subjectId: horseId, enabled: operations,
    value: { form, submission }, label: "Medication order",
    onRestore: (value) => {
      const kept = value?.form || {};
      setName(kept.name || ""); setDosage(kept.dosage || ""); setFrequency(kept.frequency || ""); setRoute(kept.route || "");
      setTimes(Array.isArray(kept.times) ? kept.times : []);
      hold(value?.submission || null);
      setMoved(null);   // another copy of the draft: its own save, sent again before anything is offered for it
      setStopping(false);
      setRefused(null);
      setTouched(true);
    },
    onSubmit: () => send(),
    onDiscard: () => {
      setName(""); setDosage(""); setFrequency(""); setRoute(""); setTimes([]); hold(null); setMoved(null);
      setStopping(false);
    } });
  const matcher = amountMatcher(answer.dosage_pattern);
  const problem = !name.trim() ? "Enter the medicine."
    : !matcher.test(dosage) ? "Enter the dose as a number with a unit (for example 1 g)."
    : !frequency.trim() ? "Say how often it is given."
    : times.some((t) => !t) ? "Enter each time, or remove it."
    : null;
  const order = () => ({ name: name.trim(), dosage: dosage.trim(), frequency: frequency.trim(), route: route.trim() || null, times });
  const waiting = operations && submission;   // an unconfirmed save is sent again exactly as it was
  // The move's choices answer one request: an answer that lands after another copy of the draft was chosen offers none.
  const movedNow = waiting && moved && moved.requestId === submission.request_id ? moved : null;
  // ``renew``: the same order under a new request (a moved horse's "Save it again"), kept in the draft before it is sent.
  const send = async ({ renew = false } = {}) => {
    if (gate.current || (!waiting && problem) || (operations && !recovery.ready)) return false;
    gate.current = true;
    setBusy(true);
    setRefused(null);
    setMoved(null);
    setStopping(false);
    const fresh = !waiting || renew;   // a request never sent before: refused outright, it was never made
    let pending = waiting && !renew ? submission : null, sent = false;
    try {
      if (operations && !pending) {
        pending = { state: "unknown", request_id: newRequestId(), body: renew ? submission.body : order() };
        try {
          // On the account, not only this device: a save resumed elsewhere still sends this request id.
          await recovery.preserve({ form, submission: pending }, { accountAcknowledgement: true });
        } catch {
          pending = null;
          setRefused("This order couldn't be kept in your private draft first. Nothing was sent; keep this page open and try again.");
          return false;
        }
        hold(pending);
      }
      sent = true;
      const made = await api.post("/medications", pending ? { horse_id: horseId, ...pending.body, request_id: pending.request_id }
        : { horse_id: horseId, ...order() }, requestConfig);
      if (pending && held.current !== pending.request_id) return false;   // another copy of the draft is the form's now
      if (operations) {
        await recovery.complete();
        hold(null);
      }
      onCreated(made.data);
      return true;
    } catch (e) {
      if (pending && sent && held.current !== pending.request_id) return false;   // that answer isn't the copy's now
      const status = e?.response?.status;
      const detail = e?.response?.data?.detail;
      if (pending && status === 409 && SETTLED[detail?.code]) {   // this request made an order: nothing is left to send
        await recovery.complete();
        hold(null);
        onSettled(SETTLED[detail.code]);
        return true;   // nothing is left to save: the leave dialog may go on
      }
      if (pending && status === 409 && detail?.code === OTHER_BARN) {   // the person chooses what becomes of it
        setMoved({ copy: detail.moved_copy !== false, requestId: pending.request_id });   // unsaid: a move carries one
        return false;
      }
      const said = typeof detail === "string" ? detail : typeof detail?.message === "string" ? detail.message : null;
      const refusedOutright = status >= 400 && status < 500 && ![408, 409, 429].includes(status);
      // A first save the server refused outright was never made; a refused retry may have been made before, so it stays.
      if (pending && fresh && sent && refusedOutright) hold(null);
      setRefused(said || (pending && !(refusedOutright && fresh) ? UNCONFIRMED
        : "This order was not saved. Check your connection and try again."));
      return false;
    } finally {
      gate.current = false;
      setBusy(false);
    }
  };
  const save = (event) => { event.preventDefault(); send(); };
  // The save is given up on, or answered by the copy a move carried: the draft is cleared and the form closes and says so.
  const settleWith = async (notice) => {
    if (gate.current) return;
    gate.current = true;
    setBusy(true);
    let cleared = false;
    try {
      cleared = (await recovery.complete()) === true;   // useProtectedDraft answers false when its cleanup failed
    } catch {
      cleared = false;
    } finally {
      gate.current = false;
      setBusy(false);
    }
    if (!cleared) {
      setStopping(false);
      setRefused(CANT_STOP);
      return;
    }
    hold(null);
    setMoved(null);
    setStopping(false);
    onSettled(notice);
  };
  const close = () => (operations ? recovery.guardLeave(onClose) : onClose());
  const setTime = (i, value) => setTimes((all) => all.map((t, j) => (j === i ? value : t)));
  return (
    <form onSubmit={save} onChange={() => { setTouched(true); setRefused(null); }} className="space-y-2" data-testid="med-order-form">
      {operations && <RecoveryStatus recovery={recovery} />}
      {waiting && !refused && !movedNow && <p role="alert" className="text-[12px] text-equine-clay">{UNCONFIRMED}</p>}
      <label className="block text-[12px] text-equine-ink">Medicine
        <input value={name} maxLength={120} disabled={busy || Boolean(waiting)} onChange={(e) => setName(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-[12px] text-equine-ink">Dose
        <input value={dosage} maxLength={40} disabled={busy || Boolean(waiting)} onChange={(e) => setDosage(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-[12px] text-equine-ink">How often
        <input value={frequency} maxLength={120} disabled={busy || Boolean(waiting)} onChange={(e) => setFrequency(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-[12px] text-equine-ink">Route (optional)
        <input value={route} maxLength={60} disabled={busy || Boolean(waiting)} onChange={(e) => setRoute(e.target.value)} className={FIELD} />
      </label>
      <fieldset className="space-y-1.5">
        <legend className="text-[12px] text-equine-ink">Times (optional)</legend>
        {times.map((t, i) => (   // a time's place in the list is its identity: nothing else names it
          <div key={i} className="flex gap-2 items-center">
            <input type="time" aria-label={`Time ${i + 1}`} value={t} disabled={busy || Boolean(waiting)} onChange={(e) => setTime(i, e.target.value)}
              className="bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
            <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy || Boolean(waiting)}
              onClick={() => { setTouched(true); setTimes((all) => all.filter((_, j) => j !== i)); }}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy || Boolean(waiting)}
          onClick={() => { setTouched(true); setTimes((all) => [...all, ""]); }}>Add a time</button>
      </fieldset>
      {/* Always in the page, so a screen reader announces each change of what is missing. */}
      <p role="status" className="text-[12px] text-equine-clay">{touched && problem && !waiting ? problem : ""}</p>
      {refused && <p role="alert" className="text-[12px] text-equine-clay">{refused}</p>}
      {movedNow && (
        <div className="space-y-1.5">
          <p role="alert" className="text-[12px] text-equine-clay">{MOVED}</p>
          {movedNow.copy && <p className="text-[12px] text-equine-ink">{SECOND_THERE}</p>}
          <div className="flex flex-wrap gap-2">
            {movedNow.copy && (
              <button type="button" className="btn-primary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy || !recovery.ready}
                onClick={() => settleWith(USED_COPY)}>Use the copy in its current barn</button>
            )}
            <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11"
              disabled={busy || (operations && !recovery.ready)} onClick={() => send({ renew: true })}>
              {movedNow.copy ? "Save it again in its current barn" : "Save it in its current barn"}
            </button>
          </div>
        </div>
      )}
      {waiting && (stopping ? (
        <div className="space-y-1.5">
          <p className="text-[12px] text-equine-ink">{STOP_WARNING}</p>
          <div className="flex gap-2">
            <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy || !recovery.ready}
              onClick={() => settleWith(STOPPED)}>Stop waiting</button>
            <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy}
              onClick={() => setStopping(false)}>Keep waiting</button>
          </div>
        </div>
      ) : (
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy || !recovery.ready}
          onClick={() => setStopping(true)}>Stop waiting for this save</button>
      ))}
      <div className="flex gap-2">
        <button className="btn-primary text-[12px] !py-1.5 !px-3 min-h-11 disabled:opacity-50"
          disabled={busy || (!waiting && Boolean(problem)) || (operations && !recovery.ready) || Boolean(movedNow)}>
          Save order
        </button>
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy} onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

// A link from Private drafts (pages/PrivateDrafts privateDraftHome) asks for the form to open with its draft.
const resumingDraft = () => new URLSearchParams(window.location.search).get("careDraft") === ORDER_DRAFT;

export default function MedicationOrderEntry({ horseId, requestConfig, onCreated }) {
  const [answer, setAnswer] = useState(null);
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState(null);   // what became of the last save, said once the form closes
  useEffect(() => {
    let live = true;
    setAnswer(null);
    api.get(ORDER_ENTRY, { ...requestConfig, params: { horse_id: horseId } })
      .then((r) => {
        if (!live) return;
        setAnswer(r?.data || null);
        if (r?.data?.can_order && r.data.operations === true && resumingDraft()) setOpen(true);
      })
      .catch(() => { if (live) setAnswer(null); });   // off (404), refused or unreachable: the form is not offered
    return () => { live = false; };
  }, [horseId, requestConfig]);
  if (!answer?.can_order) return null;
  const created = (order) => {
    setOpen(false);
    setNotice(`${order?.name || "The order"} saved as an order.`);
    onCreated(order);
  };
  const settled = (said) => { setOpen(false); setNotice(said); };
  return (
    <Card className="mb-4" data-testid="med-order-entry">
      {open ? (
        <OrderForm horseId={horseId} answer={answer} requestConfig={requestConfig} onCreated={created} onSettled={settled}
          onClose={() => setOpen(false)} />
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className="btn-primary text-[12px] !py-1.5 !px-3 min-h-11"
            onClick={() => { setNotice(null); setOpen(true); }}>New medication order</button>
          {notice && <p role="status" className="text-[12px] text-equine-inkMuted">{notice}</p>}
        </div>
      )}
    </Card>
  );
}
