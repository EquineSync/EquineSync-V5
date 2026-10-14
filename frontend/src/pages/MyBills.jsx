import React, { useEffect, useState } from "react";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import OwnerProviderInvoicesCard from "../components/OwnerProviderInvoicesCard";
import OwnerBillingCard from "../components/OwnerBillingCard";
import { isMinorAccount } from "../lib/billingAccess";

function ResponsibilityReview({ row, onAccepted }) {
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const accept = async () => {
    setBusy(true); setError("");
    try {
      await api.post(`/billing/responsibilities/${row.id}/accept`, { version: row.version, accept_responsibility: checked });
      await onAccepted();
    } catch (err) { setError(typeof err?.response?.data?.detail === "string" ? err.response.data.detail : "Responsibility could not be confirmed. Refresh and review it again."); }
    finally { setBusy(false); }
  };
  return <article className="rounded-xl border border-equine-cloud p-5 mt-4">
    <h2 className="font-display text-xl">Review financial responsibility</h2>
    <p className="mt-2">Facility: {row.issuer_name || row.issuer_id}</p>
    <p>Services for: {row.subject_name || row.horse_id || row.rider_id || row.student_profile_id || "your own services"}</p>
    <p>From {row.effective_from}{row.effective_through ? ` through ${row.effective_through}` : " until ended"}</p>
    <p>Agreement: {row.source_reference} · Version {row.source_version}</p>
    <p className="whitespace-pre-wrap my-3">{row.reviewed_terms}</p>
    <p className="text-sm">Accepting records your responsibility for these services. It does not make a payment or give access to another person&apos;s bills.</p>
    <label className="block my-3"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} disabled={busy} /> I have reviewed and accept this financial responsibility.</label>
    <button className="btn-primary" disabled={!checked || busy} onClick={accept}>{busy ? "Confirming…" : "Accept responsibility"}</button>
    {error && <p role="alert" className="mt-3">{error}</p>}
  </article>;
}

function PackagePurchaseHistory() {
  const [state, setState] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    api.get("/billing/my-package-purchases").then(({ data }) => {
      if (!Array.isArray(data)) throw new Error("Invalid response");
      if (current) setState({ rows: data });
    }).catch(() => { if (current) setState({ error: true }); });
    return () => { current = false; };
  }, [attempt]);
  if (!state) return <p role="status">Loading package purchases…</p>;
  if (state.error) return <div role="alert"><p>Package purchases are unavailable.</p><button className="btn-secondary" onClick={() => setAttempt((v) => v + 1)}>Try again</button></div>;
  if (!state.rows.length) return null;
  return <section className="my-6"><h2 className="font-display text-2xl">Lesson package purchases</h2><p>These purchases and lesson credits are separate from the facility invoice balance. A pending purchase is not a confirmed payment.</p>{state.rows.map((row) => <article key={row.id} className="border rounded-lg p-4 mt-3"><h3>{row.package_name || "Lesson package"}</h3><p>Status: {row.status || "Needs review"}{row.settlement_status ? ` · ${row.settlement_status}` : ""}</p>{Number.isSafeInteger(row.amount_cents) && <p>Purchase amount: ${(row.amount_cents / 100).toFixed(2)}</p>}<p>Available lesson credits: {Number.isFinite(row.lesson_credits_remaining) ? row.lesson_credits_remaining : "Needs review"}</p></article>)}</section>;
}

export default function MyBills() {
  const { user, refreshMe } = useAuth();
  const minor = isMinorAccount(user);
  const [result, setResult] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const context = `${user?.id}:${user?.barn_id || "primary"}:${user?.role}:${user?.minor_status || ""}`;
  useEffect(() => {
    let current = true;
    setResult(null);
    if (minor) return () => { current = false; };
    const load = async () => {
      try {
        const { data: caps } = await api.get("/billing/capabilities");
        let reviews = [];
        if (caps.review_responsibility) {
          const { data } = await api.get("/billing/my-responsibilities");
          if (!Array.isArray(data)) throw new Error("Invalid responsibility response");
          reviews = data.filter((r) => r.status === "pending");
        }
        if (current) setResult({ context, caps, reviews });
      } catch { if (current) setResult({ context, error: true }); }
    };
    load();
    return () => { current = false; };
  }, [context, attempt, minor]); // user/context changes discard all previous account data
  if (minor) return <p>Billing is not available on this account.</p>;
  const current = result?.context === context ? result : null;
  const accepted = async () => { await refreshMe?.(); setAttempt((v) => v + 1); };
  return <main className="max-w-5xl mx-auto p-6" data-testid="my-bills">
    <h1 className="font-display text-3xl mb-3"><FeatureHomeTitle>My bills</FeatureHomeTitle></h1>
    <p className="mb-5">Bills assigned to you in your current facility.</p>
    <Link className="btn-secondary inline-block mb-5" to="/billing/trainer-agreements">Trainer agreements</Link>
    {!current && <p role="status">Loading your billing access…</p>}
    {current?.error && <div role="alert"><p>Your billing access is unavailable.</p><button className="btn-secondary mt-2" onClick={() => setAttempt((v) => v + 1)}>Try again</button></div>}
    {current?.caps?.manage_invoices && <Link className="btn-secondary inline-block mb-5" to="/billing">Manage invoices</Link>}
    {current?.reviews?.map((row) => <ResponsibilityReview key={`${context}:${row.id}:${row.version}`} row={row} onAccepted={accepted} />)}
    {current?.caps?.my_bills && <React.Fragment key={`${context}:${attempt}`}>
      <OwnerBillingCard endpoint="/billing/my-invoices" />
      <OwnerProviderInvoicesCard endpoint="/billing/my-provider-invoices" />
      <PackagePurchaseHistory />
    </React.Fragment>}
    {current && !current.error && !current.caps?.my_bills && !current.reviews?.length && <p>No current billing responsibility is available for this account.</p>}
  </main>;
}
