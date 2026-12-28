import TrainerPayerInvoices from "../components/TrainerPayerInvoices";
import HistoricalInvoices from "../components/HistoricalInvoices";
import React, { useEffect, useState, useRef } from "react";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { Link, useLocation } from "react-router-dom";
import {useOperationalContext} from "../hooks/useOperationalRecovery";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import OwnerProviderInvoicesCard from "../components/OwnerProviderInvoicesCard";
import OwnerBillingCard from "../components/OwnerBillingCard";
import BarnCreditCard from "../components/BarnCreditCard";
import { isMinorAccount } from "../lib/billingAccess";
import BillingAgeConfirmation, { validBillingAgeEligibility } from "../components/BillingAgeConfirmation";
import { guardianAccessNoticeFor, readGuardianAccessNotice } from "../lib/guardianAccessNotice";

function ResponsibilityReview({ row, onAccepted, guardianNotice }) {
  const notice = guardianNotice ? guardianAccessNoticeFor(row.effective_from) : null;
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate=useRef(false);
  const scope=useOperationalContext(()=>{setChecked(false);setBusy(false);setError("");});
  const accept = async () => {
    if(gate.current||scope.locked||!checked)return;gate.current=true;const current=scope.capture();
    setBusy(true); setError("");
    try {
      await api.post(`/billing/responsibilities/${row.id}/accept`, { version: row.version, accept_responsibility: checked },scope.requestConfig);
      if(!current())return;
      await onAccepted();
    } catch (err) { if(current())setError(typeof err?.response?.data?.detail === "string" ? err.response.data.detail : "Responsibility could not be confirmed. Refresh and review it again."); }
    finally { if(current()){setBusy(false);gate.current=false;} }
  };
  return <article className="rounded-xl border border-equine-cloud p-5 mt-4">
    <h2 className="font-display text-xl">Review Financial Responsibility</h2>
    <p className="mt-2">Facility: {row.issuer_name || row.issuer_id}</p>
    <p>Services for: {row.subject_name || row.horse_id || row.rider_id || row.student_profile_id || "your own services"}</p>
    <p>From {row.effective_from}{row.effective_through ? ` through ${row.effective_through}` : " until ended"}</p>
    <p>Agreement: {row.source_reference} · Version {row.source_version}</p>
    <p className="whitespace-pre-wrap my-3">{row.reviewed_terms}</p>
    <p className="text-sm">Accepting records your responsibility for these services. It does not make a payment or give access to another person&apos;s bills.</p>
    {notice && <p className="text-sm mt-2" role="note">{notice}</p>}
    <label className="block my-3"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} disabled={busy} /> I have reviewed and accept this financial responsibility.</label>
    <button className="btn-primary" disabled={!checked || busy || scope.locked} onClick={accept}>{busy ? "Confirming…" : "Accept Responsibility"}</button>
    {error && <p role="alert" className="mt-3">{error}</p>}
  </article>;
}

function PackagePurchaseHistory() {
  const [state, setState] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const {capture,requestConfig,locked}=useOperationalContext(()=>setState(null));
  useEffect(() => {
    let mounted=true;const scopeCurrent=capture(),current=()=>mounted&&scopeCurrent();
    if(locked)return undefined;
    api.get("/billing/my-package-purchases",requestConfig).then(({ data }) => {
      if (!Array.isArray(data)) throw new Error("Invalid response");
      if (current()) setState({ rows: data });
    }).catch(() => { if (current()) setState({ error: true }); });
    return () => { mounted = false; };
  }, [attempt,capture,requestConfig,locked]);
  if(locked)return null;
  if (!state) return <p role="status">Loading package purchases…</p>;
  if (state.error) return <div role="alert"><p>Package purchases are unavailable.</p><button className="btn-secondary" onClick={() => setAttempt((v) => v + 1)}>Try Again</button></div>;
  if (!state.rows.length) return null;
  return <section className="my-6"><h2 className="font-display text-2xl">Lesson Package Purchases</h2><p>These purchases and lesson credits are separate from the facility invoice balance. A pending purchase is not a confirmed payment.</p>{state.rows.map((row) => <article key={row.id} className="border rounded-lg p-4 mt-3"><h3>{row.package_name || "Lesson Package"}</h3><p>Status: {row.status || "Needs review"}{row.settlement_status ? ` · ${row.settlement_status}` : ""}</p>{Number.isSafeInteger(row.amount_cents) && <p>Purchase amount: ${(row.amount_cents / 100).toFixed(2)}</p>}<p>Available lesson credits: {row.financial_projection?.available_credits ?? "Needs review"}</p>{row.financial_projection?.hold && <p role="note">{row.financial_projection.hold}</p>}</article>)}</section>;
}

