import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { amountMatcher } from "../lib/doseOutcomes";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { Card } from "./Primitives";

// Founder C54 (3 Nov 2026): a medication order is quick to enter (medicine, dose, how often, route, times) and nothing
// is filled in for the person: route and times stay empty unless typed. Offered only where the server says this person
// may enter an order for this horse (GET /care/order-entry, decided as the write decides it; 404 while
// CARE_ORDER_QUICK_ENTRY_ENABLED is off, and then nothing shows). Who may give the medicine (C56; the probe lists the
// people who may be named while CARE_ORDER_GIVERS_ENABLED is on) is chosen by the person: nobody is ticked for them.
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
// The lead on #2056 (7752235138): stopping, or using the copy, first asks the account to keep the draft without its
// save, then clears this device's copy either way, so someone who has lost the horse is never stuck. When the account
// didn't confirm, another device may still hold the save, and the person is told so.
const ACCOUNT_NOT_UPDATED = "Your account couldn't be updated, so another device may still offer this save.";
// What the account keeps of a save that is let go: an empty form, so no device restores the order as new input whose
// Save would make a second order if the first was made (the independent review of the follow-up).
const LET_GO = { form: { name: "", dosage: "", frequency: "", route: "", times: [] }, submission: null };
// A person on the list whose account has no name (core/medication_givers.offered).
const NO_NAME = "No name on file";
const NOT_LISTED = "medication_givers_not_listed";   // core/medication_givers.NOT_LISTED_CODE
// A save's outcome stands when this device couldn't clear its draft: the draft may open again, and sending its save
// again answers with the order already made (CodeRabbit on #2056).
const NOT_CLEARED = "Its private draft couldn't be cleared on this device, so it may open again; saving it again won't make a second order.";
// The barn the horse is in now may be the one the order was made in, if it has come back since.
const MOVED = "This save had already made an order before the horse moved.";
const SECOND_THERE = "The barn it is in now already has the copy the move carried, so saving it again makes a second order there.";
const USED_COPY = "The copy the move carried is in the medication list. Nothing new was saved.";
// A save sent again returns the order it made, which a list loaded since may already hold: it is listed once.
export const withOrder = (list, order) => [order, ...(list || []).filter((o) => !order?.id || o?.id !== order.id)];
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `order-${Date.now()}-${Math.random().toString(36).slice(2)}`;

const FIELD = "mt-1 w-full bg-equine-surface border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink";

