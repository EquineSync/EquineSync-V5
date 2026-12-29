// A7 (12 Oct 2026): the founder's on-device push proof, on the Admin Portal's Monitoring Proof page since FF-01-R008. The
// route (POST /notifications/push-proof/send-me) sends the generic proof
// notification to the caller's own most recently registered device and
// records only a token hash; so does this card. A device registers when the
// native shell signs in, so the card says so when no token exists yet.
// FF-01-R010 item 6: each send intent carries a request id. A retry after an
// unknown outcome (no answer, a 5xx, "already being sent") reuses it, so the
// server replays the earlier result instead of buzzing the phone twice; a new
// id starts only after a success or a definite refusal.
import React, { useRef, useState } from "react";
import { BellRing } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const newRequestId = () => (globalThis.crypto?.randomUUID?.() || `pp-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`);

// backend/notifications.py PUSH_PROOF_UNKNOWN_DETAIL
const UNKNOWN_OUTCOME_DETAIL = "The earlier proof notification may already have reached your phone. Press Send again to send a new one.";

export default function PushProofCard() {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const requestId = useRef(null);

  const send = async () => {
    setBusy(true);
    if (!requestId.current) requestId.current = newRequestId();
    try {
      const r = await api.post("/notifications/push-proof/send-me", { request_id: requestId.current });
      requestId.current = null;
      setResult(r.data);
      toast.success("Proof notification sent to your most recently signed-in phone.");
    } catch (err) {
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      // Nothing was sent on these, so the next click is a new intent. On the
      // server's "may already have reached your phone" answer the earlier send's
      // outcome is unknown and stays so: pressing again is a deliberate new send.
      // A 503 counts only when it is the server's own "push not configured" (an edge
      // 503 during a restart could follow a delivery).
      const refused = [400, 401, 403, 404, 422].includes(status) || (status === 503 && detail === "fcm_not_configured");
      if (refused || detail === UNKNOWN_OUTCOME_DETAIL) requestId.current = null;
      if (status === 404) {
        toast.error("No phone is registered yet. Sign in on the EquineSync app on your phone first, then try again.");
      } else {
        toast.error(typeof detail === "string" ? detail : "Could not send the proof notification");
      }
      setResult(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card hover={false} data-testid="push-proof-card">
      <div className="label-eyebrow mb-1">Platform</div>
      <h3 className="font-display text-2xl text-equine-ink flex items-center gap-2 mb-2">
        <BellRing className="w-5 h-5 text-equine-lilac" /> Push Proof
      </h3>
      <p className="text-sm text-equine-inkMuted/80 mb-4">
        Sends the generic proof notification through Firebase Cloud Messaging to the phone that most recently signed in to the EquineSync app with this account. The app keeps a hash of the device token, never the token. Refused while push is not configured.
      </p>
      <button type="button" className="btn-primary whitespace-nowrap disabled:opacity-50" disabled={busy} onClick={send} data-testid="push-proof-send">
        Send Proof Notification
      </button>
      {result && (
        <div className="mt-3 text-sm text-equine-inkMuted/80 flex flex-wrap items-center gap-2" data-testid="push-proof-result">
          <StatusPill tone="success">{result.provider || "sent"}</StatusPill>
          <span>device hash <code className="text-equine-ink">{String(result.token_hash || "").slice(0, 12)}…</code></span>
        </div>
      )}
    </Card>
  );
}
