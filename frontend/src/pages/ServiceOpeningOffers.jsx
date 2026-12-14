import React, { useCallback, useEffect, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";

function contact(row, openingId, state) {
  if (!row?.id || row.opening_id !== openingId || row.state !== state || typeof row.contact_name !== "string") {
    throw new Error("Unexpected offer contact");
  }
  return { id: row.id, name: row.contact_name };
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
  const [deadline, setDeadline] = useState("");
  const deadlineInput = useRef(null);
  const writing = useRef(false);
  const generation = useRef(0);

  const load = useCallback(async () => {
    const current = capture();
    if (!current() || writing.current) return;
    const attempt = ++generation.current;
    const accepts = () => current() && generation.current === attempt;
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
      setDetail({
        open: data.status === "open", held: data.places_held, free: data.places_free,
        next: data.queue.length ? contact(data.queue[0], id, "waiting") : null,
        offers: data.others
          .filter(row => row.state === "offered" || row.state === "expired")
          .map(row => ({
            ...contact(row, id, row.state), state: row.state,
            deadline: row.offer?.deadline ? new Date(row.offer.deadline).toISOString() : null,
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

  const next = detail?.open && detail.free > 0 ? detail.next : null;
  async function offer() {
    const current = capture();
    if (!current() || phase !== "ready" || !next || writing.current) return;
    const body = {};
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
    setMessage("");
    writing.current = true;
    onWritingChange(true);
    setPhase("saving");
    setDetail(null);
    onAvailability(id, null);
    try {
      const { data } = await api.post(path + "/interests/" + encodeURIComponent(next.id) + "/offer", body, requestConfig);
      if (!current()) return;
      if (data?.id !== next.id || data.opening_id !== id || data.state !== "offered") {
        throw new Error("Unconfirmed offer");
      }
      setPhase("recorded");
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      setPhase("error");
      if ([401, 403, 404].includes(status)) setMessage("This opening is unavailable.");
      else if ([409, 422].includes(status)) setMessage("The offer was declined. Refresh offers to check the queue and availability.");
      else setMessage("We could not confirm the offer. Refresh offers before trying again.");
    } finally {
      writing.current = false;
      if (current()) onWritingChange(false);
    }
  }

  if (locked) return <p role="alert">This opening is unavailable.</p>;
  return (
    <section aria-label={"Offers for " + label} className="mt-4 grid gap-3 border-t border-equine-hairline pt-4">
      <h3 className="font-serif text-lg text-equine-ink">Place offers</h3>
      {phase === "loading" && <p role="status">Loading offers…</p>}
      {phase === "saving" && <p role="status">Recording offer…</p>}
      {phase === "recorded" && <p role="status">Offer recorded.</p>}
      {message && <p role="alert">{message}</p>}
      {detail && (
        <>
          <p>Places held: {detail.held}</p>
          <p>Places free: {detail.free}</p>
          {detail.offers.length > 0 && (
            <ul className="space-y-2">
              {detail.offers.map(row => (
                <li key={row.id}>
                  <span>{row.name} · {row.state === "expired" ? "Expired" : "Offered"}</span>
                  <div className="text-sm text-equine-inkMuted">
                    {row.deadline
                      ? <>Deadline <time dateTime={row.deadline}>{deadlineFormat.format(new Date(row.deadline))}</time></>
                      : "No deadline"}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {!detail.next && <p>No waiting inquiries.</p>}
          {next && (
            <>
              <label className="grid gap-1">
                Offer deadline (optional, {deadlineFormat.resolvedOptions().timeZone})
                <input ref={deadlineInput} type="datetime-local" className="rounded border border-equine-hairline p-2"
                  value={deadline} onChange={event => { setDeadline(event.target.value); setMessage(""); }} />
              </label>
              <button type="button" className="btn-primary" onClick={offer}>Offer place to {next.name}</button>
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
