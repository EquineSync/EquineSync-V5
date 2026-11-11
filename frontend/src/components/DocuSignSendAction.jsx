import React, { useEffect, useRef, useState } from "react";
import { Send } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";

// FF-30-R006: the manager's way to send a document request for signature. The route
// (routes/docusign_sending.py) is 404 while COMMS_FEATURES=docusign_send is off, and it decides
// the signers, the guardian check and sandbox or live; this only asks it and says what came back.
export const SENDABLE_MODES = ["sandbox", "live"];

export function canSend(request, sendMode) {
  return Boolean(
    sendMode
      && SENDABLE_MODES.includes(sendMode.mode)
      && request.status === "draft"
      && request.workflow_kind === "provider_signature"
      && (sendMode.document_types || []).includes(request.document_type),
  );
}

// As the route decides (docusign_envelopes.is_minor): anything but a recorded adult goes to the guardians. The
// student's own record can also make it a minor; what the route actually did is read back from its answer.
const aboutAMinor = (request) => request.minor_status !== "adult";

function confirmText(request) {
  const countersigns = (request.signer_roles || []).includes("facility_countersigner");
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

function refusalText(err) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return "Could not send this agreement. Refresh to see whether it went before trying again.";
}

const guardians = (n) => `${n} guardian${n === 1 ? "" : "s"}`;

// What happened, from the route's answer, and a note to keep beside the request when not every guardian got a copy.
function outcome(data, testMode) {
  const sent = data?.docusign_send || {};
  if (sent.state === "sent_to_guardians") {
    const got = Number(sent.guardian_copies_sent) || 0;
    const missed = Number(sent.guardian_copies_not_sent) || 0;
    return {
      message: `Sent${testMode ? " in test mode" : ""} to ${guardians(got)}`,
      note: missed > 0
        ? `Sent to ${guardians(got)}. ${missed === 1 ? "1 guardian's copy" : `${missed} guardians' copies`} couldn't be `
          + `sent, so ${missed === 1 ? "that guardian hasn't" : "those guardians haven't"} been sent this agreement.`
        : null,
    };
  }
  return { message: testMode ? "Sent in test mode, to the test inbox" : "Sent for signature", note: null };
}

export default function DocuSignSendAction({ request, mode, onSent }) {
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  // Sent: nothing more to offer here, even before (or if never) the reloaded list shows the request as sent.
  const [sent, setSent] = useState(false);
  const openButton = useRef(null);
  const panel = useRef(null);
  const cancelled = useRef(false);
  const testMode = mode === "sandbox";
  const name = request.display_name || "this agreement";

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
      const result = outcome(data, testMode);
      toast.success(result.message);
      setSent(true);
      setConfirming(false);
      if (onSent) onSent(request.id, result.note);
    } catch (err) {
      setError(refusalText(err));
    } finally {
      setSending(false);
    }
  };

  if (sent) return null;

  return (
    <div className="mt-3" data-testid={`docusign-send-${request.id}`}>
      {!confirming ? (
        <button type="button" ref={openButton} onClick={open} aria-label={`Send for signature: ${name}`}
          className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
          <Send className="w-4 h-4" aria-hidden="true" /> Send for signature
        </button>
      ) : (
        <div ref={panel} tabIndex={-1} role="group" aria-label={`Send for signature: ${name}`}
          className="rounded-lg border border-equine-hairline bg-white/70 p-3 space-y-2 focus:outline-none">
          <div className="text-[13px] text-equine-ink">{confirmText(request)}</div>
          {testMode && (
            <div className="text-[12.5px] text-equine-inkMuted">
              Test mode: DocuSign's emails go to the test inbox, not to the people named.
              {aboutAMinor(request) && " The guardians are still told in EquineSync that it was sent."}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={send} disabled={sending}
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
