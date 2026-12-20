import React, { useCallback, useEffect, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import { refusalWords } from "../lib/refusalWords";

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
const stepLabels = new Map([["agreement", "Agreement to sign"], ["guardian", "Guardian to confirm"], ["payer", "Payer to set up"]]);

// Live while the server said so, counted down from the read on this page's own timer, which a device clock set wrong
// does not move. secondsLeft is null for an offer with no deadline; an older server sends none, and the deadline is
// then read against this device's clock.
function isLiveOffer(row, readAt) {
  if (row.state !== "offered") return false;
  if (row.secondsLeft === null) return true;
  if (typeof row.secondsLeft === "number") return performance.now() - readAt < row.secondsLeft * 1000;
  return !row.deadline || Date.parse(row.deadline) > Date.now();
}

const deadlineFormat = new Intl.DateTimeFormat(undefined, {
  year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
});

export default function ServiceOpeningOffers({ opening, onWritingChange, onAvailability }) {
  const { barnId, requestConfig, capture, locked } = useOperationalContext();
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
  const readAt = useRef(0);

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
      const { data } = await api.get(path, requestConfig);
      if (!accepts()) return;
      if (data?.id !== id || data.barn_id !== barnId || data.service !== service ||
          !Number.isInteger(data.places_free) || data.places_free < 0 ||
          !Number.isInteger(data.places_held) || data.places_held < 0 ||
          !Array.isArray(data.queue) || !Array.isArray(data.others)) {
        throw new Error("Unexpected opening detail");
      }
      readAt.current = performance.now();
      setDetail({
        open: data.status === "open", held: data.places_held, free: data.places_free,
        waiting: data.queue.map(row => contact(row, id, "waiting")),
        offers: data.others
          .filter(row => offerLabels.has(row.state))
          .map(row => ({
            ...contact(row, id, row.state), state: row.state,
            steps: row.state === "accepted_pending_steps" ? row.acceptance?.pending_steps : null,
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

  function answer(row) {
    if (answering?.id !== row.id) return;
    const { accepted } = answering;
    if (!isLiveOffer(row, readAt.current) || (accepted && !detail?.open)) {
      setAnswering(null);
      setMessage("Refresh offers to check whether this offer can still be answered.");
      return;
    }
    return record(row.id, "answer", { accepted }, accepted ? "accepted_pending_steps" : "declined");
  }

  function withdraw(row) {
    if (withdrawalId !== row.id) return;
    if (!isLiveOffer(row, readAt.current)) {
      setWithdrawalId(null);
      setMessage("Refresh offers to check whether this offer is still live.");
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
                        {row.steps.map(step => <li key={step}>{stepLabels.get(step) || "Another step"}</li>)}
                      </ul>
                    </>
                  )}
                  {canOffer && row.state === "expired" && !exception && (
                    <button type="button" className="btn-secondary" aria-label={`Offer again to ${row.name}`}
                      onClick={() => { setException({ id: row.id, name: row.name, reason: "", again: true }); setMessage(""); }}>
                      Offer again
                    </button>
                  )}
                  {isLiveOffer(row, readAt.current) && (
                    <div className="flex flex-wrap gap-2">
                      {answering?.id === row.id ? (
                        <>
                          <p>{answering.accepted
                            ? `Record that ${row.name} accepted this place?`
                            : `Record that ${row.name} declined this place? The place is released.`}</p>
                          <button type="button" className="btn-primary" onClick={() => answer(row)}>
                            {answering.accepted ? "Confirm Acceptance" : "Confirm Decline"}
                          </button>
                          <button type="button" className="btn-secondary" onClick={() => setAnswering(null)}>Cancel</button>
                        </>
                      ) : withdrawalId !== row.id && (
                        <>
                          {detail.open && (
                            <button type="button" className="btn-secondary" onClick={() => { setAnswering({ id: row.id, accepted: true }); setMessage(""); }}
                              aria-label={`Record acceptance for ${row.name}`}>Record acceptance</button>
                          )}
                          <button type="button" className="btn-secondary" onClick={() => { setAnswering({ id: row.id, accepted: false }); setMessage(""); }}
                            aria-label={`Record decline for ${row.name}`}>Record decline</button>
                        </>
                      )}
                      {answering?.id === row.id ? null : withdrawalId === row.id ? (
                        <>
                          <p>Withdraw the offer for {row.name} and return this contact to the waiting queue?</p>
                          <button type="button" className="btn-primary" onClick={() => withdraw(row)}>Confirm withdrawal</button>
                          <button type="button" className="btn-secondary" onClick={() => setWithdrawalId(null)}>Cancel</button>
                        </>
                      ) : (
                        <button type="button" className="btn-secondary" onClick={() => { setWithdrawalId(row.id); setAnswering(null); }}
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
                      onClick={() => { setException({ id: row.id, name: row.name, reason: "" }); setMessage(""); }}>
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
