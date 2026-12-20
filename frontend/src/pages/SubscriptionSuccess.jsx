// Phase 15.C — Stripe Checkout return page
// ---------------------------------------------------------------------------
// Stripe redirects to /billing/success?session_id=... after a successful
// subscription checkout. The webhook (`checkout.session.completed`) is what
// actually wires the subscription into the DB; this page just gives the user a
// gracious landing while that propagates, polling `/api/subscriptions/me`.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { CheckCircle2, ArrowRight, RefreshCw } from "lucide-react";

import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { BrandLoader } from "../components/BrandLoader";
import { STATUS_LABEL, STATUS_TONE } from "../lib/subscriptionBilling";
import { useRefreshWhenPaid } from "../components/PaymentGate";

// How long the page waits for the plan catalog before it shows itself without a plan name.
const PLANS_WAIT_MS = 4000;

export default function SubscriptionSuccess() {
  const [params] = useSearchParams();
  const sessionId = params.get("session_id");
  const [sub, setSub] = useState(null);
  const [loading, setLoading] = useState(true);
  const [polls, setPolls] = useState(0);
  const [plans, setPlans] = useState([]);
  const [plansRead, setPlansRead] = useState(false);
  const stopped = useRef(false);

  // Poll /subscriptions/me up to 6 times (12s) — webhooks usually land
  // within 1-3s in test mode, but we give it room. We DON'T require a
  // subscription to be present; we just give it a chance.
  const fetchOnce = useCallback(async () => {
    try {
      const { data } = await api.get("/subscriptions/me");
      if (stopped.current) return;
      if (data?.subscription) setSub(data.subscription);
    } catch {
      /* keep polling */
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      await fetchOnce();
      setLoading(false);
    })();
    const id = setInterval(async () => {
      if (cancelled) return;
      setPolls((n) => {
        if (n >= 5) {
          clearInterval(id);
          return n;
        }
        return n + 1;
      });
      await fetchOnce();
    }, 2000);
    return () => {
      cancelled = true;
      stopped.current = true;
      clearInterval(id);
    };
  }, [fetchOnce]);
  useRefreshWhenPaid(sub?.status, sub);

  // The plan catalog, read once, for the plan's name: the subscription carries only the plan's code
  // ("starter_barn"), which is not something to show a customer (rehearsal finding R-1, 16 Nov 2026). The same list
  // the My Membership page reads. A refused or failed read leaves no name, and the page then says "subscribed".
  // The page waits for this read to finish, either way, before it shows its heading: with the plan already known the
  // heading said "You're subscribed" and then changed to the plan's name a moment later (lead's review of #1542).
  // (A plan that arrives on a later poll, after the webhook, still changes the heading: that is what the poll is
  // for.) The wait is bounded, because the catalog only supplies a name and the request has no timeout of its own:
  // after PLANS_WAIT_MS the page is shown without it, and a catalog that answers later still names the plan.
  useEffect(() => {
    let alive = true;
    const giveUp = setTimeout(() => { if (alive) setPlansRead(true); }, PLANS_WAIT_MS);
    api.get("/billing/plans")
      .then(({ data }) => { if (alive) setPlans(Array.isArray(data) ? data : []); })
      .catch(() => { /* no name: the heading says "subscribed" */ })
      .finally(() => { clearTimeout(giveUp); if (alive) setPlansRead(true); });
    return () => { alive = false; clearTimeout(giveUp); };
  }, []);

  if (loading || !plansRead) {
    return (
      <div data-testid="subscription-success-page" className="pb-20 lg:pb-8">
        <BrandLoader label="Finalizing your subscription…" />
      </div>
    );
  }

  const planName = plans.find((p) => p.tier_code === sub?.plan_tier_code)?.name;
  const status = sub?.status;

  return (
    <div data-testid="subscription-success-page" className="pb-20 lg:pb-8 max-w-3xl">
      <PageHeader
        eyebrow="All set"
        title="Welcome to your subscription"
        subtitle="Stripe accepted your payment. Your EquineSync membership is unlocking right now."
      />

      <Card hover={false} className="border-equine-lilac/40" data-testid="success-summary-card">
        <div className="flex items-start gap-4 flex-wrap">
          <div className="rounded-full bg-equine-lilac/15 p-3 border border-equine-lilac/40">
            <CheckCircle2 className="w-5 h-5 text-equine-inkMuted" />
          </div>
          <div className="flex-1 min-w-[220px]">
            <div className="font-display text-2xl text-equine-ink mb-1" data-testid="success-plan-heading">
              {planName ? (
                <>You&apos;re on the <span>{planName}</span> plan</>
              ) : (
                <>You&apos;re subscribed</>
              )}
            </div>
            {/* Says only what PLAN_IN_FORCE_NOTE (lib/subscriptionBilling.js) says is true: cancelling is in Manage in
                Stripe on My Membership, which a Checkout buyer is shown; a change of cycle or plan is not promised. */}
            <p className="text-[15px] text-equine-inkMuted leading-relaxed">
              {sub
                ? "Your plan is active. To cancel it, use Manage in Stripe on the My Membership page."
                : "We\u2019re still confirming the final details with Stripe \u2014 this usually takes a few seconds. You can keep using the app meanwhile."}
            </p>
            {status && (
              <div className="mt-3" data-testid="success-status-pill">
                <StatusPill tone={STATUS_TONE[status] || "neutral"} dot>
                  {STATUS_LABEL[status] || status}
                </StatusPill>
              </div>
            )}
          </div>
        </div>

        <div className="mt-6 flex flex-wrap gap-3">
          <Link
            to="/billing/subscription"
            data-testid="success-go-billing"
            className="inline-flex items-center gap-1.5 text-sm tracking-wide font-medium px-4 py-2 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover transition-colors"
          >
            Manage subscription <ArrowRight className="w-3.5 h-3.5" />
          </Link>
          <Link
            to="/dashboard"
            data-testid="success-go-dashboard"
            className="inline-flex items-center gap-1.5 text-sm tracking-wide px-4 py-2 rounded-full border border-equine-graphite/40 text-equine-ink hover:border-equine-lavenderDeep/40 hover:text-equine-inkMuted transition-colors"
          >
            Back to Home
          </Link>
        </div>

        {!sub && polls < 5 && (
          <div className="mt-5 flex items-center gap-2 text-sm text-equine-inkMuted" data-testid="success-polling">
            <RefreshCw className="w-3 h-3 animate-spin" /> Waiting for Stripe webhook confirmation…
          </div>
        )}
        {sessionId && (
          <div className="mt-3 text-sm text-equine-inkMuted font-mono" data-testid="success-session-ref">
            Session ref: {sessionId.slice(0, 18)}…
          </div>
        )}
      </Card>
    </div>
  );
}
