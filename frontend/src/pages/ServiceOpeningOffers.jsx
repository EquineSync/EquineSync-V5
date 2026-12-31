import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import { refusalWords } from "../lib/refusalWords";
import { Link, useInRouterContext } from "react-router-dom";
import { ROLE_GROUPS, canAccessRole } from "../lib/permissions";
import { PROFILE_READERS, riderProfilePath } from "../lib/riderProfiles";
import { StatusPill } from "../components/Primitives";

function contact(row, openingId, state) {
  if (!row?.id || row.opening_id !== openingId || row.state !== state || typeof row.contact_name !== "string") {
    throw new Error("Unexpected offer contact");
  }
  return { id: row.id, name: row.contact_name };
}

const offerLabels = new Map([
  ["offered", "Offered"], ["expired", "Expired"],
  ["accepted_pending_steps", "Accepted, pending steps"], ["declined", "Declined"],
]);

const writeCopy = {
  offer: { pending: "Recording offer…", success: "Offer recorded.", noun: "offer" },
  answer: { pending: "Recording answer…", success: "Answer recorded.", noun: "answer" },
  "withdraw-offer": { pending: "Withdrawing offer…", success: "Offer withdrawn.", noun: "withdrawal" },
};

// The steps an accepted place still waits on (core/service_openings._required_steps), in words.
// The guardian step stays until someone confirms it isn't needed, as for a rider whose adulthood isn't recorded.
const stepLabels = new Map([["agreement", "Agreement to sign"], ["guardian", "Guardian or adult age to confirm"],
  ["payer", "Payer to set up"]]);
// Where each step stands, read by the server from that step's own workflow each time the opening is read
// (core/service_openings.step_states). An agreement with no type of its own (training, rehab, other) has no state:
// "confirm" says to confirm it on Forms & Signatures. Only a list naming exactly the stored steps, in their order, with
// states known here, is shown; anything else, as from a server without states, shows the steps without them.
const stateWords = new Map([["done", "Done"], ["waiting", "Waiting"], ["payer_to_accept", "Waiting for the payer to accept"]]);
function stepStatesOf(row) {
  const states = row?.step_states;
  const steps = row?.acceptance?.pending_steps;
  if (!Array.isArray(states) || !Array.isArray(steps) || states.length !== steps.length) return null;
  const out = new Map();
  for (let i = 0; i < steps.length; i += 1) {
    const item = states[i];
    const known = stateWords.has(item?.state) || (item?.state === "confirm" && steps[i] === "agreement");
    if (!item || item.step !== steps[i] || !known || out.has(item.step)) return null;
    out.set(item.step, item.state);
  }
  return out;
}

// FF-46-R004: where staff do each step, as a link under it named as that page's menu entry (lib/roleNavigation.js),
// shown only to someone that page's route admits (App.js), so a link never opens a refusal. Two of App.js's lists are written there in place, so they are repeated here:
// /riders is BN17D_DIRECT_ROUTE_ROLES.facilityDirectory, and /billing/responsibilities is written on its route.
// Nothing here clears a step: each belongs to its own workflow (core/service_openings.py), and the list says so.
const RIDERS_ROLES = ["admin", "barn_owner"];
const BILLING_RESPONSIBILITY_ROLES = ["admin", "barn_owner", "barn_manager"];
const stepLink = (step, row) => {
  if (step === "agreement") return { label: "Forms & Signatures", to: "/forms-signatures", roles: ROLE_GROUPS.documents };
  if (step === "guardian") {
    return row.riderId ? { label: "Rider Profile", to: riderProfilePath(row.riderId), roles: PROFILE_READERS }
      : { label: "Riders", to: "/riders", roles: RIDERS_ROLES };
  }
  if (step === "payer") return { label: "Who Pays", to: "/billing/responsibilities", roles: BILLING_RESPONSIBILITY_ROLES };
  return null;
};
// In a router a Link; outside one (a test rendering the panel alone), a plain address.
function StepLink({ to, label }) {
  const routed = useInRouterContext();
  return routed ? <Link className="underline" to={to}>{label}</Link> : <a className="underline" href={to}>{label}</a>;
}

