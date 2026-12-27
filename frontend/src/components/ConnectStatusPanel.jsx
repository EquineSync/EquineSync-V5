import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";
import { Card, StatusPill } from "./Primitives";
import SignInAgain from "./SignInAgain";

// Stripe Connect status for the three payout surfaces, one panel:
//   provider  GET /service-provider/connect/status, POST .../onboarding-link
//   trainer   GET /trainer/connect/status,          POST .../onboarding-link
//   barn      GET /billing/connect/status,          POST .../onboarding-link
// Provider and trainer statuses carry the KYC-1 payout_eligibility view
// (status, reasons, deadline, next action); the barn status is the legacy
// four-value status only. The onboarding link is minted by the backend and
// opened in place; nothing here talks to Stripe directly.
// FF-01-R006 (R006-1c-5): the panel on the cards' rules (the lead, 23 and 24 Nov 2026), on every surface that shows it
// (the lead's reach ruling, 29 Nov 2026: "every surface that renders them gets the same states"): a 403 or 404 hides
// the panel, as before; a 401 clears it and says to sign in again, with no Try again; any other failed read is said in
// place, with Try again, never only a toast. The panel reads once, when it is shown: the onboarding link leaves the
// page, and the return from it loads the page again. So no read follows an ended sign-in here. The link's own 401 is
// the sign-in line at once; its 403 or 404 removes the status at once and reads again, and what shows is what that
// read says.
// FF-33-R004 PR 2 (Q9 on #1670; FINANCE_FEATURES=payee_continuity): when the read carries `words`, the panel shows
// them in place of the raw state key and Stripe's field names: the label on the badge, then one sentence (Stripe's next
// step, or the hold) and, where it applies, one line about taking payments. Without `words` it is as before.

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
  start_onboarding: "Start Onboarding",
  finish_onboarding: "Finish Onboarding",
  complete_verification: "Complete Verification",
  attest_authorized_representative: "Attest as the Authorized Representative",
  contact_support: "Contact Support",
  none: null,
};

const labelFor = (value) => String(value || "").replace(/_/g, " ");

export default function ConnectStatusPanel({ surface, testid = "connect-status-panel", className = "" }) {
  const config = SURFACES[surface] || SURFACES.provider;
  const [data, setData] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);
  // Why the newest read did not answer: "signedOut" (401) or "failed" (anything but a refusal); null once it answers.
  const [problem, setProblem] = useState(null);
  const [retrying, setRetrying] = useState(false);

  const load = useCallback(() => {
    return api.get(config.status)
      .then((r) => { setData(r.data); setHidden(false); setProblem(null); })
      .catch((e) => {
        if (e?.response?.status === 403 || e?.response?.status === 404) setHidden(true);
        else if (readFailure(e) === "signedOut") { setData(null); setProblem("signedOut"); }
        else setProblem("failed");
      });
  }, [config.status]);
  const retry = () => { setRetrying(true); load().finally(() => setRetrying(false)); };

  useEffect(() => { load(); }, [load]);

  if (hidden) return null;
  if (!data && problem) {
    return (
      <Card hover={false} className={`mb-10 ${className}`} data-testid={testid}>
        <div className="label-eyebrow mb-1">{config.title}</div>
        {problem === "signedOut" ? <SignInAgain testid={testid} /> : (
          <div role="alert" className="text-equine-clay text-sm py-2 flex items-center gap-3 flex-wrap" data-testid={`${testid}-read-failed`}>
            <span>Could not load payout status.</span>
            <button type="button" className="btn-secondary min-h-[44px]" onClick={retry} disabled={retrying} aria-busy={retrying || undefined}>
              {retrying ? "Trying Again…" : "Try Again"}
            </button>
          </div>
        )}
      </Card>
    );
  }
  if (!data) return null;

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
      const kind = readFailure(err);
      // The link's own answer feeds the read: a 401 is the sign-in line at once, never also a toast; a 403 or 404
      // removes the status at once and reads again. Anything else is the toast alone, as before.
      if (kind === "signedOut") { setData(null); setProblem("signedOut"); return; }
      toast.error(err?.response?.data?.detail || "Could not start onboarding.");
      if (kind === "refused") { setData(null); load(); }
    } finally {
      setBusy(false);
    }
  };

  const dueCount = (eligibility?.currently_due?.length || 0) + (eligibility?.past_due?.length || 0);
  const words = eligibility?.words || null;

  return (
    <Card hover={false} className={`mb-10 ${className}`} data-testid={testid} data-connect-status={status}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="min-w-0">
          <div className="label-eyebrow mb-1">{config.title}</div>
          <div className="text-sm text-equine-inkMuted">{config.body}</div>
          {words ? (
            <>
              <div className={`text-sm mt-2 ${status === "admin_hold" ? "text-equine-clay" : "text-equine-inkMuted"}`} data-testid={`${testid}-words`}>
                {words.sentence}
              </div>
              {words.payments && (
                <div className="text-sm text-equine-inkMuted mt-2" data-testid={`${testid}-payments`}>{words.payments}</div>
              )}
            </>
          ) : (
            <>
              {eligibility?.reasons?.length > 0 && (
                <div className="text-sm text-equine-inkMuted mt-2" data-testid={`${testid}-reasons`}>
                  Outstanding: {eligibility.reasons.map(labelFor).join(", ")}
                  {dueCount > 0 ? ` (${dueCount} item${dueCount === 1 ? "" : "s"} requested by Stripe)` : ""}
                  {eligibility.current_deadline ? ` · deadline ${eligibility.current_deadline}` : ""}
                </div>
              )}
              {status === "admin_hold" && (
                <div className="text-sm text-equine-clay mt-2">Payments to this account are on hold by EquineSync; contact support.</div>
              )}
            </>
          )}
          {data.payouts?.last && (
            <div className="text-sm text-equine-inkMuted mt-2" data-testid={`${testid}-last-payout`}>
              Last payout: {(data.payouts.last.amount_cents / 100).toFixed(2)} {(data.payouts.last.currency || "").toUpperCase()} · {data.payouts.last.status}
              {data.payouts.last.arrival_date ? ` · arrives ${data.payouts.last.arrival_date.slice(0, 10)}` : ""}
              {data.payouts.last.failure_code ? ` · ${data.payouts.last.failure_code}` : ""}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={TONE[status] || "neutral"} testid={`${testid}-pill`}>{words?.label || labelFor(status)}</StatusPill>
          {canOpenLink && (
            <button type="button" onClick={openOnboarding} disabled={busy} className="btn-primary text-sm disabled:opacity-50" data-testid={`${testid}-onboard`}>
              {busy ? "Opening…" : actionLabel}
            </button>
          )}
          {!canOpenLink && actionLabel && (
            <span className="text-sm text-equine-inkMuted">{actionLabel}</span>
          )}
        </div>
      </div>
    </Card>
  );
}
