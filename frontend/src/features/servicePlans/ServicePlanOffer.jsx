import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, activeBarn } from "../../lib/api";
import { Card, PageHeader } from "../../components/Primitives";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { readFailure } from "../../lib/readFailure";
import { newOperationId, refusal } from "../../lib/providerVisits";
import ReadProblem from "../../components/ReadProblem";
import SignInAgain from "../../components/SignInAgain";
import PlanTermsFields, { EMPTY_TERMS, termsBody, termsProblem } from "./PlanTermsFields";
import { PROVIDER_LIST, pagePath, uncertain, utcToday } from "../../lib/servicePlans";

// FF-46-R006: a provider offers a recurring plan for one horse they already reach (POST /service-provider/service-plans,
// core/provider_service_plans.offer). The horse's adult owners decide it; nothing is booked or charged. The horses are
// those shared with this provider now (the operating center's roster); the server checks the access again, and that
// the category is one their access to this horse carries. Each offer carries an operation_id. After an answer that says
// nothing about whether it landed, the fields stay as sent and Check Again sends that same body, id included: the
// server returns the plan already made under it rather than a second one. Only a definite refusal frees the form, and
// the next offer gets a new id.
const CENTER = "/service-provider/operating-center";

export default function ServicePlanOffer() {
  const { user } = useAuth();
  return <OfferWorkspace key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id, user?.role])} />;
}

function OfferWorkspace() {
  const navigate = useNavigate();
  const [horses, setHorses] = useState(null);
  const [failed, setFailed] = useState(null);
  const [horseId, setHorseId] = useState("");
  const [form, setForm] = useState(() => ({ ...EMPTY_TERMS, effective_from: utcToday() }));
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState(null);   // { text, unclear }
  const [pending, setPending] = useState(null);   // the body last sent, kept while its answer is uncertain
  const gate = useRef(false);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setHorses(null); setFailed(null); gate.current = false; setSending(false); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      // The plans list is read too: it is 404 while service_plans is off, so no form is offered that can't be sent.
      const [{ data }] = await Promise.all([api.get(CENTER, requestConfig), api.get(PROVIDER_LIST, requestConfig)]);
      if (!current()) return;
      setHorses(Array.isArray(data?.shared_horses) ? data.shared_horses : []);
      setFailed(null);
    } catch (err) {
      if (current()) setFailed(readFailure(err));
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const send = async (event) => {
    event.preventDefault();
    if (gate.current) return;
    let body = pending;
    if (!body) {
      const why = !horseId ? "Choose the horse this plan is for." : termsProblem(form);
      if (why) { setProblem({ text: why }); return; }
      body = { horse_id: horseId, ...termsBody(form), operation_id: newOperationId() };
    }
    gate.current = true;
    const current = capture();
    setSending(true); setProblem(null);
    try {
      const { data } = await api.post(PROVIDER_LIST, body, requestConfig);
      if (!current()) return;
      navigate(pagePath("provider", data.id), { replace: true });
    } catch (err) {
      if (!current()) return;
      if (uncertain(err)) {
        setPending(body);
        setProblem({ text: "We couldn't confirm the offer was made. Check Again sends this same offer, and it can't make a second plan.", unclear: true });
      } else {
        setPending(null);
        setProblem({ text: refusal(err, "This plan could not be offered.") });
      }
    } finally {
      gate.current = false;
      if (current()) setSending(false);
    }
  };

  if (locked) return <div role="status" data-testid="service-plan-offer-locked">Sign in again to offer a plan.</div>;
  return (
    <div className="max-w-3xl mx-auto pb-20 lg:pb-8" data-testid="service-plan-offer">
      <PageHeader eyebrow="Service Plans" title="Offer a Plan"
        subtitle="A recurring plan for one horse you serve. The horse's owner reads the terms and decides; nothing is booked or charged by the plan itself." />
      {failed === "signedOut" ? <SignInAgain testid="service-plan-offer" />
        : failed === "refused" ? <ReadProblem kind="refused" what="Service plans" testid="service-plan-offer" />
        : failed && !horses ? <ReadProblem kind="failed" what="Your shared horses" testid="service-plan-offer" onRetry={load} />
        : !horses ? <div role="status" className="text-equine-inkMuted text-sm py-2">Loading…</div>
        : horses.length === 0 ? (
          <Card hover={false}><p className="text-sm text-equine-inkMuted py-4" data-testid="service-plan-offer-no-horses">No horses are shared with you, so there is no horse to offer a plan for.</p></Card>
        ) : (
          <Card hover={false}>
            <form onSubmit={send} className="space-y-5" noValidate>
              {/* Locked as sent while an offer's answer is uncertain: Check Again may send only that same body. */}
              <fieldset disabled={Boolean(pending)} className="space-y-5 min-w-0" data-testid="service-plan-offer-fields">
                <div>
                  <label htmlFor="offer-horse" className="block text-sm text-equine-ink mb-1">Horse</label>
                  <select id="offer-horse" className="input w-full min-h-[44px]" value={horseId} onChange={(e) => setHorseId(e.target.value)} data-testid="offer-horse">
                    <option value="">Choose a horse</option>
                    {horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name || "A horse"}</option>)}
                  </select>
                </div>
                <PlanTermsFields form={form} setForm={setForm} idPrefix="offer" minDate={utcToday()} />
              </fieldset>
              {problem && (
                <p role="alert" className="text-sm text-equine-clay" data-testid="service-plan-offer-problem">
                  {problem.text}{problem.unclear && <> <Link to={PROVIDER_LIST} className="underline">Open Service Plans</Link></>}
                </p>
              )}
              <div className="flex gap-3 flex-wrap">
                <button type="submit" className="btn-primary min-h-[44px]" disabled={sending} aria-busy={sending || undefined} data-testid="service-plan-offer-send">
                  {sending ? (pending ? "Checking…" : "Offering…") : pending ? "Check Again" : "Offer Plan"}
                </button>
                <Link to={PROVIDER_LIST} className="btn-secondary inline-flex items-center min-h-[44px]">Cancel</Link>
              </div>
            </form>
          </Card>
        )}
    </div>
  );
}