// Live while the server said so, counted down from the moment the read was sent. Two clocks count: the page's own
// timer, which a device clock set wrong does not move but which can stop while the device sleeps, and the device clock,
// which keeps counting through sleep and is only compared with itself. Whichever has run further decides, so a wrong
// clock alone, or a sleep alone, can only end an offer early here. Only a sleep together with the device clock set
// back since the read can end one late, and the server checks the deadline again on every write, so that write is
// refused.
// secondsLeft is null for an offer with no deadline; an older server sends none, and the deadline is then read
// against this device's clock, which can be wrong either way.
function isLiveOffer(row, read) {
  if (row.state !== "offered") return false;
  if (row.secondsLeft === null) return true;
  if (typeof row.secondsLeft === "number") {
    return Math.max(performance.now() - read.timer, Date.now() - read.clock) < row.secondsLeft * 1000;
  }
  return !row.deadline || Date.parse(row.deadline) > Date.now();
}

const deadlineFormat = new Intl.DateTimeFormat(undefined, {
  year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
});

const lapsedWords = { answer: "Refresh offers to check whether this offer can still be answered.",
  withdraw: "Refresh offers to check whether this offer is still live." };

export default function ServiceOpeningOffers({ opening, onWritingChange, onAvailability }) {
  const { user, barnId, requestConfig, capture, locked } = useOperationalContext();
  const { id, service, label } = opening;
  const path = "/service-openings/" + encodeURIComponent(id);
  const [detail, setDetail] = useState(null);
  const [phase, setPhase] = useState("loading");
  const [message, setMessage] = useState("");
  const [exception, setException] = useState(null);
  const [withdrawalId, setWithdrawalId] = useState(null);
  const [answering, setAnswering] = useState(null);   // { id, accepted }: the answer waiting for its confirmation
  const [writeStatus, setWriteStatus] = useState("");
  const [deadline, setDeadline] = useState("");
  const deadlineInput = useRef(null);
  const title = useRef(null);
  const writing = useRef(false);
  const generation = useRef(0);
  const readAt = useRef({ timer: 0, clock: 0 });
  // One question at a time across the panel: asking about a live offer closes any other question, and the
  // offer-out-of-order or offer-again form, and opening that form closes a question. A question's Confirm takes focus,
  // and Cancel gives it back to the button that asked, or to the panel's title once that button is gone (its offer
  // lapsed); a lapsed offer's message sends focus to the title too.
  const questionId = useId();
  const confirmButton = useRef(null);
  const askers = useRef(new Map());
  const returnTo = useRef(null);
  const asker = key => node => { if (node) askers.current.set(key, node); else askers.current.delete(key); };
  useEffect(() => {
    if (answering || withdrawalId) { confirmButton.current?.focus(); return; }
    const back = returnTo.current;
    returnTo.current = null;
    if (back) (askers.current.get(back) ?? title.current)?.focus();
  }, [answering, withdrawalId]);

  const load = useCallback(async () => {
    const current = capture();
    if (!current() || writing.current) return;
    const attempt = ++generation.current;
    const accepts = () => current() && generation.current === attempt;
    setException(null);
    setWithdrawalId(null);
    setAnswering(null);
    setWriteStatus("");
    setDeadline("");
    setPhase("loading");
    setMessage("");
    setDetail(null);
    try {
      const sent = { timer: performance.now(), clock: Date.now() };
      const { data } = await api.get(path, requestConfig);
      if (!accepts()) return;
      if (data?.id !== id || data.barn_id !== barnId || data.service !== service ||
          !Number.isInteger(data.places_free) || data.places_free < 0 ||
          !Number.isInteger(data.places_held) || data.places_held < 0 ||
          !Array.isArray(data.queue) || !Array.isArray(data.others)) {
        throw new Error("Unexpected opening detail");
      }
      readAt.current = sent;
      setDetail({
        open: data.status === "open", held: data.places_held, free: data.places_free,
        waiting: data.queue.map(row => contact(row, id, "waiting")),
        offers: data.others
          .filter(row => offerLabels.has(row.state))
          .map(row => ({
            ...contact(row, id, row.state), state: row.state,
            steps: row.state === "accepted_pending_steps" ? row.acceptance?.pending_steps : null,
            states: row.state === "accepted_pending_steps" ? stepStatesOf(row) : null,
            riderId: typeof row.rider_id === "string" && row.rider_id ? row.rider_id : null,
            exceptionReason: row.offer?.exception_reason,
            deadline: row.offer?.deadline ? new Date(row.offer.deadline).toISOString() : null,
            secondsLeft: row.offer_seconds_left === null ? null
              : Number.isFinite(row.offer_seconds_left) ? row.offer_seconds_left : undefined,
          })),
      });
      onAvailability(id, data.places_free);
      setPhase("ready");
    } catch (error) {
      if (!accepts()) return;
      onAvailability(id, null);
      setPhase("error");
      setMessage([401, 403, 404].includes(error?.response?.status)
        ? "This opening is unavailable." : "Could not load offers. Refresh offers to try again.");
    }
  }, [barnId, capture, id, onAvailability, path, requestConfig, service]);
  useEffect(() => { load(); }, [load]);

  const canOffer = Boolean(detail?.open && detail.free > 0);
  const next = canOffer ? detail.waiting[0] : null;
  function offer() {
    if (!canOffer) return;
    // An expired offer left the queue, so the server takes a new one like any other out of order: with its reason.
    const target = exception
      ? [...detail.waiting.slice(1), ...detail.offers.filter(row => row.state === "expired")].find(row => row.id === exception.id)
      : next;
    const reason = exception?.reason.trim();
    if (!target || (exception && !reason)) return;
    const body = exception ? { exception_reason: reason } : {};
    if (deadlineInput.current?.validity.badInput) {
      setMessage("Enter a complete date and time for the deadline.");
      return;
    }
    if (deadline) {
      const instant = new Date(deadline);
      if (!Number.isFinite(instant.getTime()) || instant.getTime() <= Date.now() || instant.getUTCFullYear() > 2099) {
        setMessage("Choose a future deadline before 2100.");
        return;
      }
      const localTime = new Date(instant.getTime() - instant.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
      if (localTime !== deadline) {
        setMessage("Choose a valid local time for the deadline.");
        return;
      }
      body.deadline = instant.toISOString();
    }
    return record(target.id, "offer", body, "offered");
  }

  // Asking checks the offer is still live, as confirming does: the panel has no timer, so an offer that lapsed while
  // it was open still shows its buttons until one is used.
  function ask(row, question) {
    setAnswering(null);
    setWithdrawalId(null);
    if (!isLiveOffer(row, readAt.current)) {   // nothing opens, so a reason typed into the offer form stays
      setMessage(lapsedWords[question === "withdraw" ? "withdraw" : "answer"]);
      title.current?.focus();
      return;
    }
    setException(null);
    setMessage("");
    if (question === "withdraw") setWithdrawalId(row.id);
    else setAnswering({ id: row.id, accepted: question === "accept" });
  }

  function openException(row, again) {
    setAnswering(null);
    setWithdrawalId(null);
    setException({ id: row.id, name: row.name, reason: "", ...(again ? { again: true } : {}) });
    setMessage("");
  }

  function cancel(key) {
    returnTo.current = key;
    setAnswering(null);
    setWithdrawalId(null);
  }

  function answer(row) {
    if (answering?.id !== row.id) return;
    const { accepted } = answering;
    if (!isLiveOffer(row, readAt.current) || (accepted && !detail?.open)) {
      setAnswering(null);
      setMessage(lapsedWords.answer);
      title.current?.focus();
      return;
    }
    return record(row.id, "answer", { accepted }, accepted ? "accepted_pending_steps" : "declined");
  }

  function withdraw(row) {
    if (withdrawalId !== row.id) return;
    if (!isLiveOffer(row, readAt.current)) {
      setWithdrawalId(null);
      setMessage(lapsedWords.withdraw);
      title.current?.focus();
      return;
    }
    return record(row.id, "withdraw-offer", {}, "waiting");
  }

  async function record(interestId, action, body, expectedState) {
    const current = capture();
    if (!current() || writing.current || phase !== "ready") return;
    setMessage("");
    writing.current = true;
    onWritingChange(true);
    const copy = writeCopy[action];
    const before = { detail, exception };
    setException(null);
    setWithdrawalId(null);
    setAnswering(null);
    setPhase("saving");
    setWriteStatus(copy.pending);
    setDetail(null);
    onAvailability(id, null);
    try {
      const { data } = await api.post(path + "/interests/" + encodeURIComponent(interestId) + "/" + action, body, requestConfig);
      if (!current()) return;
      if (data?.id !== interestId || data.opening_id !== id || data.state !== expectedState) {
        throw new Error("Unconfirmed response");
      }
      setWriteStatus(copy.success);
      setPhase("recorded");
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (action === "offer" && status === 422) {   // nothing was recorded: say what to put right, and keep the typing
        setDetail(before.detail);
        setException(before.exception);
        onAvailability(id, before.detail.free);
        setWriteStatus("");
        setPhase("ready");
        const words = refusalWords(error, "The offer could not be recorded. Check the deadline and reason.");
        // An ordinary offer goes to whoever was first when this list was read. Someone else may be first now.
        setMessage(before.exception ? words : `${words} If the queue has changed, refresh offers to see it.`);
        return;
      }
      setPhase("error");
      setWriteStatus("");
      if ([401, 403, 404].includes(status)) setMessage("This opening is unavailable.");
      else if ([409, 422].includes(status)) setMessage(`The ${copy.noun} could not be recorded. Refresh offers to check its current state.`);
      else setMessage(`We could not confirm the ${copy.noun}. Refresh offers before trying again.`);
    } finally {
      writing.current = false;
      if (current()) onWritingChange(false);
    }
  }

  if (locked) return <p role="alert">This opening is unavailable.</p>;
  return (
    <section aria-label={"Offers for " + label} className="mt-4 grid gap-3 border-t border-equine-hairline pt-4">
      <h3 ref={title} tabIndex={-1} className="font-serif text-lg text-equine-ink">Place offers</h3>
      {phase === "loading" && <p role="status">Loading offers…</p>}
      {writeStatus && <p role="status">{writeStatus}</p>}
      {message && <p role="alert">{message}</p>}
      {detail && (
        <>
          <p>Places held: {detail.held}</p>
          <p>Places free: {detail.free}</p>
          {detail.offers.length > 0 && (
            <ul className="space-y-2">
              {detail.offers.map(row => (
                <li key={row.id}>
                  <span>{row.name} · {offerLabels.get(row.state)}</span>
                  <div className="text-sm text-equine-inkMuted">
                    {row.deadline
                      ? <>Deadline <time dateTime={row.deadline}>{deadlineFormat.format(new Date(row.deadline))}</time></>
                      : "No deadline"}
                  </div>
                  {row.exceptionReason && <p>Exception reason: <span>{row.exceptionReason}</span></p>}
                  {Array.isArray(row.steps) && row.steps.length > 0 && (
                    <>
                      <p>Pending steps</p>
                      <ul aria-label="Pending steps" className="list-inside list-disc">
                        {row.steps.map(step => {
                          const link = stepLink(step, row);
                          const linked = link && canAccessRole(user, link.roles);
                          const state = row.states?.get(step);
                          if (state === "confirm") {
                            return <li key={step}><span>{stepLabels.get(step)}</span> · Confirm on{" "}
                              {linked ? <StepLink to={link.to} label={link.label} /> : link.label}.</li>;
                          }
                          return <li key={step}><span>{stepLabels.get(step) || "Another step"}</span>
                            {state && <> <StatusPill tone={state === "done" ? "success" : "neutral"}>{stateWords.get(state)}</StatusPill></>}
                            {linked && <> · <StepLink to={link.to} label={link.label} /></>}</li>;
                        })}
                      </ul>
                      {!row.states && (
                        <p className="text-sm text-equine-inkMuted">Each step is done on its own page. This list doesn't change when a step is done there.</p>
                      )}
                    </>
                  )}
                  {canOffer && row.state === "expired" && !exception && (
                    <button type="button" className="btn-secondary" aria-label={`Offer again to ${row.name}`}
                      onClick={() => openException(row, true)}>
                      Offer again
                    </button>
                  )}
                  {isLiveOffer(row, readAt.current) && (
                    <div className="flex flex-wrap gap-2">
                      {answering?.id === row.id ? (
                        <>
                          <p id={questionId}>{answering.accepted
                            ? `Record that ${row.name} accepted this place?`
                            : `Record that ${row.name} declined this place? The place is released, and a decline can't be undone.`}</p>
                          <button type="button" className="btn-primary" ref={confirmButton} aria-describedby={questionId}
                            onClick={() => answer(row)}>
                            {answering.accepted ? "Confirm Acceptance" : "Confirm Decline"}
                          </button>
                          <button type="button" className="btn-secondary"
                            onClick={() => cancel((answering.accepted ? "accept:" : "decline:") + row.id)}>Cancel</button>
                        </>
                      ) : withdrawalId !== row.id && (
                        <>
                          {detail.open && (
                            <button type="button" className="btn-secondary" ref={asker("accept:" + row.id)} onClick={() => ask(row, "accept")}
                              aria-label={`Record acceptance for ${row.name}`}>Record acceptance</button>
                          )}
                          <button type="button" className="btn-secondary" ref={asker("decline:" + row.id)} onClick={() => ask(row, "decline")}
                            aria-label={`Record decline for ${row.name}`}>Record decline</button>
                        </>
                      )}
                      {answering?.id === row.id ? null : withdrawalId === row.id ? (
                        <>
                          <p id={questionId}>Withdraw the offer for {row.name} and return this contact to the waiting queue?</p>
                          <button type="button" className="btn-primary" ref={confirmButton} aria-describedby={questionId}
                            onClick={() => withdraw(row)}>Confirm withdrawal</button>
                          <button type="button" className="btn-secondary" onClick={() => cancel("withdraw:" + row.id)}>Cancel</button>
                        </>
                      ) : (
                        <button type="button" className="btn-secondary" ref={asker("withdraw:" + row.id)} onClick={() => ask(row, "withdraw")}
                          aria-label={`Withdraw offer for ${row.name}`}>Withdraw offer</button>
                      )}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
          {detail.waiting.length ? (
            <ol aria-label="Waiting contacts" className="list-inside list-decimal">
              {detail.waiting.map((row, index) => (
                <li key={row.id}>
                  <span>{row.name} · Waiting</span>
                  {next && index > 0 && !exception && (
                    <button type="button" className="btn-secondary ml-2"
                      aria-label={`Offer out of order to ${row.name}`}
                      onClick={() => openException(row, false)}>
                      Offer out of order
                    </button>
                  )}
                </li>
              ))}
            </ol>
          ) : <p>No waiting inquiries.</p>}
          {(next || (canOffer && exception)) && (
            <>
              <label className="grid gap-1">
                Offer deadline (optional, {deadlineFormat.resolvedOptions().timeZone})
                <input ref={deadlineInput} type="datetime-local" className="rounded border border-equine-hairline p-2"
                  value={deadline} onChange={event => { setDeadline(event.target.value); setMessage(""); }} />
              </label>
              {exception ? (
                <fieldset className="grid gap-2">
                  <legend>{exception.again ? "Offer again to" : "Offer out of order to"} {exception.name}</legend>
                  <label className="grid gap-1">{exception.again ? "Reason for offering again" : "Exception reason"}
                    <textarea autoFocus className="rounded border border-equine-hairline p-2" required maxLength={500}
                      value={exception.reason} onChange={event => setException({ ...exception, reason: event.target.value })} />
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" className="btn-primary" disabled={!exception.reason.trim()} onClick={offer}>
                      {exception.again ? "Confirm new offer" : "Confirm out-of-order offer"}
                    </button>
                    <button type="button" className="btn-secondary" onClick={() => { setException(null); setMessage(""); title.current?.focus(); }}>
                      Cancel
                    </button>
                  </div>
                </fieldset>
              ) : (
                <button type="button" className="btn-primary" onClick={offer}>Offer place to {next.name}</button>
              )}
            </>
          )}
        </>
      )}
      <button type="button" className="btn-secondary" disabled={phase === "loading" || phase === "saving"} onClick={load}>
        Refresh offers
      </button>
    </section>
  );
}
