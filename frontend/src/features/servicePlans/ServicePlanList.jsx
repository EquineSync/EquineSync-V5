import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, activeBarn } from "../../lib/api";
import { Card, PageHeader, StatusPill } from "../../components/Primitives";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { readFailure } from "../../lib/readFailure";
import ReadProblem from "../../components/ReadProblem";
import SignInAgain from "../../components/SignInAgain";
import { OWNER_LIST, PROVIDER_LIST, STATE, categoryLabel, day, pagePath, priceLine, shownVersion, stateKey, waitsOn } from "../../lib/servicePlans";
import ServicePlanSettings from "./ServicePlanSettings";

// FF-46-R006: each side's list of recurring provider service plans (founder A25: a monthly farrier or chiropractic
// plan behaves as lesson and training agreements do under QR-103, QR-104 and QR-106). The server's notices link here
// (core/provider_service_plans.py: /service-provider/service-plans for the provider, /me/service-plans for an owner).
// The provider sees plans on horses they still reach; an owner sees plans on horses they still own and was asked to
// decide. Both are checked live by the server. Every route is 404 while PROVIDER_FEATURES omits `service_plans`, so the
// page says plans aren't available rather than guessing at none.
const WORDS = {
  provider: {
    eyebrow: "Provider Home",
    subtitle: "Recurring plans you offer for horses you serve. A plan books and charges nothing by itself, and the horse's owner decides each offer, change and pause.",
    empty: "You haven't offered a service plan yet.",
  },
  owner: {
    eyebrow: "My Horses",
    subtitle: "Recurring plans providers offer for your horses. Nothing in a plan changes until the other side accepts it, and either side can propose a change or a pause.",
    empty: "No provider has offered you a service plan.",
  },
};

export default function ServicePlanList({ side }) {
  const { user } = useAuth();
  return <ListWorkspace side={side} key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id, user?.role, side])} />;
}

function PlanRow({ plan, side }) {
  const version = shownVersion(plan);
  const [tone, label] = STATE[stateKey(plan)];
  const waiting = waitsOn(plan, side);
  const service = version?.terms?.service || "Service plan";
  return (
    <li data-testid={`service-plan-${plan.id}`}>
      <Card hover={false}>
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div>
            <div className="text-equine-ink font-display text-xl leading-tight">{plan.horse_name || "A horse"}: {service}</div>
            <div className="text-sm text-equine-inkMuted mt-1">
              {[side === "owner" ? plan.provider_name : null, categoryLabel(version?.terms?.category), version ? priceLine(version.terms) : null]
                .filter(Boolean).join(" · ")}
            </div>
            {plan.status?.ends_on && plan.status?.state !== "ended" && (
              <div className="text-sm text-equine-inkMuted mt-1">Term ends {day(plan.status.ends_on)}</div>
            )}
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <StatusPill tone={tone} data-testid={`service-plan-state-${plan.id}`}>{label}</StatusPill>
            {waiting && <StatusPill tone="warning" data-testid={`service-plan-waiting-${plan.id}`}>Waiting for You</StatusPill>}
          </div>
        </div>
        <Link to={pagePath(side, plan.id)} className="btn-secondary inline-flex items-center mt-4 min-h-[44px]" data-testid={`service-plan-open-${plan.id}`}>
          Open Plan
        </Link>
      </Card>
    </li>
  );
}

function ListWorkspace({ side }) {
  const words = WORDS[side];
  const [plans, setPlans] = useState(null);
  const [failed, setFailed] = useState(null);   // "refused" | "failed" | "signedOut"
  const [pending, setPending] = useState(false);
  const readNo = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => { readNo.current += 1; setPlans(null); setFailed(null); setPending(false); });

  const load = useCallback(async () => {
    const current = capture();
    const n = ++readNo.current;   // reads can answer out of order: only the latest one's answer is used
    const mine = () => current() && n === readNo.current;
    setPending(true);
    try {
      const { data } = await api.get(side === "provider" ? PROVIDER_LIST : OWNER_LIST, requestConfig);
      if (!mine()) return;
      setPlans(Array.isArray(data?.items) ? data.items : []);
      setFailed(null);
    } catch (err) {
      if (!mine()) return;
      const kind = readFailure(err);
      if (kind !== "failed") setPlans(null);   // a refusal or an ended sign-in shows nothing it showed before
      setFailed(kind);
    } finally {
      if (mine()) setPending(false);
    }
  }, [capture, requestConfig, side]);
  useEffect(() => { load(); }, [load]);

  if (locked) return <div role="status" data-testid="service-plans-locked">Sign in again to see your service plans.</div>;
  const answered = Array.isArray(plans);
  return (
    <div className="max-w-4xl mx-auto pb-20 lg:pb-8" data-testid={`service-plans-${side}`}>
      <PageHeader
        eyebrow={words.eyebrow}
        title="Service Plans"
        subtitle={words.subtitle}
        action={side === "provider" && answered ? (
          <Link to={`${PROVIDER_LIST}/new`} className="btn-primary inline-flex items-center min-h-[44px]" data-testid="service-plan-offer-link">Offer a Plan</Link>
        ) : null}
      />
      {failed === "signedOut" ? <SignInAgain testid="service-plans" />
        : failed === "refused" ? <ReadProblem kind="refused" what="Service plans" testid="service-plans" />
        : !answered ? (failed
          ? <ReadProblem kind="failed" what="Service plans" testid="service-plans" onRetry={load} retrying={pending} />
          : <div role="status" className="text-equine-inkMuted text-sm py-2" data-testid="service-plans-loading">Loading…</div>)
        : (
          <div className="space-y-4">
            {failed && <ReadProblem kind="failed" stale what="Service plans" testid="service-plans" onRetry={load} retrying={pending} />}
            {plans.length === 0 ? (
              <Card hover={false}><div className="py-8 text-center text-sm text-equine-inkMuted" data-testid="service-plans-empty">{words.empty}</div></Card>
            ) : (
              <ul className="space-y-4" data-testid="service-plans-list">
                {plans.map((plan) => <PlanRow key={plan.id} plan={plan} side={side} />)}
              </ul>
            )}
          </div>
        )}
      {side === "provider" && answered && <ServicePlanSettings />}
    </div>
  );
}
