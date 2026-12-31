import TrainerFinancialOperations from "../components/TrainerFinancialOperations";
import TrainerLegacyBinding from "../components/TrainerLegacyBinding";
import {packagePricing,centsToMoney} from "../lib/trainerPackagePricing";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn } from "../lib/api";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { isMinorAccount } from "../lib/billingAccess";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { resolveDashboardPath } from "../lib/roleLanding";
import { guardianAccessNoticeFor, readGuardianAccessNotice } from "../lib/guardianAccessNotice";

const newRequestId = () => globalThis.crypto?.randomUUID?.() || `agreement-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const fresh = () => ({ request_id: newRequestId(), program_id: "", program_name: "", agreement_id: "", payer_user_id: "", subject: "", source_reference: "", source_version: "", reviewed_terms: "", price_amount: "", price_input_version: "currency-v1", currency: "USD", cadence: "monthly", allowance_count: "0", allowance_unit: "lessons", allowance_period: "not_included", effective_from: new Date().toISOString().slice(0, 10), effective_through: "" });
export function restoreAgreementPrice(saved) {
  if (saved.price_input_version === "currency-v1") return { ...saved };
  const {price_cents, ...rest} = saved;
  return {...rest, ...(!/^\d+$/.test(String(price_cents ?? "")) && price_cents ? {price_cents} : {}), price_amount: /^\d+$/.test(String(price_cents ?? "")) && Number.isSafeInteger(Number(price_cents)) ? (Number(price_cents)/100).toFixed(2) : "", price_input_version:"currency-v1"};
}
// FF-14-R002 (AQ6a): an amendment starts from the group rate in force for the same payer and rider, as the server
// keeps it when none is sent (core/trainer_billing_authority.py, _resolve_amended_group_rate).
export function acceptedGroupRate(agreement, payer, subject) {
  const later = (a, b) => a.effective_from !== b.effective_from ? a.effective_from > b.effective_from : a.version > b.version;
  const prior = (agreement?.versions || []).filter((v) => v.status === "accepted").reduce((best, v) => (!best || later(v, best) ? v : best), null);
  if (!prior || prior.payer_user_id !== payer || `${prior.beneficiary?.kind}:${prior.beneficiary?.id}` !== subject) return "";
  return [1, 2].includes(prior.group_lesson_quarters) ? String(prior.group_lesson_quarters) : "";
}
const priceCents = value => /^\d+(?:\.\d{1,2})?$/.test(String(value)) ? Math.round(Number(value)*100) : NaN;
const detail = (e, fallback) => typeof e?.response?.data?.detail === "string" ? e.response.data.detail : fallback;

export default function TrainerBillingAgreements() {
  const { user } = useAuth();
  if (isMinorAccount(user)) return <p>Billing is not available on this account.</p>;
  return <Workspace key={`${user?.id}:${activeBarn.get() || user?.barn_id}:${user?.role}`} user={user} barnId={activeBarn.get() || user?.barn_id} />;
}

function Workspace({ user, barnId }) {
  const location = useLocation();
  const [form, setForm] = useState(fresh);
  const [confirmed, setConfirmed] = useState(false);
  const [checks, setChecks] = useState({});
  const [pendingCreate, setPending] = useState(null);
  const [withdrawal, setWithdrawal] = useState(null);
  const [unconfirmed, setUnconfirmed] = useState({});
  const [data, setData] = useState(null);
  const [legacy, setLegacy] = useState(null);
  const [guardianNotice, setGuardianNotice] = useState({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const [reload, setReload] = useState(0);
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const busyRef = useRef(false);
  const [locked, setLocked] = useState(false);
  const generation = useRef(0);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; generation.current += 1; }; }, []);
  const current = useCallback((g) => live.current && generation.current === g, []);
  const canReview = user?.role === "trainer";
  const lock = () => { generation.current += 1; busyRef.current = false; setLocked(true); setWithdrawal(null); setUnconfirmed({}); setForm(fresh()); setPending(null); setConfirmed(false); setChecks({}); setData(null); setLegacy(null); setGuardianNotice({}); setError(""); setBusy(false); return true; };
  useEffect(() => registerRecoveryLifecycle({ seal: async () => lock() }), []); // payer views need the same private-display lock

  const value = useMemo(() => ({ form, pendingCreate }), [form, pendingCreate]);
  const recovery = useProtectedDraft({ adapter: "trainer_billing_binding", enabled: canReview, value, resetToken: epoch,
    label: "Trainer agreement review", onRestore: (v) => { setForm({ ...fresh(), ...restoreAgreementPrice(v.form) }); setPending(v.pendingCreate || null); setConfirmed(false); },
    onLock: lock,
    onDiscard: () => { setForm(fresh()); setPending(null); setConfirmed(false); setEpoch((n) => n + 1); }, onSubmit: () => submit() });
  const loadLegacy = useCallback(async (after = "") => {
    const g = generation.current;
    try { const { data: result } = await api.get("/billing/trainer-bindings/legacy-review", { ...requestContext, params: { after } }); if (current(g)) setLegacy((old) => after ? { ...result, items: [...(old?.items || []), ...result.items] } : result); }
    catch (e) { if (current(g)) setError(detail(e, "Legacy review is unavailable.")); }
  }, [requestContext, current]);
  useEffect(() => {
    const g = generation.current;
    let active = true;
    setData(null); setLegacy(null); setChecks({}); setGuardianNotice({});
    setWithdrawal(null);
    api.get("/billing/trainer-bindings", requestContext).then(({ data: result }) => {
      if (!Array.isArray(result?.agreements) || !Array.isArray(result?.programs)) throw new Error("Invalid agreement response");
      if (active && current(g)) {
        setData(result);
        // Asked for each version waiting on this payer, naming it (#2367, 8143254977); a failed read hides its line, and
        // accepting never waits on it.
        result.agreements.filter((a) => a.status === "active").forEach((a) => (a.versions || [])
          .filter((v) => v.payer_user_id === user?.id && v.status === "pending").forEach((v) => {
            readGuardianAccessNotice(requestContext, { agreementId: a.id, version: v.version }).then((show) => {
              if (active && current(g)) setGuardianNotice((seen) => ({ ...seen, [`${a.id}:${v.version}`]: show }));
            });
          }));
        if (new URLSearchParams(location.search).get("legacyProgram") && canReview) loadLegacy();
      }
    }).catch((e) => { if (active && current(g)) setError(detail(e, "Agreements could not be loaded.")); });
    return () => { active = false; };
  }, [reload, requestContext, location.search, canReview, loadLegacy, current, user?.id]); // current context and legacy deep-link reload

  const change = (key) => (e) => { setConfirmed(false); setForm((f) => ({ ...f, [key]: e.target.value })); };
  const partialMethod = form.proration_method ?? "by_day";
  const weekMethodAvailable = ["weekly", "monthly"].includes(form.allowance_period);
  const groupRateOffered = data?.group_lesson_rates === true && form.allowance_period !== "not_included"
    && /^(rider|student):/.test(form.subject);
  const groupRate = form.group_lesson_quarters ?? acceptedGroupRate(
    data?.agreements.find((a) => a.id === form.agreement_id), form.payer_user_id, form.subject);
  const changeAgreement = (e) => {
    setConfirmed(false);
    setForm((f) => { const { group_lesson_quarters, ...rest } = f; return { ...rest, agreement_id: e.target.value }; });
  };
  const changePeriod = (e) => {
    const period = e.target.value;
    setConfirmed(false);
    setForm((f) => {
      const next = { ...f, allowance_period: period };
      if (period === "not_included" || (period === "contract_term" && f.proration_method === "by_week")) {
        delete next.proration_method;
        delete next.custom_count;
      }
      return next;
    });
  };
  const finish = async (g) => {
    await recovery.complete();
    if (!current(g)) return false;
    setPending(null); setForm(fresh()); setConfirmed(false); setEpoch((n) => n + 1); setReload((n) => n + 1); return true;
  };
  async function submit(event) {
    event?.preventDefault();
    const g = generation.current;
    if (busyRef.current || locked) return false;
    if (!pendingCreate && (!confirmed || !form.payer_user_id || !form.subject || !Number.isSafeInteger(priceCents(form.price_amount)) || !/^\d+$/.test(form.allowance_count))) {
      setError("Choose the payer and beneficiary, enter exact amounts and allowances, then confirm your source review."); return false;
    }
    if (!pendingCreate && partialMethod === "custom" &&
        (!/^\d+$/.test(form.custom_count ?? "") || Number(form.custom_count) > Number(form.allowance_count))) {
      setError("Enter a whole partial-period count from zero to the included allowance count."); return false;
    }
    busyRef.current = true; setBusy(true); setError("");
    let sent = false;
    try {
      if (pendingCreate) {
        const { data: receipt } = await api.get(`/billing/trainer-bindings/receipts/${encodeURIComponent(pendingCreate.request_id)}`, { ...requestContext, params: { operation: "create_binding" } });
        if (!current(g)) return false;
        if (receipt.state === "complete") return finish(g);
        if (receipt.state === "rejected") { setPending(null); setConfirmed(false); setForm((f) => ({ ...f, request_id: fresh().request_id })); setError(receipt.reason || "This request had no effect. Review the current agreement before trying again."); return false; }
        setError("The request is still unresolved. No new agreement was recorded."); return false;
      }
      const [kind, id] = form.subject.split(":");
      const { subject, price_amount, price_input_version, custom_count, group_lesson_quarters, ...raw } = form;
      const payload = { ...raw, program_id: form.program_id || null, agreement_id: form.agreement_id || null,
        effective_through: form.effective_through || null, beneficiary: { kind, id }, price_cents: priceCents(price_amount),
        allowance_count: Number(form.allowance_count), issuer_review_confirmed: true,
        ...(partialMethod === "custom" && { custom_count: Number(custom_count) }),
        // On an amendment an empty choice is sent as null, which removes the rate; leaving it out would keep it.
        ...(groupRateOffered && (groupRate || form.agreement_id) && { group_lesson_quarters: groupRate ? Number(groupRate) : null }) };
      const pending = { request_id: form.request_id };
      setPending(pending);
      await recovery.preserve({ form, pendingCreate: pending });
      if (!current(g)) return false;
      sent = true;
      const { data: receipt } = await api.post("/billing/trainer-bindings", payload, requestContext);
      if (!current(g)) return false;
      if (receipt?.state === "complete") return finish(g);
      setError("The request is still unresolved. Check the saved request; no second agreement was recorded."); return false;
    } catch (e) {
      if (!current(g)) return false;
      if (!pendingCreate && (!sent || (e?.response?.status >= 400 && e.response.status < 500 && ![408, 409, 429].includes(e.response.status)))) setPending(null);
      setError(detail(e, sent || pendingCreate ? "The result is unknown. Check the saved request; do not create another agreement." : "Private preservation failed. Nothing was recorded."));
    } finally { if (current(g)) { busyRef.current = false; setBusy(false); } }
    return false;
  }
  async function respond(row, version, accept) {
    const g = generation.current;
    if (busyRef.current || locked) return;
    busyRef.current = true; setBusy(true); setError("");
    try {
      await api.post(`/billing/trainer-bindings/agreements/${row.id}/respond`, { version: version.version, accept, confirmed: Boolean(checks[`${row.id}:${version.version}`]) }, requestContext);
      if (current(g)) setReload((n) => n + 1);
    } catch (e) {
      if (current(g)) {
        setChecks({});
        setError(detail(e, "The response could not be confirmed. Reload and review its current status."));
        if (e?.response?.status === 409) {
          setData(null);
          setReload((n) => n + 1);
        }
      }
    }
    finally { if (current(g)) { busyRef.current = false; setBusy(false); } }
  }

  async function finishWithdrawal(command, checkReceipt = false) {
    if (!command || locked || busyRef.current) return;
    const g = generation.current;
    const { agreementId, revision, version, comparisonVersion, requestId } = command;
    const key = `${agreementId}:${version}`;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const { data: receipt } = checkReceipt
        ? await api.get(`/billing/trainer-bindings/receipts/${encodeURIComponent(requestId)}`, { ...requestContext, params: { operation: "withdraw_proposal" } })
        : await api.post(`/billing/trainer-bindings/agreements/${encodeURIComponent(agreementId)}/withdraw`,
          { revision, version, comparison_version: comparisonVersion, request_id: requestId, confirmed: true }, requestContext);
      if (!current(g)) return;
      if (receipt?.state !== "complete" || receipt.agreement_id !== agreementId || receipt.version !== version
          || receipt.comparison_version !== comparisonVersion
          || (checkReceipt && receipt.request_id !== requestId)) {
        throw new Error("Unconfirmed withdrawal receipt");
      }
      setUnconfirmed((attempts) => {
        const remaining = { ...attempts };
        delete remaining[key];
        return remaining;
      });
      setReload((n) => n + 1);
    } catch (e) {
      if (!current(g)) return;
      const status = e?.response?.status;
      if (!checkReceipt && [403, 404, 409, 422].includes(status)) {
        setError(detail(e, "Review the current proposal before choosing again."));
      } else {
        // Keep only the command identity while this workspace is open. A refused read
        // cannot establish whether the write committed.
        setUnconfirmed((attempts) => ({ ...attempts, [key]: { ...command, reviewAfterReload: checkReceipt && status === 404 } }));
        setError(checkReceipt ? "Withdrawal is unconfirmed. Its receipt is unavailable."
          : "Withdrawal is unconfirmed. Check the saved withdrawal in the agreement.");
      }
      setData(null);
      setReload((n) => n + 1);
    } finally {
      if (current(g)) { setWithdrawal(null); busyRef.current = false; setBusy(false); }
    }
  }

  if (locked) return <p>Protected agreement details are locked. Reopen this page after signing in again.</p>;
  const input = "block w-full border rounded px-3 py-2 mt-1";
  return <main className="max-w-4xl mx-auto p-5">
    <h1 className="font-display text-3xl"><FeatureHomeTitle>Trainer Agreements</FeatureHomeTitle></h1>
    {/* FF-07-R009: a way back, not a new visit, so Home offers no Back to this page. */}
    <Link to={resolveDashboardPath(user)} state={{ appBack: true }} className="inline-block my-3">Back to Home</Link>
    <p>Review the program, services, adult payer and exact agreement version. These records are separate from the host facility&apos;s billing.</p>
    <p className="my-3" role="note">Recording or accepting terms does not issue an invoice, collect payment, activate scheduled billing or grant access to earlier invoices. Program financial actions below require their own review and confirmation.</p>
    {error && <p role="alert" className="my-3">{error}</p>}
    <button className="btn-secondary my-2" disabled={busy} onClick={() => { setError(""); setReload((n) => n + 1); }}>Reload agreements</button>
    {!data && !error && <p role="status">Loading agreements…</p>}
    {canReview && data && <>
      <RecoveryStatus recovery={recovery} />
      <form onSubmit={submit} className="border rounded-xl p-4 my-4">
        <h2 className="font-display text-xl mb-3">Record Reviewed Agreement</h2>
        <fieldset disabled={busy || Boolean(pendingCreate)} className="grid gap-3">
          <label>Program<select className={input} value={form.program_id} onChange={(e) => { const p = data.programs.find((r) => r.id === e.target.value); setForm(({ group_lesson_quarters, ...f }) => ({ ...f, program_id: e.target.value, program_name: p?.name || "", agreement_id: "" })); setConfirmed(false); }}><option value="">Create my program</option>{data.programs.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label>Program name<input className={input} value={form.program_name} onChange={change("program_name")} minLength={2} maxLength={150} required readOnly={Boolean(form.program_id)} /></label>
          <label>Agreement<select className={input} value={form.agreement_id} onChange={changeAgreement}><option value="">New agreement</option>{data.agreements.filter((a) => a.program_id === form.program_id && a.status === "active").map((a) => <option key={a.id} value={a.id}>Amend {a.versions[0]?.source_reference}</option>)}</select></label>
          <label>Adult payer<select className={input} value={form.payer_user_id} onChange={change("payer_user_id")} required><option value="">Choose an adult</option>{data.payers.map((p) => <option key={p.id} value={p.id}>{p.full_name || p.id}</option>)}</select></label>
          <label>Services for<select className={input} value={form.subject} onChange={change("subject")} required><option value="">Choose a horse or rider</option>{data.beneficiaries.map((b) => <option key={`${b.kind}:${b.id}`} value={`${b.kind}:${b.id}`}>{b.kind}: {b.name}</option>)}</select></label>
          {[['source_reference', 'Source agreement reference'], ['source_version', 'Source version'], ['price_amount', 'Trainer service amount'], ['currency', 'Currency'], ['allowance_count', 'Included allowance count'], ['allowance_unit', 'Allowance description']].map(([key, label]) => <label key={key}>{label}<input className={input} value={form[key]} onChange={change(key)} required /></label>)}
          {form.price_cents && <p>Retained earlier amount in cents: {form.price_cents}. Review this original text and enter its currency amount above.</p>}<p>Regular payment price including the platform service fee: {Number.isSafeInteger(priceCents(form.price_amount)) && form.currency === "USD" ? centsToMoney(packagePricing(priceCents(form.price_amount)).package_price_cents) : "Enter a valid supported amount"}. The adult payer reviews the exact price before accepting.</p><label>Price period<select className={input} value={form.cadence} onChange={change("cadence")}>{['one_off', 'weekly', 'monthly', 'contract_term'].map((v) => <option key={v} value={v}>{v.replaceAll('_', ' ')}</option>)}</select></label>
          <label>Allowance period<select className={input} value={form.allowance_period} onChange={changePeriod}>{['not_included', 'weekly', 'monthly', 'contract_term'].map((v) => <option key={v} value={v}>{v.replaceAll('_', ' ')}</option>)}</select></label>
          {form.allowance_period !== "not_included" && <>
            <label>Partial-period method<select className={input} value={partialMethod} onChange={change("proration_method")}>
              <option value="by_day">By day (round up)</option>
              {weekMethodAvailable && <option value="by_week">{form.allowance_period === "monthly" ? "By week (one quarter per week, capped at the monthly allowance)" : "By week (count partial weeks by day)"}</option>}
              <option value="full">Full allowance</option>
              <option value="custom">Custom count</option>
            </select></label>
            {partialMethod === "custom" && <label>Partial-period count ({form.allowance_unit})
              <input className={input} type="number" min="0" max={form.allowance_count} step="1"
                value={form.custom_count ?? ""} onChange={change("custom_count")} required />
            </label>}
            {form.allowance_period === "contract_term" && !form.effective_through &&
              <p>An open-ended term keeps its full allowance even if a later version ends it early.</p>}
          </>}
          {groupRateOffered && <label>Group lessons<select className={input} value={groupRate} onChange={change("group_lesson_quarters")}>
            <option value="">Not covered</option>
            <option value="2">Each uses one half of a lesson unit</option>
            <option value="1">Each uses one quarter of a lesson unit</option>
          </select></label>}
          <label>Reviewed terms<textarea className={input} value={form.reviewed_terms} onChange={change("reviewed_terms")} minLength={20} maxLength={6000} rows={5} required /></label>
          <label>Effective from<input className={input} type="date" value={form.effective_from} onChange={change("effective_from")} required /></label>
          <label>Effective through (optional)<input className={input} type="date" value={form.effective_through} onChange={change("effective_through")} /></label>
          <label><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> I reviewed the source and confirm my program, payer, beneficiary, price, allowance and effective dates.</label>
        </fieldset>
        <button className="btn-primary mt-3" disabled={busy}>{pendingCreate ? "Check saved agreement request" : "Record for adult review"}</button>
      </form>
      <button className="btn-secondary" onClick={() => loadLegacy()}>Review unresolved legacy invoice bindings</button>
      {legacy && <div className="my-3"><p>{legacy.items.length} invoices on this page need source review. No automatic mapping or invoice changes were made.</p>{legacy.items.map((i) => <p key={i.invoice_id}>{i.invoice_id}: {i.reason}</p>)}<TrainerLegacyBinding workspace={data} items={legacy.items} onBound={()=>loadLegacy()}/>{legacy.next_after && <button className="btn-secondary" onClick={() => loadLegacy(legacy.next_after)}>Load more unresolved records</button>}</div>}
    </>}
    {data?.can_operate && <TrainerFinancialOperations workspace={data} />}
    {data && <section>
      <h2 className="font-display text-2xl mt-5">Recorded Agreements</h2>
      {!data.agreements.length && <p>No agreements are available in this context.</p>}
      {data.agreements.map((row) => <article key={row.id} className="border rounded-xl p-4 my-3">
        <h3>{row.program_name} · {row.status}</h3>
        {row.versions.map((v) => {
          const key = `${row.id}:${v.version}`;
          const attempt = unconfirmed[key];
          const canWithdraw = canReview && row.can_withdraw_proposal === true
            && v.status === "pending" && v.reviewed_by === user.id
            && (row.current_version === null || row.versions.some((p) => p.status === "accepted"
              && p.version === row.current_version && p.version < v.version));
          const canReviewAgain = attempt?.reviewAfterReload && attempt.revision === row.revision
            && attempt.comparisonVersion === row.current_version;
          const reviewing = withdrawal?.agreementId === row.id && withdrawal.version === v.version;
          const notice = guardianNotice[key] === true ? guardianAccessNoticeFor(v.effective_from) : null;
          return <div key={v.version} className="border-t mt-3 pt-3">
            <p>Version {v.version}: {v.status} · {v.beneficiary_name}</p>
            {row.current_version === v.version && <p>The proposal follows version {v.version}.</p>}
            <AgreementTerms v={v} ratesOn={data.group_lesson_rates === true} />
            {v.payer_user_id === user.id && v.status === "pending" && row.status === "active" && <>
              {notice && <p className="text-sm" role="note">{notice}</p>}
              <label><input type="checkbox" checked={Boolean(checks[key])} onChange={(e) => setChecks((s) => ({ ...s, [key]: e.target.checked }))} /> I reviewed this exact version and am ready to respond.</label>
              <div className="flex gap-2 mt-2">
                <button disabled={busy || !checks[key] || !v.pricing_disclosure?.hash} onClick={() => respond(row, v, true)} className="btn-primary">Accept responsibility</button>
                <button disabled={busy || !checks[key]} onClick={() => respond(row, v, false)} className="btn-secondary">Decline</button>
              </div>
            </>}
            {attempt && canReview && v.reviewed_by === user.id && <button className="btn-secondary" disabled={busy}
              onClick={() => finishWithdrawal(attempt, true)}>Check saved withdrawal</button>}
            {canWithdraw && (!attempt || canReviewAgain) && (reviewing ? <div className="mt-3">
              <p>Withdraw proposed version {v.version} of {row.program_name}? The accepted terms shown above keep their recorded dates, price and allowance.</p>
              {row.current_version === null && <p>There is no earlier accepted version to compare.</p>}
              <button className="btn-primary" disabled={busy} onClick={() => finishWithdrawal(withdrawal)}>Confirm withdrawal</button>
              <button className="btn-secondary" disabled={busy} onClick={() => setWithdrawal(null)}>Keep proposal</button>
            </div> : <button className="btn-secondary" disabled={busy || Boolean(withdrawal)} onClick={() => {
              setError("");
              setWithdrawal({ agreementId: row.id, revision: row.revision, version: v.version, comparisonVersion: row.current_version,
                requestId: attempt?.requestId ?? newRequestId() });
            }}>Withdraw proposal</button>)}
          </div>;
        })}
      </article>)}
    </section>}
  </main>;
}

// FF-14-R002: the group rate is part of the terms, so a payer reads it before accepting. An accepted version shows it
// only with its acceptance evidence; with the switch on, a version without one says group lessons aren't covered.
function groupRateLine(v, ratesOn) {
  const agreed = v.status === "pending" || (v.status === "accepted"
    && typeof v.source_hash === "string" && v.source_hash.length > 0
    && v.accepted_source_hash === v.source_hash && v.accepted_by === v.payer_user_id);
  if (!agreed || !["rider", "student"].includes(v.beneficiary?.kind)) return null;
  if (v.group_lesson_quarters === 2 || v.group_lesson_quarters === 1) {
    return `Each covered group lesson uses one ${v.group_lesson_quarters === 2 ? "half" : "quarter"} of a lesson unit.`;
  }
  return v.group_lesson_quarters == null && ratesOn ? "This allowance doesn’t cover group lessons." : null;
}

function AgreementTerms({ v, ratesOn }) {
  const groupLine = groupRateLine(v, ratesOn);
  const partialAllowance = {
    by_day: "Partial periods are counted by day, rounded up.",
    by_week: v.allowance_period === "monthly"
      ? "Each Monday–Sunday week in a partial month counts for one quarter of the monthly allowance. The total rounds up to a whole number, up to the monthly allowance."
      : "Partial weeks are counted by day, rounded up.",
    full: "Each partial period includes the full allowance.",
    custom: `Each partial period includes ${v.custom_count} ${v.allowance_unit}.`,
  };
  return <>
    <p>Agreement {v.source_reference} ({v.source_version})</p>
    <p>Service amount {(v.price_cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} {v.currency} per {v.cadence.replaceAll('_', ' ')} · {v.allowance_count} {v.allowance_unit} ({v.allowance_period.replaceAll('_', ' ')})</p>
    {v.allowance_count > 0 && <>
      {groupLine && <p>{groupLine}</p>}
      <p>{v.allowance_period === "contract_term" && !v.effective_through
        ? "This open-ended term keeps its full allowance even if a later version ends it early."
        : partialAllowance[v.proration_method ?? "by_day"]}</p>
      {v.version > 1 && ["weekly", "monthly"].includes(v.allowance_period) &&
        <p>If this version starts during an existing {v.allowance_period} allowance, that allowance keeps its starting terms until it ends.</p>}
    </>}
    <p>{v.pricing_disclosure?.quote ? `Regular payment price including the platform service fee: ${centsToMoney(v.pricing_disclosure.quote.buyer_price_cents)} per ${v.cadence.replaceAll("_", " ")}. A bank-transfer discount may be offered when available; final payment requires current readiness.` : "This version needs explicit service amount and fee-inclusive pricing review before it can authorize an invoice."}</p>
    <p>{v.effective_from}{v.effective_through ? ` through ${v.effective_through}` : " onward"}</p>
    <p className="whitespace-pre-wrap my-2">{v.reviewed_terms}</p>
  </>;
}
