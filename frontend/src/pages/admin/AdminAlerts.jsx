/**
 * AdminAlerts — read-only operational alerts derived from local
 * collections (Admin-6).
 *
 * No alerts collection — alerts are computed on-read. No dismissal.
 * Severities use approved Equine-Sync palette tones via UserStatusBadge.
 */
import React, { useEffect, useState } from "react";
import { AlertTriangle, RefreshCcw } from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import UserStatusBadge from "./UserStatusBadge";

const ALERT_LABEL = {
  billing_webhook_retry: "Webhook retry",
  pending_subscription_email_stale: "Pending subscription email > 72h",
  payment_failure: "Failed payment",
  pending_user_approval_stale: "Pending user approval > 48h",
  denied_admin_access_pattern: "Denied admin access spike",
  rider_health_purge_failed: "Rider health purge failed (deleted account)",
  deleted_owner_payment: "A deleted account's plan needs support",
  paid_barn_still_restricted: "A barn that has paid is still restricted",
  reinstatement_fee_not_assessed: "A reinstatement fee could not be added in Stripe. The debt cannot be settled until it is, or until the fee is marked paid",
  // "Completed checkout", not "paid": a Checkout that starts a trial charges nothing (lead's review of #1477).
  paid_checkout_not_confirmed: "A person completed checkout and their plan is not confirmed. Resend the checkout event from Stripe",
  // A barn plan that was not moved to the barn its buyer created, one label for each reason (core/barn_plan.py).
  // The reason is what the move found WHEN IT RAN: the alert is listed while the plan is in force, and nothing
  // reads the barn again, so the words do not say what the barn has now (the lead's money review, 15 Nov 2026).
  barn_plan_left_barn_has_plan: "A barn plan was not moved to the barn its buyer created: that barn had another plan when the move ran. If this plan is billed, the buyer may be paying for both",
  barn_plan_left_account_holds_another: "A barn plan was not moved to the barn its buyer created: the buyer's own account did not hold this plan as its current one when the move ran",
  barn_plan_left_barn_has_store_plan: "A barn plan bought in an app store was not moved to the barn its buyer created: that barn had a store plan of its own when the move ran",
  barn_plan_left_barn_has_comp: "A comped barn plan was not moved to the barn its holder created: that barn had a comp record of its own when the move ran",
  // Two or more paid plans in force on one account: they bill and the app shows one. Never cancelled
  // automatically (21g). A comped plan left behind is listed too, hence "if this plan is billed" above.
  two_paid_plans_in_force: "Two or more paid plans are in force for one account and may all be billing. None is cancelled automatically: decide with the customer which to keep",
  // 21g-a (founder's "21g Keep Barn Plan" and "21g Alert only"): the plan stays with the barn and keeps billing
  // the card its buyer entered. The steps are in the order support takes them (lead's ruling, 15 Nov 2026). The
  // first is worded to be true whatever Stripe's portal allows (lead's review, 16 Nov 2026; lib/subscriptionBilling.js
  // says the same of the page's sentence): a plan set to end with no further charge is not listed at all.
  barn_plan_buyer_deleted: "A barn's plan is still billing a card entered by a person whose account has been deleted. Nothing is cancelled automatically. In order: ask one of the barn's managers to open Manage in Stripe on the My Membership page of the website and replace the card there, if Stripe's portal offers that (whether it does is a Stripe setting not yet confirmed, item 21x; if it does not, the card cannot be replaced from the app); then change the barn customer's email at Stripe if it is the departed person's. The plan's buyer on record stays the departed person. Critical means the barn has no manager left",
  gmail_held_revoke_failed: "Gmail access not ended (deleted account under a legal hold)",
  // FF-33-R007 PR 2 (backend/core/payout_failure_notice.py): listed until a later payout to that payee is paid. It
  // doesn't say the payee was told: a backfilled failure, or one from before the switch, told nobody.
  provider_payout_failed: "A payout to a provider, practice or barn failed, and no later payout has been paid. The payee needs to check their payout details",
};

const formatTs = (iso) => {
  if (!iso) return "—";
  try { return parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }); }
  catch { return iso; }
};

