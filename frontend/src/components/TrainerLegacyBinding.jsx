import React, { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useInputRecovery } from "../context/InputRecoveryContext";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "./FinanceRecovery";

const initial = (programId) => ({program_id: programId, agreement_id: "", agreement_version: "", service_from: "", service_through: "", legacy_invoice_id: "", legacy_source_hash: "", legacy_source_reference: "", legacy_reason: ""});

export default function TrainerLegacyBinding(props) {
  const { search } = useLocation();
  const requestedProgram=new URLSearchParams(search).get("legacyProgram")||"";
  return <LegacyWorkspace key={requestedProgram} {...props} requestedProgram={requestedProgram}/>;
}

function LegacyWorkspace({ workspace, items = [], onBound, requestedProgram }) {
  const { user } = useAuth();
  const recovery = useInputRecovery();
  const [programId, setProgramId] = useState(requestedProgram);
  const programs = workspace.programs.filter(p => p.trainer_user_id === user?.id && p.status === "active");
  return <section className="border rounded p-4 my-4"><h2>Associate a reviewed older invoice</h2>
    <p>Use the original invoice and exact accepted terms. Missing payer, beneficiary, service dates or payee evidence must be resolved before an association can be saved. This action does not send a bill or move money.</p>
    <label>Legacy invoice program<select value={programId} onChange={e => { const next = e.target.value; const change = () => setProgramId(next); if (recovery) recovery.requestLeave(change).catch(() => {}); else change(); }}><option value="">Choose your program</option>{programs.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
    {programs.some(p => p.id === programId) && <Binding key={programId} programId={programId} workspace={workspace} items={items} onBound={onBound} />}
  </section>;
}

function Binding({ programId, workspace, items, onBound }) {
  const [form, setForm] = useState(() => initial(programId));
  const [confirmed, setConfirmed] = useState(false);
  const [review, setReview] = useState(null);
  const [reviewError, setReviewError] = useState("");
  const [reviewing, setReviewing] = useState(false);
  const [reviewEpoch, setReviewEpoch] = useState(0);
  const sequence = useRef(0);
  const editor = useFinanceEditor({adapter: "trainer_legacy_binding", subjectId: programId, form, setForm, emptyForm: initial(programId), label: "Older trainer invoice association", retainOnSuccess: false,
    onRestore: () => { setConfirmed(false); setReview(null); setReviewEpoch(v => v + 1); },
    onLock: () => { sequence.current++; setConfirmed(false); setReview(null); setReviewError(""); },
    onSuccess: async () => { setConfirmed(false); setReview(null); await onBound?.(); },
  });
  const { capture, requestConfig } = editor;
  useEffect(() => {
    const generation = ++sequence.current;
    let active = true;
    const current = capture();
    setConfirmed(false); setReview(null); setReviewError("");
    if (!form.legacy_invoice_id || editor.locked) { setReviewing(false); return; }
    setReviewing(true);
    api.get(`/billing/trainer-legacy/${encodeURIComponent(form.legacy_invoice_id)}`, requestConfig).then(({data}) => {
      if (active && current() && generation === sequence.current) setReview(data);
    }).catch(error => { if (active && current() && generation === sequence.current) setReviewError(typeof error?.response?.data?.detail === "string" ? error.response.data.detail : "The original invoice could not be reviewed. Your inputs are retained."); })
      .finally(() => { if (active && current() && generation === sequence.current) setReviewing(false); });
    return () => { active = false; };
  }, [form.legacy_invoice_id, capture, requestConfig, editor.locked, reviewEpoch]);
  const change = key => e => { setConfirmed(false); setForm(f => ({...f, [key]: e.target.value})); };
  const agreement = workspace.agreements.find(a => a.id === form.agreement_id && a.program_id === programId && a.status === "active");
  const version = agreement?.versions.find(v => v.version === Number(form.agreement_version) && v.status === "accepted");
  const pricingReviewed = Boolean(version?.pricing_disclosure?.hash && version?.pricing_disclosure?.quote);
  const original = review?.invoice;
  const reviewed = Boolean(original?.id === form.legacy_invoice_id && form.legacy_source_hash && form.legacy_source_hash === review?.source_hash && !review.already_bound);
  const submit = () => {
    if (!confirmed || !reviewed || !version || !pricingReviewed) return;
    editor.execute("legacy_bind", {target_id: form.legacy_invoice_id, payload: {request_id: "replaced-by-command", program_id: programId, agreement_id: agreement.id, agreement_version: version.version,
      service_from: form.service_from, service_through: form.service_through, original_source_hash: form.legacy_source_hash, source_reference: form.legacy_source_reference, reason: form.legacy_reason, confirmed: true}});
  };
  if (editor.locked) return <p>Older invoice details are locked. Reopen in your current account and facility.</p>;
  return <div><FinanceRecovery editor={editor} /><fieldset disabled={editor.disabled || reviewing} className="grid gap-3">
    <label>Older invoice<select value={form.legacy_invoice_id} onChange={e => { setConfirmed(false); setReview(null); sequence.current++; setForm(f => ({...f, legacy_invoice_id: e.target.value, legacy_source_hash: ""})); }}><option value="">Choose an unresolved invoice</option>{form.legacy_invoice_id && !items.some(i => i.invoice_id === form.legacy_invoice_id) && <option value={form.legacy_invoice_id}>{form.legacy_invoice_id} (retained selection)</option>}{items.map(i => <option key={i.invoice_id} value={i.invoice_id}>{i.invoice_id} · {i.reason}</option>)}</select></label>
    {reviewing && <p role="status">Loading the original invoice…</p>}{reviewError && <div><p role="alert">{reviewError}</p><button type="button" onClick={() => setReviewEpoch(v => v + 1)}>Retry original invoice review</button></div>}
    {original && <div className="border p-3"><h3>Original invoice for review</h3><dl>{[["Invoice", original.invoice_number || original.id],["Status", original.status],["Adult payer", workspace.payers?.find(p => p.id === original.owner_id)?.full_name || original.owner_id],["Beneficiary", original.beneficiary ? `${original.beneficiary.kind}: ${original.beneficiary.id}` : original.horse_id || original.rider_id || original.student_profile_id],["Service period", `${original.service_from || "Missing"} through ${original.service_through || "Missing"}`],["Original amount", `${original.total ?? "Missing"} ${original.currency || "Missing"}`],["Original trainer payee account", review.payee_account_recorded ? "Recorded" : "Missing"]].map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value || "Missing"}</dd></div>)}</dl>
      {review.already_bound ? <p>This invoice already has a reviewed association.</p> : <button type="button" onClick={() => { setConfirmed(false); setForm(f => ({...f, legacy_source_hash: review.source_hash, service_from: original.service_from || "", service_through: original.service_through || ""})); }}>Use this reviewed original</button>}
      {form.legacy_source_hash && !reviewed && !review.already_bound && <p role="alert">The original changed since your saved draft. Review the current values before proceeding.</p>}
    </div>}
    <label>Accepted terms for the original period<select value={`${form.agreement_id}:${form.agreement_version}`} onChange={e => { const [agreement_id, agreement_version] = e.target.value.split(":"); setConfirmed(false); setForm(f => ({...f, agreement_id, agreement_version})); }}><option value=":">Choose exact accepted terms</option>{workspace.agreements.filter(a => a.program_id === programId && a.status === "active").flatMap(a => a.versions.filter(v => v.status === "accepted").map(v => <option key={`${a.id}:${v.version}`} value={`${a.id}:${v.version}`}>{v.beneficiary_name} · {v.source_reference} v{v.version} · {v.price_cents / 100} {v.currency}/{v.cadence}</option>))}</select></label>
    {version && <div className="border p-3"><h3>Selected accepted terms</h3><p>Trainer service amount: {version.price_cents / 100} {version.currency} per {version.cadence.replaceAll("_", " ")}.</p><p>{version.pricing_disclosure?.quote ? `Regular payment price including the platform service fee: ${version.pricing_disclosure.quote.buyer_price_cents / 100} ${version.currency}.` : "This version needs explicit fee-inclusive price review before association."}</p><p>{version.beneficiary_name} · Payer: {workspace.payers?.find(p => p.id === version.payer_user_id)?.full_name || version.payer_user_id}</p><p>{version.source_reference} · {version.effective_from} {version.effective_through ? `through ${version.effective_through}` : "onward"}</p><p className="whitespace-pre-wrap">{version.reviewed_terms}</p></div>}
    <label>Original source reference<input value={form.legacy_source_reference} onChange={change("legacy_source_reference")} maxLength={500}/></label>
    <label>Reason for associating this invoice<textarea value={form.legacy_reason} onChange={change("legacy_reason")} maxLength={1000}/></label>
    <label><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)}/>I reviewed this original invoice and exact accepted terms, including payer, beneficiary, amount, service period and trainer payee.</label>
    <button type="button" disabled={!confirmed || !reviewed || !version || !pricingReviewed || form.legacy_source_reference.trim().length < 3 || form.legacy_reason.trim().length < 3} onClick={submit}>Save reviewed invoice association</button>
  </fieldset></div>;
}
