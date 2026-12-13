import React, { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";

// FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts): barn management offers an adult's in-house acknowledgement
// in the app (core/acknowledgement_receipts.py pins its template's newest stored text), and the request then says in
// words where it stands. A minor's acknowledgement is a guardian's, which isn't built yet.
const WORDS = {
  offered: version => `Offered in the app (version ${version}). Waiting for them to accept or refuse it.`,
  accepted: version => `Accepted in the app (version ${version}). This isn't a legal signature.`,
  refused: version => `Refused in the app (version ${version}).`,
};

export default function AcknowledgementOffer({ request, enabled, onOffered }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // Offering here replaces the button with the line saying where it stands: focus that went with the button moves there.
  const offeredHere = useRef(false);
  const statusLine = useRef(null);
  const ack = request.acknowledgement;
  useEffect(() => {
    if (!offeredHere.current || !statusLine.current) return;
    offeredHere.current = false;
    if (!document.activeElement || document.activeElement === document.body) statusLine.current.focus();
  }, [ack?.state]);
  if (!enabled || request.workflow_kind !== "in_house_acknowledgement") return null;
  if (ack) {
    return WORDS[ack.state] ? (
      <p ref={statusLine} tabIndex={-1} role="status" className="mt-2 text-[12.5px] text-equine-ink focus:outline-none">
        {WORDS[ack.state](ack.version)}
      </p>
    ) : null;
  }
  if (!request.subject_user_id) {
    return (
      <p className="mt-2 text-[12.5px] text-equine-ink">
        The person this is about needs an EquineSync account to answer it in the app.
      </p>
    );
  }
  if (request.minor_status !== "adult") {
    return (
      <p className="mt-2 text-[12.5px] text-equine-ink">
        A minor's acknowledgement is given by a guardian, which can't be offered in the app yet.
      </p>
    );
  }
  const offer = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`/document-signatures/requests/${encodeURIComponent(request.id)}/acknowledgement-offer`);
      toast.success("Offered in the app");
      offeredHere.current = true;
      await onOffered?.();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(detail && typeof detail.message === "string" ? detail.message : "It couldn't be offered. Try again.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-2 space-y-1">
      <button type="button" onClick={offer} disabled={busy} aria-label={`Offer in the app: ${request.display_name}`}
        className="btn-secondary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">Offer in the app</button>
      {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
    </div>
  );
}