// A group's badge shows its most severe row, and rows of mixed severity each show their own (a deleted account's
// plan can be a warning or critical in the same group).
const SEVERITY_ORDER = ["critical", "warning", "info"];
export const mostSevere = (rows) =>
  SEVERITY_ORDER.find((level) => rows.some((r) => r.severity === level)) || "info";

export default function AdminAlerts() {
  const [items, setItems] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    api.get(`/admin/portal/alerts`)
      .then((r) => {
        if (cancelled) return;
        setItems(r.data.items);
        setErr(null);
        setLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setErr(adminReadError(e, "Failed to load alerts."));
        setLoading(false);
      });
    return () => { cancelled = true; };
  }, [reloadKey]);

  // Group by alert key for the operator's eye.
  const grouped = (items || []).reduce((acc, a) => {
    (acc[a.key] = acc[a.key] || []).push(a);
    return acc;
  }, {});

  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-alerts-page">
      <div className="mb-6 flex items-end justify-between">
        <div>
          <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
            Admin Portal · Alerts
          </div>
          <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">Alerts</h1>
          <p className="mt-2 text-[14px] text-equinesync-graphite/70 max-w-2xl">
            Live signals derived from billing, webhook, user approval, and
            denied-access data. Read-only; no dismissal in this phase.
          </p>
        </div>
        <button type="button" onClick={() => setReloadKey((k) => k + 1)}
                data-testid="admin-alerts-refresh"
                className="inline-flex items-center gap-2 px-3 py-2 rounded-lg border border-equinesync-graphite/15 text-[14px] text-equinesync-graphite hover:bg-equinesync-frost">
          <RefreshCcw className="w-3.5 h-3.5" /> Refresh
        </button>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-alerts-error">{err}</div>
      )}

      {loading && !items && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-6 space-y-3"
             data-testid="admin-alerts-loading">
          {[0,1,2].map((i) => <div key={i} className="h-12 bg-equinesync-graphite/5 rounded animate-pulse" />)}
        </div>
      )}

      {!loading && items && items.length === 0 && (
        <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-10 text-center text-[14px] text-equinesync-graphite/70"
             data-testid="admin-alerts-empty">
          No alerts right now. Everything looks healthy.
        </div>
      )}

      {items && items.length > 0 && (
        <div className="space-y-5" data-testid="admin-alerts-list">
          {Object.entries(grouped).map(([key, rows]) => (
            <section key={key} data-testid={`admin-alerts-group-${key}`}
                     className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
              <header className="px-4 py-3 bg-equinesync-frost border-b border-equinesync-graphite/10 flex items-center justify-between">
                <div className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
                  <AlertTriangle className="w-4 h-4 text-equinesync-graphite/70" />
                  <span className="font-medium">{ALERT_LABEL[key] || key}</span>
                  <span className="text-equinesync-graphite/70 text-[14px]">· {rows.length}</span>
                </div>
                <UserStatusBadge value={mostSevere(rows)} />
              </header>
              <ul>
                {rows.map((a) => (
                  <li key={a.alert_ref}
                      data-testid={`admin-alerts-row-${a.alert_ref}`}
                      className="px-4 py-3 border-b border-equinesync-graphite/5 last:border-b-0 text-[14px]">
                    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                      <span className="text-equinesync-graphite">
                        {a.facility_name || a.facility_id || a.actor_email || "—"}
                      </span>
                      {/* A debt left on a person's own account restricts the barn they created: both are named. */}
                      {a.debt_account_id && (
                        <span className="text-equinesync-graphite/70 text-[14px]">
                          debt filed on {a.debt_account_id}
                        </span>
                      )}
                      {new Set(rows.map((r) => r.severity)).size > 1 && <UserStatusBadge value={a.severity || "info"} />}
                      <span className="text-equinesync-graphite/70 text-[14px]">
                        {a.count} item{a.count === 1 ? "" : "s"} · oldest {formatTs(a.oldest_at)}
                      </span>
                      {a.drill_in?.admin_ref && (
                        <span className="text-equinesync-graphite/70 font-mono text-[14px]">
                          → {a.drill_in.kind} · {a.drill_in.admin_ref}
                        </span>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