function OrderForm({ horseId, answer, requestConfig, onCreated, onSettled, onClose }) {
  const operations = answer.operations === true;
  const [name, setName] = useState("");
  const [dosage, setDosage] = useState("");
  const [frequency, setFrequency] = useState("");
  const [route, setRoute] = useState("");
  const [times, setTimes] = useState([]);
  const offered = Array.isArray(answer.givers) ? answer.givers.filter((p) => typeof p?.id === "string") : [];
  const [givers, setGivers] = useState([]);   // C56: who may give it, as ids; none until the person ticks someone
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
  // Letting the save go (settleWith): from then on the draft holds nothing (LET_GO), so no render writes the save or the
  // order's words back to the account between the account's copy and this device's cleanup.
  const [lettingGo, setLettingGo] = useState(false);
  // The question takes the focus when it replaces the button that had it, and Keep waiting gives it back (the lead).
  const question = useRef(null);
  const stopButton = useRef(null);
  const refocus = useRef(false);
  useEffect(() => {
    if (stopping) question.current?.focus();
    else if (refocus.current) { refocus.current = false; stopButton.current?.focus(); }
  }, [stopping]);
  const gate = useRef(false);   // one save at a time, from the first press: keeping the draft is awaited before sending
  // Who may give it is kept only where people are offered: elsewhere the draft is as it was.
  const form = { name, dosage, frequency, route, times, ...(offered.length ? { givers } : {}) };
  const recovery = useProtectedDraft({ adapter: ORDER_DRAFT, subjectId: horseId, enabled: operations,
    value: lettingGo ? LET_GO : { form, submission }, label: "Medication order",
    onRestore: (value) => {
      const kept = value?.form || {};
      const text = (field) => (typeof field === "string" ? field : "");   // a value that isn't text opens empty
      setName(text(kept.name)); setDosage(text(kept.dosage)); setFrequency(text(kept.frequency)); setRoute(text(kept.route));
      setTimes(Array.isArray(kept.times) ? kept.times.filter((t) => typeof t === "string") : []);
      setGivers(Array.isArray(kept.givers) ? kept.givers.filter((g) => typeof g === "string") : []);
      hold(value?.submission || null);   // another copy of the draft: its own save, and no choice made for another
      setStopping(false);
      setRefused(null);
      setTouched(true);
    },
    onSubmit: () => send(),
    onDiscard: () => {
      setName(""); setDosage(""); setFrequency(""); setRoute(""); setTimes([]); setGivers([]); hold(null);
      setStopping(false);
    } });
  const matcher = amountMatcher(answer.dosage_pattern);
  const problem = !name.trim() ? "Enter the medicine."
    : !matcher.test(dosage) ? "Enter the dose as a number with a unit (for example 1 g)."
    : !frequency.trim() ? "Say how often it is given."
    : times.some((t) => !t) ? "Enter each time, or remove it."
    : null;
  // Only the people still offered are sent: a draft kept from before may name someone no longer on the list.
  const listed = (ids) => (Array.isArray(ids) ? ids : []).filter((id) => offered.some((p) => p.id === id));
  const chosen = listed(givers);
  const order = () => ({ name: name.trim(), dosage: dosage.trim(), frequency: frequency.trim(), route: route.trim() || null, times,
    ...(chosen.length ? { givers: chosen } : {}) });
  const waiting = operations && submission;   // an unconfirmed save is sent again exactly as it was
  // The move's choices answer one request: an answer that lands after another copy of the draft was chosen offers none.
  const movedNow = waiting && moved && moved.requestId === submission.request_id ? moved : null;
  // Whether this device's copy of the draft was cleared: useProtectedDraft answers false when its cleanup failed.
  const clearDraft = async () => {
    try { return (await recovery.complete()) === true; } catch { return false; }
  };
  // A renewed order names only the people still offered here: the horse's new barn has its own list.
  const renewed = () => {
    const { givers: kept, ...body } = submission.body;
    const still = listed(kept);
    return still.length ? { ...body, givers: still } : body;
  };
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
        pending = { state: "unknown", request_id: newRequestId(), body: renew ? renewed() : order() };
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
      const cleared = operations ? await clearDraft() : true;
      if (operations) hold(null);
      onCreated(made.data, cleared ? null : NOT_CLEARED);
      return true;
    } catch (e) {
      if (pending && sent && held.current !== pending.request_id) return false;   // that answer isn't the copy's now
      const status = e?.response?.status;
      const detail = e?.response?.data?.detail;
      if (pending && status === 409 && SETTLED[detail?.code]) {   // this request made an order: nothing is left to send
        const cleared = await clearDraft();
        hold(null);
        onSettled(cleared ? SETTLED[detail.code] : `${SETTLED[detail.code]} ${NOT_CLEARED}`);
        return true;   // nothing is left to save: the leave dialog may go on
      }
      if (pending && status === 409 && detail?.code === OTHER_BARN) {   // the person chooses what becomes of it
        setMoved({ copy: detail.moved_copy !== false, requestId: pending.request_id });   // unsaid: a move carries one
        return false;
      }
      const said = typeof detail === "string" ? detail : typeof detail?.message === "string" ? detail.message : null;
      const refusedOutright = status >= 400 && status < 500 && ![408, 409, 429].includes(status);
      // A first save the server refused outright was never made; a refused retry may have been made before, so it stays,
      // unless it was refused for who it names, which the server checks only once it finds no order made under it.
      const neverMade = refusedOutright && (fresh || detail?.code === NOT_LISTED);
      if (pending && sent && neverMade) hold(null);
      setRefused(said || (pending && !neverMade ? UNCONFIRMED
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
    setLettingGo(true);
    let kept = false;
    try {
      // On the account first: another device that resumes this draft no longer holds the save.
      await recovery.preserve(LET_GO, { accountAcknowledgement: true });
      kept = true;
    } catch {
      kept = false;
    }
    try {
      await clearDraft();   // this device's copy, either way
    } finally {
      gate.current = false;
      setBusy(false);
    }
    hold(null);
    setMoved(null);
    setStopping(false);
    setLettingGo(false);
    onSettled(kept ? notice : `${notice} ${ACCOUNT_NOT_UPDATED}`);
  };
  const close = () => (operations ? recovery.guardLeave(onClose) : onClose());
  const setTime = (i, value) => setTimes((all) => all.map((t, j) => (j === i ? value : t)));
  return (
    <form onSubmit={save} onChange={() => { setTouched(true); setRefused(null); }} className="space-y-2" data-testid="med-order-form">
      {operations && <RecoveryStatus recovery={recovery} busy={busy} />}
      {waiting && !refused && !movedNow && <p role="alert" className="text-sm text-equine-clay">{UNCONFIRMED}</p>}
      <label className="block text-sm text-equine-ink">Medicine
        <input value={name} maxLength={120} disabled={busy || Boolean(waiting)} onChange={(e) => setName(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-sm text-equine-ink">Dose
        <input value={dosage} maxLength={40} disabled={busy || Boolean(waiting)} onChange={(e) => setDosage(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-sm text-equine-ink">How often
        <input value={frequency} maxLength={120} disabled={busy || Boolean(waiting)} onChange={(e) => setFrequency(e.target.value)} className={FIELD} />
      </label>
      <label className="block text-sm text-equine-ink">Route (optional)
        <input value={route} maxLength={60} disabled={busy || Boolean(waiting)} onChange={(e) => setRoute(e.target.value)} className={FIELD} />
      </label>
      <fieldset className="space-y-1.5">
        <legend className="text-sm text-equine-ink">Times (optional)</legend>
        {times.map((t, i) => (   // a time's place in the list is its identity: nothing else names it
          <div key={i} className="flex gap-2 items-center">
            <input type="time" aria-label={`Time ${i + 1}`} value={t} disabled={busy || Boolean(waiting)} onChange={(e) => setTime(i, e.target.value)}
              className="bg-equine-surface border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
            <button type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11" disabled={busy || Boolean(waiting)}
              onClick={() => { setTouched(true); setTimes((all) => all.filter((_, j) => j !== i)); }}>Remove</button>
          </div>
        ))}
        <button type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11" disabled={busy || Boolean(waiting)}
          onClick={() => { setTouched(true); setTimes((all) => [...all, ""]); }}>Add a time</button>
      </fieldset>
      {offered.length > 0 && (
        <fieldset className="space-y-1.5" data-testid="med-order-givers">
          <legend className="text-sm text-equine-ink">Who may give it (optional)</legend>
          {offered.map((person) => (
            <label key={person.id} className="flex items-center gap-2 text-sm text-equine-ink min-h-11">
              <input type="checkbox" checked={givers.includes(person.id)} disabled={busy || Boolean(waiting)}
                onChange={(e) => setGivers((all) => (e.target.checked ? [...all.filter((id) => id !== person.id), person.id]
                  : all.filter((id) => id !== person.id)))} />
              <span>{person.name || NO_NAME}{person.role ? `, ${person.role}` : ""}</span>
            </label>
          ))}
        </fieldset>
      )}
      {/* Always in the page, so a screen reader announces each change of what is missing. */}
      <p role="status" className="text-sm text-equine-clay">{touched && problem && !waiting ? problem : ""}</p>
      {refused && <p role="alert" className="text-sm text-equine-clay">{refused}</p>}
      {movedNow && (
        <div className="space-y-1.5">
          <p role="alert" className="text-sm text-equine-clay">{MOVED}</p>
          {movedNow.copy && <p className="text-sm text-equine-ink">{SECOND_THERE}</p>}
          <div className="flex flex-wrap gap-2">
            {movedNow.copy && (
              <button type="button" className="btn-primary text-sm !py-1.5 !px-3 min-h-11" disabled={busy || !recovery.ready}
                onClick={() => settleWith(USED_COPY)}>Use the copy in its current barn</button>
            )}
            <button type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11"
              disabled={busy || (operations && !recovery.ready)} onClick={() => send({ renew: true })}>
              {movedNow.copy ? "Save it again in its current barn" : "Save it in its current barn"}
            </button>
          </div>
        </div>
      )}
      {waiting && (stopping ? (
        <div className="space-y-1.5">
          <p ref={question} tabIndex={-1} className="text-sm text-equine-ink">{STOP_WARNING}</p>
          <div className="flex gap-2">
            <button type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11" disabled={busy || !recovery.ready}
              onClick={() => settleWith(STOPPED)}>Stop waiting</button>
            <button type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11" disabled={busy}
              onClick={() => { refocus.current = true; setStopping(false); }}>Keep waiting</button>
          </div>
        </div>
      ) : (
        <button ref={stopButton} type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11" disabled={busy || !recovery.ready}
          onClick={() => setStopping(true)}>Stop waiting for this save</button>
      ))}
      <div className="flex gap-2">
        <button className="btn-primary text-sm !py-1.5 !px-3 min-h-11 disabled:opacity-50"
          disabled={busy || (!waiting && Boolean(problem)) || (operations && !recovery.ready) || Boolean(movedNow)}>
          Save order
        </button>
        <button type="button" className="btn-secondary text-sm !py-1.5 !px-3 min-h-11" disabled={busy} onClick={close}>Cancel</button>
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
  const created = (order, also) => {
    setOpen(false);
    setNotice(`${order?.name || "The order"} saved as an order.${also ? ` ${also}` : ""}`);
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
          <button type="button" className="btn-primary text-sm !py-1.5 !px-3 min-h-11"
            onClick={() => { setNotice(null); setOpen(true); }}>New medication order</button>
          {notice && <p role="status" className="text-sm text-equine-inkMuted">{notice}</p>}
        </div>
      )}
    </Card>
  );
}