export default function MyBills(){const {user}=useAuth();return <MyBillsWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id,user?.role,user?.minor_status])}/>;}
function MyBillsWorkspace() {
  const { user, refreshMe } = useAuth();
  const location = useLocation();
  const query = new URLSearchParams(location.search);
  const requestedInvoice = query.get("invoice_id");
  const requestedFacility = query.get("facility_id");
  const otherFacility = requestedFacility && requestedFacility !== (activeBarn.get() || user?.barn_id || "primary");
  const minor = isMinorAccount(user);
  const ownerOrParent = ["horse_owner", "parent"].includes(user?.role);
  const ageSetupAllowed = ownerOrParent && !["minor_13_to_17", "under_13"].includes(String(user?.minor_status || "").trim().toLowerCase());
  const blockedAccount = minor && !ageSetupAllowed;
  const [result, setResult] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [ageNotice, setAgeNotice] = useState("");
  const {capture,requestConfig,locked}=useOperationalContext(()=>setResult(null));
  const context = JSON.stringify([user?.id,activeBarn.get()||user?.barn_id||"primary",user?.role,user?.minor_status]);
  useEffect(() => {
    let mounted=true;const scopeCurrent=capture(),current=()=>mounted&&scopeCurrent();
    setResult(null);
    if (blockedAccount||locked)return undefined;
    const load = async () => {
      let eligibility = null;
      let eligibilityError = false;
      try {
        // Eligibility setup must not replace access the server already grants
        // to historical barn/provider bills or package purchases.
        const [access, age] = await Promise.allSettled([
          api.get("/billing/capabilities", requestConfig),
          ageSetupAllowed ? api.get("/billing/age-eligibility", requestConfig) : Promise.resolve({ data: null }),
        ]);
        if(!current())return;
        if (ageSetupAllowed) {
          if (age.status === "fulfilled" && validBillingAgeEligibility(age.value.data)) eligibility = age.value.data;
          else eligibilityError = true;
        }
        if (access.status !== "fulfilled") throw new Error("Billing access unavailable");
        const caps = access.value.data;
        let reviews = [];
        if (caps.review_responsibility) {
          const { data } = await api.get("/billing/my-responsibilities",requestConfig);
          if (!Array.isArray(data)) throw new Error("Invalid responsibility response");
          reviews = data.filter((r) => r.status === "pending");
        }
        // Each card's own item is read (#2367, 8143254977); each read waits at most NOTICE_TIMEOUT_MS, then counts as failed.
        const notices = await Promise.all(reviews.map((r) => readGuardianAccessNotice(requestConfig, { responsibilityId: r.id })));
        const guardianNotice = Object.fromEntries(reviews.map((r, i) => [r.id, notices[i]]));
        if (current()) setResult({ context, caps, reviews, eligibility, eligibilityError, guardianNotice });
      } catch { if (current()) setResult({ context, eligibility, eligibilityError, error: true }); }
    };
    load();
    return () => { mounted = false; };
  }, [context, attempt, blockedAccount, ageSetupAllowed,capture,requestConfig,locked]); // user/context changes discard all previous account data
  if(locked)return <p>Billing is locked. Reopen after signing in.</p>;
  if (blockedAccount) return <p>Billing is not available on this account.</p>;
  const current = result?.context === context ? result : null;
  const eligibility = current?.eligibility;
  const payerEligible = !ageSetupAllowed || eligibility?.eligible === true;
  const accepted = async () => {const current=capture();if(!current())return;await refreshMe?.();if(current())setAttempt((v) => v + 1);};
  const ageConfirmed = async (confirmed) => {
    setAgeNotice(confirmed.eligible ? "Your age declaration is confirmed for billing. Other billing permissions still apply."
      : "Your confirmation request was recorded. Current billing eligibility needs review.");
    await accepted();
  };
  return <main className="max-w-5xl mx-auto p-6" data-testid="my-bills">
    <h1 className="font-display text-3xl mb-3"><FeatureHomeTitle>My Bills</FeatureHomeTitle></h1>
    <p className="mb-5">Bills assigned to you in your current facility.</p>
    {ageNotice && <p role="status" className="mb-5">{ageNotice}</p>}
    {otherFacility && <p role="status" className="mb-5">This invoice link is for another facility. Use the facility switcher to select that facility if you have access, then reopen this link. Your current facility has not changed.</p>}
    {payerEligible && current?.caps?.trainer_agreements && <Link className="btn-secondary inline-block mb-5" to="/billing/trainer-agreements">Trainer Agreements</Link>}
    {!current && <p role="status">Loading your billing access…</p>}
    {current?.error && <div role="alert"><p>Your billing access is unavailable.</p><button className="btn-secondary mt-2" onClick={() => setAttempt((v) => v + 1)}>Try Again</button></div>}
    {current?.eligibilityError && <div role="alert" className="border rounded-xl p-4 my-5"><p>Billing eligibility could not be checked. This does not change your existing access to bills and purchases.</p><button type="button" className="btn-secondary mt-2" onClick={() => setAttempt((value) => value + 1)}>Retry Billing Eligibility</button></div>}
    {eligibility?.can_confirm && <BillingAgeConfirmation eligibility={eligibility} onConfirmed={ageConfirmed} />}
    {eligibility?.eligible && eligibility.evidence_method === "self_declared" && <BillingAgeConfirmation eligibility={eligibility} onConfirmed={ageConfirmed} />}
    {eligibility && ["review_required", "unavailable"].includes(eligibility.status) && <section className="border border-equine-hairline rounded-xl p-5 my-5" role="status">
      <h2 className="font-display text-2xl">{eligibility.status === "review_required" ? "Eligibility Needs Review" : "Eligibility Unavailable"}</h2>
      <p className="mt-2">{eligibility.reason || "Your account information must be reviewed before billing can be enabled."}</p>
      <p className="mt-2 text-sm">This page cannot change an existing age restriction or grant access to another person&apos;s records.</p>
      <button type="button" className="btn-secondary mt-3" onClick={() => setAttempt((value) => value + 1)}>Check Eligibility Again</button>
    </section>}
    {current?.caps?.manage_invoices && <Link className="btn-secondary inline-block mb-5" to="/billing">Manage Invoices</Link>}
    {current?.reviews?.map((row) => <ResponsibilityReview key={`${context}:${row.id}:${row.version}`} row={row} onAccepted={accepted} guardianNotice={current.guardianNotice?.[row.id] === true} />)}
    {current?.caps?.my_bills && <React.Fragment key={`${context}:${attempt}`}>
      <OwnerBillingCard endpoint="/billing/my-invoices" requestedInvoiceId={otherFacility ? null : requestedInvoice} />
      <OwnerProviderInvoicesCard endpoint="/billing/my-provider-invoices" />
      <PackagePurchaseHistory />
    </React.Fragment>}
    {/* FF-34-R004 PR 1: the payer's barn credit; shown outside my_bills, since credit stays with a barn the payer left */}
    {current && !current.error && <BarnCreditCard key={`credit:${context}`} />}
    {current && !current.error && payerEligible && current.caps?.trainer_invoices === true && <TrainerPayerInvoices key={`trainer:${context}`} checkingPayment={query.get("payment") === "checking"} />}
    {current && !current.error && current.caps?.historical_bills && <HistoricalInvoices key={context} />}
    {current && !current.error && payerEligible && !current.caps?.my_bills && !current.reviews?.length && <p>No current billing responsibility is available for this account.</p>}
  </main>;
}
