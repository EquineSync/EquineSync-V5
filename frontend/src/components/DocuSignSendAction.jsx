import React, { useEffect, useRef, useState } from "react";
import { Send } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";

// FF-30-R006: the manager's way to send a document request for signature. The route
// (routes/docusign_sending.py) is 404 while COMMS_FEATURES=docusign_send is off, and it decides
// the signers, the guardian check and sandbox or live; this only asks it and says what came back.
export const SENDABLE_MODES = ["sandbox", "live"];

// Guardian copies a send to each guardian left unsent (the list's counts; never who). Sending the request again sends
// only those (core/guardian_envelopes.fan_out); once a guardian signs or every copy ends it is no longer "sent".
export function copiesNotSent(request) {
  return request.status === "sent" ? Number(request.guardian_copies?.not_sent) || 0 : 0;
}

export function canSend(request, sendMode) {
  return Boolean(
    sendMode
      && SENDABLE_MODES.includes(sendMode.mode)
      && (request.status === "draft" || copiesNotSent(request) > 0)
      && request.workflow_kind === "provider_signature"
      && (sendMode.document_types || []).includes(request.document_type),
  );
}

// As the route decides (docusign_envelopes.is_minor): anything but a recorded adult goes to the guardians. The
// student's own record can also make it a minor; what the route actually did is read back from its answer.
const aboutAMinor = (request) => request.minor_status !== "adult";

const copies = (n) => `${n} guardian${n === 1 ? "'s copy" : "s' copies"}`;

function boardingPlan(offer) {
  return `Boarding runs from ${offer.effective_from} through ${offer.effective_through}, with no continuation. `
    + `${offer.subject_name || "The owner"} signs first. ${offer.countersigner_name || "The facility manager"} countersigns for the barn.`;
}

function confirmText(request) {
  const countersigns = (request.signer_roles || []).includes("facility_countersigner");
  const missing = copiesNotSent(request);
  if (missing > 0) {
    return `${copies(missing)} couldn't be sent last time. Sending again sends only the missing copies: a guardian `
      + "who already has one isn't sent another, and each guardian is checked again first."
      + (countersigns ? " You countersign each new copy first." : "");
  }
  if (request.boarding_offer) {
    const offer = request.boarding_offer;
    if (offer.recovery) {
      const earlier = offer.effective_from ? ` The earlier attempt used this plan. ${boardingPlan(offer)}` : "";
      const fresh = offer.fresh_offer
        ? ` If a new send is needed, eligibility is checked again for this plan. ${boardingPlan(offer.fresh_offer)}`
        : " New fixed-term sends are paused.";
      return "DocuSign will be checked for an earlier envelope. If found, that envelope is kept." + earlier + fresh;
    }
    return boardingPlan(offer);
  }
  if (!aboutAMinor(request)) {
    return "DocuSign emails the signer a copy of the stored agreement text to sign."
      + (countersigns ? " Once they've signed, DocuSign emails you to countersign for the barn." : "");
  }
  return "This agreement is about a minor (or a person whose age isn't on file), so DocuSign sends each verified "
    + "guardian their own copy and the minor doesn't sign. The first guardian to sign completes it, and the other "
    + "copies are cancelled."
    + (countersigns ? " You countersign each guardian's copy first: DocuSign emails you one copy per guardian, and "
      + "each guardian is emailed once you've signed theirs." : "");
}

function refusalText(err, request) {
  const detail = err?.response?.data?.detail;
  // The guardian check found the guardians, links or consents changed since the request was made (its state token).
  // Refreshing doesn't change that, whatever the guard's own words say.
  if (detail?.code === "AUTHORIZATION_CHANGED_RETRY") {
    return copiesNotSent(request) > 0
      ? "The guardians' details have changed since this agreement was sent, so its missing copies can't be sent from this "
        + "request. A new request goes to every verified guardian, so those who already received a copy get it again."
      : "The guardians' details have changed since this request was made, so it can't be sent. Create a new request.";
  }
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return "Could not send this agreement. Refresh to see whether it went before trying again.";
}

