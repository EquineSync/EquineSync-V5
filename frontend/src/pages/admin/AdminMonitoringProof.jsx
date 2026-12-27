import React, { useMemo, useState } from "react";
import { captureWebMonitoringProof, sentryEnabled, sentryProofEnabled } from "../../monitoring";
import { useAuth } from "../../context/AuthContext";
import SmsProofCard from "../../components/SmsProofCard";
import PushProofCard from "../../components/PushProofCard";

// FF-01-R008 clause 3: the SMS and push proofs are platform tools, so they sit here under the Admin Portal's own
// header, not in a barn's Settings. They keep the roles their routes allow (notifications.py sms_proof_send and
// send_push_proof_to_self), and inside the portal a proof refused for step-up gets the portal's step-up dialog.
const PROOF_SENDERS = ["super_admin", "platform_admin"];

const proofFromLocation = () => {
  try {
    return new URLSearchParams(window.location.search).get("proof") || "";
  } catch {
    return "";
  }
};

export default function AdminMonitoringProof() {
  const { user } = useAuth();
  const [result, setResult] = useState(null);
  const proofHash = useMemo(() => proofFromLocation(), []);
  const canSend = sentryEnabled && sentryProofEnabled && proofHash.length > 0;

  const sendProof = () => {
    const next = captureWebMonitoringProof({ proofHash, triggeredBy: "platform-admin-proof-route" });
    setResult(next);
  };

  return (
    <div className="max-w-3xl mx-auto" data-testid="admin-monitoring-proof-page">
      <div className="mb-6">
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
          Admin Portal · Monitoring
        </div>
        <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">
          Monitoring Proof
        </h1>
      </div>

      <section className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-5 space-y-4">
        <dl className="grid gap-3 text-[14px] text-equinesync-graphite/75">
          <div className="flex items-center justify-between gap-4">
            <dt>Sentry SDK</dt>
            <dd data-testid="monitoring-proof-sentry-enabled">{sentryEnabled ? "enabled" : "disabled"}</dd>
          </div>
          <div className="flex items-center justify-between gap-4">
            <dt>Proof gate</dt>
            <dd data-testid="monitoring-proof-gate">{sentryProofEnabled ? "enabled" : "disabled"}</dd>
          </div>
          <div className="flex items-center justify-between gap-4">
            <dt>Proof hash</dt>
            <dd className="font-mono text-[14px]" data-testid="monitoring-proof-hash">
              {proofHash || "missing"}
            </dd>
          </div>
        </dl>

        <button
          type="button"
          disabled={!canSend}
          onClick={sendProof}
          data-testid="monitoring-proof-send"
          className="inline-flex items-center px-4 py-2 rounded-lg bg-equinesync-action text-equinesync-onAction text-[14px] disabled:opacity-45 disabled:cursor-not-allowed"
        >
          Send Proof Event
        </button>

        {result && (
          <div
            className="rounded-lg border border-equinesync-graphite/10 bg-equinesync-frost p-3 text-[14px] text-equinesync-graphite/75"
            data-testid="monitoring-proof-result"
          >
            {result.sent ? `sent proof_hash=${result.proofHash}` : `not sent: ${result.reason}`}
          </div>
        )}
      </section>

      {PROOF_SENDERS.includes(user?.platform_role) && (
        <div className="mt-6 space-y-6" data-testid="admin-phone-proofs">
          <SmsProofCard />
          <PushProofCard />
        </div>
      )}
    </div>
  );
}
