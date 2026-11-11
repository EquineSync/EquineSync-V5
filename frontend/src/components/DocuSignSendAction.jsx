import React, { useState } from "react";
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

function refusalText(err) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return "Could not send this agreement. Refresh to see whether it went before trying again.";
}

export default function DocuSignSendAction({ request, mode, onSent }) {
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const testMode = mode === "sandbox";
  const roles = request.signer_roles || [];
  const countersigns = roles.includes("facility_countersigner");
  const toGuardians = roles.includes("guardian");

  const send = async () => {
    setSending(true);
    setError(null);
    try {
      await api.post(`/document-signatures/requests/${encodeURIComponent(request.id)}/docusign-send`, {});
      toast.success(testMode ? "Sent in test mode, to the test inbox" : "Sent for signature");
      setConfirming(false);
      if (onSent) onSent();
    } catch (err) {
      setError(refusalText(err));
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="mt-3" data-testid={`docusign-send-${request.id}`}>
      {!confirming ? (
        <button type="button" onClick={() => { setError(null); setConfirming(true); }}
          className="btn-secondary text-[12px] py-2 px-4 min-h-11 inline-flex items-center gap-2">
          <Send className="w-4 h-4" /> Send for signature
        </button>
      ) : (
        <div className="rounded-lg border border-equine-hairline bg-white/70 p-3 space-y-2">
          <div className="text-[13px] text-equine-ink">
            {toGuardians
              ? "DocuSign emails each verified guardian their own copy to sign. The first signature completes it."
              : "DocuSign emails the signer a copy of the stored agreement text to sign."}
            {countersigns && " You countersign for the barn."}
          </div>
          {testMode && (
            <div className="text-[12.5px] text-equine-inkMuted">
              Test mode: every copy goes to the test inbox, not to the people named.
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={send} disabled={sending}
              className="btn-primary text-[12px] py-2 px-4 min-h-11 disabled:opacity-50">
              {sending ? "Sending…" : "Send now"}
            </button>
            <button type="button" onClick={() => setConfirming(false)} disabled={sending}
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