function needsBoardingRefresh(err, request) {
  if (!request.boarding_offer) return false;
  const code = err?.response?.data?.detail?.code;
  if (request.boarding_offer.recovery) return true;
  if (["already_sent", "send_in_progress", "send_superseded", "docusign_outcome_unknown"].includes(code)) return true;
  // The same sign-in error can occur before a new send or while checking an
  // earlier attempt. Only a fresh list can tell the panel which choices remain.
  return !err?.response || err.response.status === 408 || (err.response.status >= 500 && code !== "docusign_rejected");
}

const guardians = (n) => `${n} guardian${n === 1 ? "" : "s"}`;

// What happened, from the route's answer. The list then keeps any copies not sent beside the request.
function outcome(data, testMode) {
  const sent = data?.docusign_send || {};
  if (sent.state === "sent_to_guardians") {
    const got = Number(sent.guardian_copies_sent) || 0;
    const missed = Number(sent.guardian_copies_not_sent) || 0;
    return `Sent${testMode ? " in test mode" : ""} to ${guardians(got)}`
      + (missed > 0 ? `; ${copies(missed)} couldn't be sent` : "");
  }
  return testMode ? "Sent in test mode, to the test inbox" : "Sent for signature";
}

export default function DocuSignSendAction({ request, mode, onSent, onUnconfirmed, listsCurrent = true, listVersion = 0 }) {
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  // Sent: nothing more to offer here until the list has been loaded again since (the version the send finished at),
  // so a stale row never offers it twice, and copies still missing can be sent once fresh counts are in.
  const [sentAt, setSentAt] = useState(null);
  const versionNow = useRef(listVersion);
  versionNow.current = listVersion;
  const openButton = useRef(null);
  const panel = useRef(null);
  const cancelled = useRef(false);
  const testMode = mode === "sandbox";
  const choicesUnavailable = Boolean(request.boarding_offer) && !listsCurrent;
  const name = request.display_name || "this agreement";
  const label = copiesNotSent(request) > 0 ? "Send the remaining copies" : "Send for signature";

  useEffect(() => {
    if (confirming) panel.current?.focus();
    else if (cancelled.current) openButton.current?.focus();
  }, [confirming]);

  const open = () => { setError(null); cancelled.current = false; setConfirming(true); };
  const cancel = () => { setError(null); cancelled.current = true; setConfirming(false); };

  const send = async () => {
    setSending(true);
    setError(null);
    try {
      const { data } = await api.post(`/document-signatures/requests/${encodeURIComponent(request.id)}/docusign-send`, {});
      toast.success(outcome(data, testMode));
      setSentAt(versionNow.current);
      setConfirming(false);
      if (onSent) onSent(request.id);
    } catch (err) {
      setError(refusalText(err, request));
      if (needsBoardingRefresh(err, request)) {
        setConfirming(false);
        onUnconfirmed();
      }
    } finally {
      setSending(false);
    }
  };

  if (sentAt !== null && sentAt === listVersion) return null;

  return (
    <div className="mt-3" data-testid={`docusign-send-${request.id}`}>
      {!confirming ? (
        <button type="button" ref={openButton} onClick={open} disabled={sending || choicesUnavailable} aria-label={`${label}: ${name}`}
          className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
          <Send className="w-4 h-4" aria-hidden="true" /> {label}
        </button>
      ) : (
        <div ref={panel} tabIndex={-1} role="group" aria-label={`${label}: ${name}`}
          className="rounded-lg border border-equine-hairline bg-white/70 p-3 space-y-2 focus:outline-none">
          <div className="text-[13px] text-equine-ink">{confirmText(request)}</div>
          {testMode && (
            <div className="text-[12.5px] text-equine-inkMuted">
              Test mode: DocuSign's emails go to the test inbox, not to the people named.
              {aboutAMinor(request) && " The guardians are still told in EquineSync that it was sent."}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={send} disabled={sending || choicesUnavailable}
              className="btn-primary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">
              {sending ? "Sending…" : "Send now"}
            </button>
            <button type="button" onClick={cancel} disabled={sending}
              className="btn-secondary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">
              Cancel
            </button>
          </div>
        </div>
      )}
      {error && <div role="alert" className="mt-2 text-[12.5px] text-equine-clay">{error}</div>}
    </div>
  );
}
