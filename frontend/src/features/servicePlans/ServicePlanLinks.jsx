import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { OWNER_LIST, PROVIDER_LIST, waitsOn } from "../../lib/servicePlans";

// FF-46-R006: the ways in to each side's service plans, with no new menu entry (one entry per menu group): a button in
// Provider Home's header, beside Invoices, and a line on the owner's horse page, below the provider services. Each
// shows only once its own read has answered: every route is 404 while PROVIDER_FEATURES omits `service_plans`.
function usePlans(path) {
  const [plans, setPlans] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => setPlans(null));
  useEffect(() => {
    const current = capture();
    api.get(path, requestConfig)
      .then(({ data }) => { if (current()) setPlans(Array.isArray(data?.items) ? data.items : []); })
      .catch(() => { if (current()) setPlans(null); });   // off, refused or failed: the way in stays away
  }, [capture, requestConfig, path]);
  return plans;
}

export function ProviderServicePlansLink() {
  const plans = usePlans(PROVIDER_LIST);
  if (!plans) return null;
  const waiting = plans.filter((plan) => waitsOn(plan, "provider")).length;
  return (
    <Link to={PROVIDER_LIST} className="btn-secondary inline-flex items-center gap-2" data-testid="provider-service-plans-link">
      Service Plans{waiting ? <span className="text-xs">({waiting} waiting)</span> : null}
    </Link>
  );
}

export function OwnerHorseServicePlans({ horseId }) {
  const plans = usePlans(OWNER_LIST);
  const mine = (plans || []).filter((plan) => plan.subject_id === horseId);
  if (!mine.length) return null;
  const waiting = mine.filter((plan) => waitsOn(plan, "owner")).length;
  return (
    <section className="rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4" data-testid="owner-horse-service-plans">
      <h2 className="text-lg font-serif text-equine-ink">Service Plans</h2>
      <p className="text-sm text-equine-inkMuted mt-1">
        {mine.length === 1 ? "A provider has a service plan for this horse." : `Providers have ${mine.length} service plans for this horse.`}
        {waiting ? ` ${waiting === 1 ? "One is" : `${waiting} are`} waiting for your decision.` : ""}
      </p>
      <Link to={OWNER_LIST} className="underline underline-offset-4 text-equine-ink inline-flex items-center min-h-[44px]" data-testid="owner-horse-service-plans-link">Open Service Plans</Link>
    </section>
  );
}
