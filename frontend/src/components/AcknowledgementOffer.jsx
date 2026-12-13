import React, { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { focusDropped, placeFocus, useMovedAway } from "../lib/answerFocus";

// FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts): barn management offers an adult's in-house acknowledgement
// in the app (core/acknowledgement_receipts.py pins its template's newest stored text), and the request then says in
// words where it stands. A minor's acknowledgement is a guardian's, which isn't built yet.
const WORDS = {
  offered: version => `Offered in the app (version ${version}). Waiting for them to accept or refuse it.`,
  accepted: version => `Accepted in the app (version ${version}). This isn't a legal signature.`,
  refused: version => `Refused in the app (version ${version}).`,
};
// Lead's review of #1950: an offer stands even when its bell notice couldn't be written; management is told so, and can
// tell the person again (POST .../acknowledgement-notice, which never tells twice).
const NOT_TOLD = "They haven't been told in the app yet: the notice couldn't be sent.";

export default function AcknowledgementOffer({ request, enabled, onOffered }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  // Telling again's own words: an offer's failure never stays beside the line that says it was offered (review 3).
  // `stays`: why nothing was sent (answered, or no longer offered), kept beside the line its own reload brings; any
  // other failure goes once the card no longer offers to tell them (review 4).
  const [tellError, setTellError] = useState(null);
  // Offering here replaces the button with the line saying where it stands: focus that went with the button moves there,
  // once, unless the person has gone on meanwhile (lib/answerFocus). If the reload never brings the offer in, nothing
  // waits to take focus later.
  const offeredHere = useRef(false);
  const statusLine = useRef(null);
  const container = useRef(null);
  const movedAway = useMovedAway(busy, container);
  const ack = request.acknowledgement;
  // Telling again here takes the button away once the reload says they were told: focus that went with it lands on
  // the line, once, unless the person has gone on meanwhile.
  const toldHere = useRef(false);
  const told = ack?.told !== false;   // answered, or no offer at all, reads as told: nothing is waiting to be told
  useEffect(() => {
    if (!toldHere.current || busy) return;
    toldHere.current = false;
    if (told && statusLine.current && !movedAway.current && focusDropped()) placeFocus(statusLine.current);
  }, [told, busy, movedAway]);
  useEffect(() => {
    if (!offeredHere.current) return;
    if (ack && statusLine.current) {
      offeredHere.current = false;
      if (!movedAway.current && focusDropped()) placeFocus(statusLine.current);
    } else if (!busy) {
      offeredHere.current = false;
    }
  }, [ack, busy, movedAway]);
  if (!enabled || request.workflow_kind !== "in_house_acknowledgement") return null;
  if (ack) {
    if (!WORDS[ack.state]) return null;
    const notTold = ack.state === "offered" && !told;
    // Not told is said in the line itself, so whoever focus takes there hears it (review 2).
    const line = (
      <p ref={statusLine} tabIndex={-1} role="status" className="mt-2 text-[12.5px] text-equine-ink focus:outline-none">
        {WORDS[ack.state](ack.version)}{notTold ? ` ${NOT_TOLD}` : ""}
      </p>
    );
    const alert = tellError && (notTold || tellError.stays)
      && <div role="alert" className="text-[12.5px] text-equine-clay">{tellError.message}</div>;
    if (!notTold) return alert ? <div className="space-y-1">{line}{alert}</div> : line;
    const tellAgain = async () => {
      if (busy) return;
      setBusy(true);
      setTellError(null);
      try {
        await api.post(`/document-signatures/requests/${encodeURIComponent(request.id)}/acknowledgement-notice`);
        toast.success("Told in the app");
        toldHere.current = true;
        await onOffered?.();
      } catch (err) {
        const detail = err?.response?.data?.detail;
        const stays = ["acknowledgement_already_decided", "acknowledgement_not_offered"].includes(detail?.code);
        setTellError({ message: detail && typeof detail.message === "string" ? detail.message : "They couldn't be told. Try again.", stays });
        // Answered, or no longer offered, meanwhile: read the list again, so it says where it stands. That takes this
        // button away, so focus that went with it moves to the line, and the words above stay (review 2).
        if (stays) {
          toldHere.current = true;
          await onOffered?.();
        }
      } finally {
        setBusy(false);
      }
    };
    return (
      <div ref={container} className="space-y-1">
        {line}
        {/* aria-disabled, not disabled, while it is sent: a disabled button would drop keyboard focus. */}
        <button type="button" onClick={tellAgain} aria-disabled={busy || undefined}
          aria-label={`${busy ? "Telling them in the app" : "Tell them in the app"}: ${request.display_name}`}
          className="btn-secondary text-[12px] py-2 px-4 min-h-11 aria-disabled:opacity-50">
          {busy ? "Telling them in the app…" : "Tell them in the app"}
        </button>
        {alert}
      </div>
    );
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
      // Offered already (elsewhere, or by an earlier try): read the list again, so it says so and the button goes, and
      // focus moves to that line as it does for an offer made here.
      if (detail?.code === "acknowledgement_already_offered") {
        offeredHere.current = true;
        await onOffered?.();
      }
    } finally {
      setBusy(false);
    }
  };
  return (
    <div ref={container} className="mt-2 space-y-1">
      <button type="button" onClick={offer} disabled={busy} aria-label={`Offer in the app: ${request.display_name}`}
        className="btn-secondary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">Offer in the app</button>
      {error && <div role="alert" className="text-[12.5px] text-equine-clay">{error}</div>}
    </div>
  );
}
