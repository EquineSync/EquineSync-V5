import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// Stripe Connect status for the three payout surfaces, one panel:
//   provider  GET /service-provider/connect/status, POST .../onboarding-link
//   trainer   GET /trainer/connect/status,          POST .../onboarding-link
//   barn      GET /billing/connect/status,          POST .../onboarding-link
// Provider and trainer statuses carry the KYC-1 payout_eligibility view
// (status, reasons, deadline, next action); the barn status is the legacy
// four-value status only. The onboarding link is minted by the backend and
// opened in place; nothing here talks to Stripe directly.

const SURFACES = {
  provider: {
    status: "/service-provider/connect/status",
    onboarding: "/service-provider/connect/onboarding-link",
    title: "Payouts",
    body: "Owners pay your invoices through Stripe Checkout; Stripe pays out to your Connected Account.",
  },
  trainer: {
    status: "/trainer/connect/status",
    onboarding: "/trainer/connect/onboarding-link",
    title: "Payouts",
    body: "Clients pay for your packages through Stripe Checkout; Stripe pays out to your Connected Account.",
  },
  barn: {
    status: "/billing/connect/status",
    onboarding: "/billing/connect/onboarding-link",
    title: "Barn payouts",
    body: "Owners pay barn invoices through Stripe Checkout; Stripe pays out to the barn's Connected Account.",
  },
};

const TONE = {
  eligible: "success", active: "success",
  onboarding: "warning", pending: "warning", pending_verification: "warning", restricted: "warning",
  admin_hold: "critical", disabled: "critical",
  not_started: "neutral",
};

const NEXT_ACTION_LABEL = {
  start_onboarding: "Start onboarding",
  finish_onboarding: "Finish onboarding",
  complete_verification: "Complete verification",
  attest_authorized_representative: "Attest as the Authorized Representative",
  contact_support: "Contact support",
  none: null,
};

const labelFor = (value) => String(value || "").replace(/_/g, " ");

export default function ConnectStatusPanel({ surface, testid = "connect-status-panel", className = "" }) {
  const config = SURFACES[surface] || SURFACES.provider;
  const [data, setData] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    return api.get(config.status)
      .then((r) => { setData(r.data); setHidden(false); })
      .catch((e) => {
        if (e?.response?.status === 403 || e?.response?.status === 404) setHidden(true);
        else toast.error(e?.response?.data?.detail || "Could not load payout status.");
      });
  }, [config.status]);

  useEffect(() => { load(); }, [load]);

  if (hidden || !data) return null;

  const eligibility = data.payout_eligibility || null;
  const status = eligibility?.status || data.status || "not_started";
  const nextAction = eligibility?.next_action ?? (data.stripe_connect_account_id ? "none" : "start_onboarding");
  const linkAvailable = eligibility ? eligibility.onboarding_link_available !== false : true;
  const actionLabel = NEXT_ACTION_LABEL[nextAction];
  const canOpenLink = Boolean(actionLabel) && linkAvailable && nextAction !== "contact_support"
    && nextAction !== "attest_authorized_representative";

  const openOnboarding = async () => {
    setBusy(true);
    try {
      const r = await api.post(config.onboarding, {});
      const url = r.data?.url;
      if (!url) { toast.error("No onboarding link was returned."); return; }
      window.location.assign(url);
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not start onboarding.");
    } finally {
      setBusy(false);
    }
  };

  const dueCount = (eligibility?.currently_due?.length || 0) + (eligibility?.past_due?.length || 0);

  return (
    <Card hover={false} className={`mb-10 ${className}`} data-testid={testid} data-connect-status={status}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="min-w-0">
          <div className="label-eyebrow mb-1">{config.title}</div>
          <div className="text-[13px] text-equine-inkMuted">{config.body}</div>
          {eligibility?.reasons?.length > 0 && (
            <div className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`${testid}-reasons`}>
              Outstanding: {eligibility.reasons.map(labelFor).join(", ")}
              {dueCount > 0 ? ` (${dueCount} item${dueCount === 1 ? "" : "s"} requested by Stripe)` : ""}
              {eligibility.current_deadline ? ` · deadline ${eligibility.current_deadline}` : ""}
            </div>
          )}
          {status === "admin_hold" && (
            <div className="text-[12.5px] text-equine-clay mt-2">Payments to this account are on hold by EquineSync; contact support.</div>
          )}
          {data.payouts?.last && (
            <div className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`${testid}-last-payout`}>
              Last payout: {(data.payouts.last.amount_cents / 100).toFixed(2)} {(data.payouts.last.currency || "").toUpperCase()} · {data.payouts.last.status}
              {data.payouts.last.arrival_date ? ` · arrives ${data.payouts.last.arrival_date.slice(0, 10)}` : ""}
              {data.payouts.last.failure_code ? ` · ${data.payouts.last.failure_code}` : ""}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={TONE[status] || "neutral"} testid={`${testid}-pill`}>{labelFor(status)}</StatusPill>
          {canOpenLink && (
            <button type="button" onClick={openOnboarding} disabled={busy} className="btn-primary text-[12px] disabled:opacity-50" data-testid={`${testid}-onboard`}>
              {busy ? "Opening…" : actionLabel}
            </button>
          )}
          {!canOpenLink && actionLabel && (
            <span className="text-[12px] text-equine-inkMuted">{actionLabel}</span>
          )}
        </div>
      </div>
    </Card>
  );
}
