import React, { useCallback, useEffect, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";

function contact(row, openingId, state) {
  if (!row?.id || row.opening_id !== openingId || row.state !== state || typeof row.contact_name !== "string") {
    throw new Error("Unexpected offer contact");
  }
  return { id: row.id, name: row.contact_name };
}

export default function ServiceOpeningOffers({ opening, onWritingChange, onAvailability }) {
  const { barnId, requestConfig, capture, locked } = useOperationalContext();
  const { id, service, label } = opening;
  const path = "/service-openings/" + encodeURIComponent(id);
  const [detail, setDetail] = useState(null);
  const [phase, setPhase] = useState("loading");
  const [message, setMessage] = useState("");
  const writing = useRef(false);
  const generation = useRef(0);

  const load = useCallback(async () => {
    const current = capture();
    if (!current() || writing.current) return;
    const attempt = ++generation.current;
    const accepts = () => current() && generation.current === attempt;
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
        offered: data.others.filter(row => row.state === "offered").map(row => contact(row, id, "offered")),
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
    writing.current = true;
    onWritingChange(true);
    setPhase("saving");
    setDetail(null);
    onAvailability(id, null);
    try {
      const { data } = await api.post(path + "/interests/" + encodeURIComponent(next.id) + "/offer", {}, requestConfig);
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
          {detail.offered.length > 0 && (
            <ul>{detail.offered.map(row => <li key={row.id}>{row.name} · Offered</li>)}</ul>
          )}
          {!detail.next && <p>No waiting inquiries.</p>}
          {next && <button type="button" className="btn-primary" onClick={offer}>Offer place to {next.name}</button>}
        </>
      )}
      <button type="button" className="btn-secondary" disabled={phase === "loading" || phase === "saving"} onClick={load}>
        Refresh offers
      </button>
    </section>
  );
}
