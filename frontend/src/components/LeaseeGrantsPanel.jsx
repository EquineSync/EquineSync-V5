import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import PrivacyNudge from "./PrivacyNudge";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { DOCUMENT_UPLOAD, documentFileProblem, documentFileType, documentUploadHint } from "../lib/uploadLimits";
import { putToIntent } from "../lib/uploads";
import { LeaseTermsV2Editor, LeaseTermsV2Summary } from "./LeaseTermsV2";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";

// FD-2026-09-09-08 — leasee access on one horse. The owner, the assigned
// trainer, or a barn admin/manager grants; the owner sees every grant with
// its history and may revoke any; a trainer revokes only their own. The
// backend (routes/leasee_grants.py) enforces every rule; this panel only
// shows what the caller may see and hides itself on 403.

const STATUS_TONE = { active: "success", pending: "warning", revoked: "neutral", expired: "neutral" };
const OVERSIGHT_ROLES = new Set(["owner", "admin", "barn_manager"]);

const endOfDayIso = (dateValue) => (dateValue ? new Date(`${dateValue}T23:59:59`).toISOString() : null);

// FF-07-R002: the lease the access serves, as the grantor records it. A
// record only: the server says so in record_only_notice, and access still
// follows the grant's own status and end.
const EMPTY_TERMS = { agreement_reference: "", starts_on: "", permitted_uses: [], uses_note: "", proposed_end_on: "" };
const EMPTY_GRANT = { target: "", ends_at: "", note: "", terms: EMPTY_TERMS };
const termsBody = (t) => ({
  agreement_reference: t.agreement_reference?.trim() || null,
  starts_on: t.starts_on || null,
  permitted_uses: t.permitted_uses || [],
  uses_note: t.uses_note?.trim() || null,
  proposed_end_on: t.proposed_end_on || null,
});
const termsForm = (t) => ({
  agreement_reference: t?.agreement_reference || "",
  starts_on: t?.starts_on || "",
  permitted_uses: t?.permitted_uses || [],
  uses_note: t?.uses_note || "",
  proposed_end_on: t?.proposed_end_on || "",
});
const termsTyped = (t) => Boolean(t && (t.agreement_reference || t.starts_on || t.permitted_uses?.length || t.uses_note || t.proposed_end_on));
const fmtDay = (day) => (day ? fmtDate(`${day}T12:00:00`) : "");
// The server refuses the same; checking here keeps the mistake out of a saved attempt.
const termsProblem = (t) => (t?.starts_on && t?.proposed_end_on && t.proposed_end_on < t.starts_on
  ? "The proposed end cannot be before the lease starts." : null);

export function LeaseTermsSummary({ terms, options = [], className = "" }) {
  if (!terms) return null;
  const label = (u) => options.find((o) => o.value === u)?.label || u.replace(/_/g, " ");
  const parts = [
    terms.agreement_reference ? `Agreement: ${terms.agreement_reference}` : null,
    terms.starts_on ? `starts ${fmtDay(terms.starts_on)}` : null,
    terms.proposed_end_on ? `proposed end ${fmtDay(terms.proposed_end_on)}` : null,
    terms.permitted_uses?.length ? `uses: ${terms.permitted_uses.map(label).join(", ")}` : null,
    terms.uses_note ? `note: ${terms.uses_note}` : null,
  ].filter(Boolean);
  return <div className={className} data-testid="lease-terms-summary">Lease terms (recorded) · {parts.join(" · ")}</div>;
}

function LeaseTermsFields({ value, onChange, options, disabled, input, muted, idPrefix }) {
  const set = (patch) => onChange({ ...value, ...patch });
  const toggle = (use) => set({ permitted_uses: value.permitted_uses.includes(use)
    ? value.permitted_uses.filter((u) => u !== use) : [...value.permitted_uses, use] });
  return (
    <fieldset className="space-y-2" data-testid={`${idPrefix}-terms`}>
      <legend className={`text-sm ${muted}`}>Lease terms (optional, recorded only)</legend>
      <label className={`block text-sm ${muted}`}>
        Agreement reference
        <input disabled={disabled} value={value.agreement_reference} maxLength={200} onChange={(e) => set({ agreement_reference: e.target.value })} placeholder="e.g. signed lease of 1 Nov, held by the barn office" className={input} data-testid={`${idPrefix}-agreement`} />
      </label>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <label className={`text-sm ${muted}`}>
          Lease starts
          <input disabled={disabled} type="date" value={value.starts_on} onChange={(e) => set({ starts_on: e.target.value })} className={input} data-testid={`${idPrefix}-starts`} />
        </label>
        <label className={`text-sm ${muted}`}>
          Proposed end
          <input disabled={disabled} type="date" value={value.proposed_end_on} onChange={(e) => set({ proposed_end_on: e.target.value })} className={input} data-testid={`${idPrefix}-proposed-end`} />
        </label>
      </div>
      <div className={`text-sm ${muted}`}>Permitted uses</div>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        {options.map((o) => (
          <label key={o.value} className={`inline-flex items-center gap-2 text-sm ${muted} min-h-11`}>
            <input disabled={disabled} type="checkbox" checked={value.permitted_uses.includes(o.value)} onChange={() => toggle(o.value)} data-testid={`${idPrefix}-use-${o.value}`} />
            {o.label}
          </label>
        ))}
      </div>
      <label className={`block text-sm ${muted}`}>
        Note on uses (recorded, not enforced)
        <input disabled={disabled} value={value.uses_note} maxLength={500} onChange={(e) => set({ uses_note: e.target.value })} className={input} data-testid={`${idPrefix}-uses-note`} />
      </label>
    </fieldset>
  );
}

export default function LeaseeGrantsPanel({ horseId, tone = "dark" }) {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [forbidden, setForbidden] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState(EMPTY_GRANT);
  const [saving, setSaving] = useState(false);
  const [revokeFor, setRevokeFor] = useState(null);
  const [revokeReason, setRevokeReason] = useState("");
  const [openHistory, setOpenHistory] = useState(null);
  const [termsFor, setTermsFor] = useState(null);
  const [termsDraft, setTermsDraft] = useState(EMPTY_TERMS);
  // FF-07-R002 slice B: the lease whose own terms are open, with the version the editor opened at (never the latest
  // read), so a draft saved meanwhile by someone else is refused, not silently replaced.
  const [termsV2For, setTermsV2For] = useState(null);
  const [approveAgree, setApproveAgree] = useState({});

  // Someone who only reads this list has no draft to keep, so the recovery check never runs for them and can't show as a fault.
  const editor = useCareEditor({ name: "access_lease", subjectId: horseId, enabled: data?.people_shown === true,
    form: { grant: form, revokeFor, revokeReason, termsFor, termsDraft },
    setForm: saved => { setForm({ ...EMPTY_GRANT, ...(saved.grant || {}), terms: termsForm(saved.grant?.terms) }); setRevokeFor(saved.revokeFor || null); setRevokeReason(saved.revokeReason || ""); setTermsFor(saved.termsFor?.id ? saved.termsFor : null); setTermsDraft(termsForm(saved.termsDraft)); },
    label: "Horse lease access", onRestore: () => setShowForm(true),
    holdsInput: ({ grant, ...saved }) => Boolean(grant?.target || grant?.ends_at || grant?.note || termsTyped(grant?.terms)
      || saved.revokeFor || saved.revokeReason || saved.termsFor || termsTyped(saved.termsDraft)),
    onSuccess: (_result, action) => {
      if (action === "create") { setForm(EMPTY_GRANT); setShowForm(false); }
      if (action === "revoke") { setRevokeFor(null); setRevokeReason(""); }
      if (action === "terms") { setTermsFor(null); setTermsDraft(EMPTY_TERMS); }
      return load();
    }, onLock: () => { setData(null); setForbidden(true); } });
  const read = editor.read;
  const load = useCallback(() => {
    return read(`/horses/${horseId}/leasee-grants`)
      .then((r) => { setData(r.data); setForbidden(false); })
      .catch((e) => {
        if (e?.response?.status === 403 || e?.response?.status === 404) setForbidden(true);
        else toast.error(e?.response?.data?.detail || "Could not load leasee access.");
      });
  }, [horseId, read]);

  useEffect(() => { load(); }, [load]);

  if (forbidden || !data) return null;

  const light = tone === "light";
  const text = light ? "text-equine-ink" : "text-equine-inkMuted/90";
  const muted = light ? "text-equine-inkMuted" : "text-equine-inkMuted";
  const rowFrame = light
    ? "rounded-lg border border-equine-hairline bg-equine-soft/55 p-4"
    : "rounded-lg border border-equine-inkMuted/10 bg-equine-black/40 p-4";
  const input = light
    ? "w-full bg-equine-surface border border-equine-cloud rounded-lg px-3 py-2.5 text-equine-ink outline-none focus:border-equine-lilac"
    : "w-full bg-equine-black/60 border border-equine-inkMuted/20 rounded-lg px-3 py-2.5 text-equine-inkMuted outline-none focus:border-equine-inkMuted/50";
  const button = "min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-inkMuted/30 bg-equine-inkMuted/10 hover:bg-equine-inkMuted/20 px-4 py-2 rounded disabled:opacity-50";

  const viewerRole = data.viewer_role;
  // FF-07-R002: approving a lease's terms and the show disclosure follow the backend's acts-as-owner test.
  const actsAsOwner = data.viewer_acts_as_owner === true;
  // FF-07-R001 (C27): a reader who does not act sees each lease's state, not who holds it, and acts on nothing.
  const peopleShown = data.people_shown !== false;
  const canRevoke = (grant) => peopleShown && (OVERSIGHT_ROLES.has(viewerRole) || grant.granted_by_user_id === user?.id);
  const items = data.items || [];
  const useOptions = data.permitted_use_options || [];
  const fieldsDisabled = editor.busy || editor.pending || editor.locked;
  const live = items.filter((g) => g.status === "active" || g.status === "pending");
  // The lead, 10 Nov 2026: access held after the horse changed owners, and why it waits.
  const held = items.filter((g) => g.status === "held_for_new_owner_review");
  const past = items.filter((g) => g.status === "revoked" || g.status === "expired");

  const submitGrant = async (e) => {
    e.preventDefault(); if (editor.disabled) return;
    const target = form.target.trim();
    if (!target) { toast.error("Enter the lessee's email or user id."); return; }
    if (termsProblem(form.terms)) { toast.error(termsProblem(form.terms)); return; }
    setSaving(true);
    try {
      const body = { note: form.note || null, ends_at: endOfDayIso(form.ends_at), terms: termsBody(form.terms) };
      if (target.includes("@")) body.email = target; else body.user_id = target;
      const r = await editor.execute("create", body); if (!r) return;
      toast.success(r.data?.awaiting_agreement
        ? "Lease recorded; it starts when the signed agreement is in effect."
        : r.data?.status === "pending"
          ? "Grant recorded; it activates when that email joins the barn."
          : "Leasee access granted.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not grant leasee access.");
    } finally {
      setSaving(false);
    }
  };

  const submitRevoke = async (grant) => {
    if (revokeReason.trim().length < 3) { toast.error("Give a short reason."); return; }
    setSaving(true);
    try {
      if (editor.disabled || !await editor.execute("revoke", { grant_id: grant.id, reason: revokeReason.trim() })) return;
      toast.success("Leasee access revoked.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not revoke.");
    } finally {
      setSaving(false);
    }
  };

  const submitTerms = async (grant) => {
    if (termsFor?.id !== grant.id) return;
    if (termsProblem(termsDraft)) { toast.error(termsProblem(termsDraft)); return; }
    setSaving(true);
    try {
      // The version the editor opened with, so terms recorded meanwhile are never overwritten.
      if (editor.disabled || !await editor.execute("terms", { grant_id: grant.id, terms: termsBody(termsDraft), expected_version: termsFor.version })) return;
      toast.success("Lease terms recorded.");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not record the lease terms.");
    } finally {
      setSaving(false);
    }
  };

  // FF-07-R002: upload the signed paper lease, then confirm it; confirming puts the agreement in effect.
  const uploadSignedCopy = async (grant, file) => {
    if (!file) return;
    const type = documentFileType(file);
    const problem = documentFileProblem(file, type);
    if (problem) { toast.error(problem); return; }
    setSaving(true);
    try {
      const base = `/horses/${horseId}/leasee-grants/${grant.id}/signed-copy`;
      const { data: intent } = await api.post(base, { filename: file.name, mime_type: type, byte_size: file.size });
      await putToIntent(intent.upload, file);
      const { data: done } = await api.post(`${base}/${intent.copy.id}/confirm`, { byte_size: file.size });
      toast.success(done.grant?.status === "active" ? "Signed lease in effect; the lease has started."
        : "Signed lease in effect; the lease starts when the lessee joins the barn.");
      await load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not record the signed lease.");
    } finally {
      setSaving(false);
    }
  };

  // FF-07-R002 slice B: save a lease's own terms (while it awaits its agreement), and the owner's approval.
  const saveTermsV2 = async (grant, payload) => {
    setSaving(true);
    try {
      await api.put(`/horses/${horseId}/leasee-grants/${grant.id}/lease-terms`,
        { ...payload, expected_version: termsV2For?.version ?? (grant.lease_terms_v2_version || 0) });
      toast.success(actsAsOwner ? "Lease terms saved and approved." : "Lease terms saved; the owner approves them next.");
      setTermsV2For(null);
      await load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not save the lease terms.");
    } finally {
      setSaving(false);
    }
  };

  const approveTermsV2 = async (grant) => {
    setSaving(true);
    try {
      // The show-organizer agreement is sent only when the owner changed it here, so approving never withdraws
      // an agreement the owner gave earlier.
      const current = Boolean(grant.show_disclosure?.agreed_at);
      const chosen = approveAgree[grant.id];
      const changed = grant.lease_terms_v2?.rights?.compete_and_haul && chosen !== undefined && chosen !== current;
      await api.post(`/horses/${horseId}/leasee-grants/${grant.id}/lease-terms/approve`,
        { expected_version: grant.lease_terms_v2_version, ...(changed ? { agree_show_disclosure: chosen } : {}) });
      toast.success("Lease terms approved; the agreement can go out for signature.");
      await load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not approve the lease terms.");
    } finally {
      setSaving(false);
    }
  };

  const openSignedCopy = async (grant) => {
    try {
      const { data: read } = await api.get(`/horses/${horseId}/leasee-grants/${grant.id}/signed-copy`);
      window.open(read.url, "_blank", "noopener,noreferrer");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not open the signed lease.");
    }
  };

  const who = (grant) => (grant.grantee_withheld ? "Not shown" : grant.grantee?.full_name || grant.grantee_email || grant.grantee_user_id || "—");

  const GrantRow = ({ grant, showActions }) => (
    <li className={rowFrame} data-testid={`leasee-grant-${grant.id}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[15px] ${text} break-words`}>{who(grant)}</div>
          <div className={`text-sm ${muted}`}>
            {grant.grantee?.role ? `${grant.grantee.role.replace(/_/g, " ")} · ` : ""}
            {grant.granted_by_role ? `granted by ${grant.granted_by_role.replace(/_/g, " ")}` : "granted"} on {fmtDate(grant.created_at)}
            {grant.ends_at ? ` · until ${fmtDate(grant.ends_at)}` : " · open-ended"}
            {grant.note ? ` · ${grant.note}` : ""}
            {grant.revoke_reason ? ` · revoked: ${grant.revoke_reason}` : ""}
          </div>
          <LeaseTermsSummary terms={grant.lease_terms} options={useOptions} className={`text-sm ${muted} mt-1 break-words`} />
          {grant.awaiting_agreement && (
            <div className={`text-sm ${muted} mt-1`} data-testid={`leasee-grant-awaiting-${grant.id}`}>
              Awaiting the signed lease agreement. The lease starts when it is in effect.
            </div>
          )}
          {grant.agreement && (
            <div className={`text-sm ${muted} mt-1`} data-testid={`leasee-grant-agreement-${grant.id}`}>
              Agreement in effect {fmtDate(grant.agreement.in_effect_at)}
              {grant.agreement.kind === "signed_copy" ? " · signed copy" : " · signed via DocuSign"}
              {grant.agreement.kind === "signed_copy" && peopleShown && (
                <> · <button type="button" className="underline" onClick={() => openSignedCopy(grant)} data-testid={`leasee-grant-signed-copy-${grant.id}`}>View</button></>
              )}
            </div>
          )}
          {grant.lease_terms_v2 && (
            <div className={`text-sm ${muted} mt-1 break-words`}>
              <LeaseTermsV2Summary terms={grant.lease_terms_v2} />
              {grant.awaiting_agreement && (
                <div data-testid={`leasee-grant-terms-v2-approval-${grant.id}`}>
                  {grant.lease_terms_v2_owner_approved ? "Approved by the owner." : "Waiting for the owner's approval."}
                  {!grant.lease_terms_v2_owner_approved && actsAsOwner && showActions && (
                    <>
                      {grant.lease_terms_v2?.rights?.compete_and_haul && (
                        <label className="flex items-start gap-2 mt-1" data-testid={`leasee-grant-terms-v2-approve-disclosure-${grant.id}`}>
                          <input type="checkbox" checked={approveAgree[grant.id] ?? Boolean(grant.show_disclosure?.agreed_at)} disabled={saving}
                            onChange={(e) => setApproveAgree((cur) => ({ ...cur, [grant.id]: e.target.checked }))} />
                          <span>I agree: {data.disclosure_wording} (Without this, each show needs my approval.)</span>
                        </label>
                      )}
                      <button type="button" className="underline" disabled={saving} onClick={() => approveTermsV2(grant)}
                        data-testid={`leasee-grant-terms-v2-approve-${grant.id}`}>Approve These Terms</button>
                    </>
                  )}
                </div>
              )}
            </div>
          )}
          {grant.awaiting_agreement && showActions && canRevoke(grant) && termsV2For?.id !== grant.id && (
            <button type="button" className={`text-sm ${muted} underline mt-1`}
              onClick={() => setTermsV2For({ id: grant.id, version: grant.lease_terms_v2_version || 0 })}
              data-testid={`leasee-grant-terms-v2-open-${grant.id}`}>
              {grant.lease_terms_v2 ? "Edit the Lease's Rights and Requirements" : "Set the Lease's Rights and Requirements"}
            </button>
          )}
          {termsV2For?.id === grant.id && (
            <div className="mt-3">
              <LeaseTermsV2Editor initial={grant.lease_terms_v2} isOwner={actsAsOwner}
                disclosureAgreed={Boolean(grant.show_disclosure?.agreed_at)} disclosureWording={data.disclosure_wording}
                standingNotices={data.standing_notices || []} busy={saving}
                careRequestsOffered={data.lease_terms_v2_options?.care_requests === true} inputClass={input} buttonClass={`${button} ${text}`}
                onSave={(payload) => saveTermsV2(grant, payload)} onCancel={() => setTermsV2For(null)} />
            </div>
          )}
          {grant.awaiting_agreement && showActions && data.can_mark_agreement && (
            <label className={`text-sm ${muted} mt-1 inline-flex items-center gap-2`}>
              Upload the signed lease ({documentUploadHint})
              <input type="file" accept={DOCUMENT_UPLOAD.accept} disabled={saving}
                onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; uploadSignedCopy(grant, file); }}
                data-testid={`leasee-grant-upload-${grant.id}`} />
            </label>
          )}
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={STATUS_TONE[grant.status] || "neutral"}>{grant.awaiting_agreement ? "awaiting agreement" : grant.status}</StatusPill>
          {peopleShown && <button type="button" className={`text-sm ${muted} underline`} onClick={() => setOpenHistory(openHistory === grant.id ? null : grant.id)} data-testid={`leasee-grant-history-${grant.id}`}>
            History
          </button>}
          {showActions && canRevoke(grant) && (
            <button type="button" className={`text-sm ${muted} underline`} onClick={() => editor.guardLeave(() => { setTermsFor({ id: grant.id, version: grant.lease_terms_version || 0 }); setTermsDraft(termsForm(grant.lease_terms)); })} data-testid={`leasee-grant-terms-${grant.id}`}>
              Terms
            </button>
          )}
          {showActions && canRevoke(grant) && (
            <button type="button" className={`text-sm ${muted} underline`} onClick={() => { setRevokeFor(grant.id); setRevokeReason(""); }} data-testid={`leasee-grant-revoke-${grant.id}`}>
              Revoke
            </button>
          )}
        </div>
      </div>
      {openHistory === grant.id && (
        <ul className={`mt-3 space-y-1 text-sm ${muted}`}>
          {(grant.history || []).map((h, i) => (
            <li key={i}>{fmtDate(h.at)} · {h.event}{h.reason ? ` · ${h.reason}` : ""}{h.via ? ` · via ${h.via}` : ""}</li>
          ))}
        </ul>
      )}
      {termsFor?.id === grant.id && (
        <div className="mt-3 space-y-2" data-testid="leasee-terms-form">
          <LeaseTermsFields value={termsDraft} onChange={setTermsDraft} options={useOptions} disabled={fieldsDisabled} input={input} muted={muted} idPrefix="leasee-terms" />
          <div className={`text-sm ${muted}`}>{data.record_only_notice}</div>
          <div className="flex flex-col sm:flex-row gap-2">
            <button type="button" disabled={saving || editor.disabled} onClick={() => submitTerms(grant)} className={`${button} ${text}`} data-testid="leasee-terms-save">Record Terms</button>
            <button type="button" onClick={() => editor.guardLeave(() => setTermsFor(null))} className={`${button} ${muted}`}>Cancel</button>
          </div>
        </div>
      )}
      {revokeFor === grant.id && (
        <div className="mt-3 flex flex-col sm:flex-row gap-2">
          <input disabled={editor.busy || editor.pending || editor.locked} value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} placeholder="Reason for ending this access" className={input} data-testid="leasee-revoke-reason" />
          <button type="button" disabled={saving || editor.disabled} onClick={() => submitRevoke(grant)} className={`${button} ${text}`} data-testid="leasee-revoke-confirm">Confirm</button>
          <button type="button" onClick={() => editor.guardLeave(() => setRevokeFor(null))} className={`${button} ${muted}`}>Cancel</button>
        </div>
      )}
    </li>
  );

  return (
    <div data-testid="leasee-grants-panel" data-viewer-role={viewerRole || ""}>
      <CareEditorStatus editor={editor} />
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-3">
        <div>
          <div className="label-eyebrow">Leasee Access</div>
          <div className={`text-sm ${muted}`}>
            Read access to this horse for a lessee. The owner keeps oversight and may end any grant.
          </div>
        </div>
        {viewerRole && peopleShown && (
          <button type="button" onClick={() => editor.guardLeave(() => setShowForm((v) => !v))} className={`${button} ${text}`} data-testid="leasee-grant-open">
            {showForm ? "Close" : "Grant Access"}
          </button>
        )}
      </div>

      {showForm && (
        <form onSubmit={submitGrant} className={`${rowFrame} mb-3 space-y-2`} data-testid="leasee-grant-form">
          <PrivacyNudge context="leasee" tone={tone} />
          <input disabled={editor.busy || editor.pending || editor.locked} value={form.target} onChange={(e) => setForm({ ...form, target: e.target.value })} placeholder="Lessee's email or user id" className={input} data-testid="leasee-grant-target" />
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <label className={`text-sm ${muted}`}>
              Ends on (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} type="date" value={form.ends_at} onChange={(e) => setForm({ ...form, ends_at: e.target.value })} className={input} data-testid="leasee-grant-ends" />
            </label>
            <label className={`text-sm ${muted}`}>
              Note (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} className={input} data-testid="leasee-grant-note" />
            </label>
          </div>
          <LeaseTermsFields value={form.terms} onChange={(terms) => setForm({ ...form, terms })} options={useOptions} disabled={fieldsDisabled} input={input} muted={muted} idPrefix="leasee-grant" />
          <div className={`text-sm ${muted}`} data-testid="leasee-record-only-notice">{data.record_only_notice}</div>
          <div className={`text-sm ${muted}`}>
            An email without an account yet waits as pending and activates when that person joins the barn.
          </div>
          <button type="submit" disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="leasee-grant-submit">
            {saving ? "Saving…" : "Grant"}
          </button>
        </form>
      )}

      {live.length === 0 && past.length === 0 && held.length === 0 ? (
        <div className={`text-sm ${muted}`}>No leasee access on this horse.</div>
      ) : (
        <>
          {live.length > 0 && <ul className="space-y-2">{live.map((g) => <React.Fragment key={g.id}>{GrantRow({ grant: g, showActions: true })}</React.Fragment>)}</ul>}
          {held.length > 0 && (
            <ul className="space-y-2" data-testid="held-grants">
              {held.map((g) => (
                <li key={g.id} className={`${rowFrame} text-sm`} data-testid={`held-grant-${g.id}`}>
                  <span className={text}>{who(g)}</span>
                  <span className={muted}> · on hold since the horse changed owners{g.held_waiting ? `, ${g.held_waiting}` : ""}.</span>
                </li>
              ))}
            </ul>
          )}
          {past.length > 0 && (
            <details className="mt-3">
              <summary className={`text-sm ${muted} cursor-pointer`}>Ended access ({past.length})</summary>
              <ul className="space-y-2 mt-2">{past.map((g) => <React.Fragment key={g.id}>{GrantRow({ grant: g, showActions: false })}</React.Fragment>)}</ul>
            </details>
          )}
        </>
      )}
    </div>
  );
}

// The lessee's side: the horses this person holds leasee access to.
export function MyLeaseeAccessCard({ className = "" }) {
  const [items, setItems] = useState(null);
  const [context, setContext] = useState({});
  useEffect(() => {
    api.get("/me/leasee-grants")
      .then((r) => { setItems(r.data?.items || []); setContext(r.data || {}); })
      .catch(() => setItems([]));
  }, []);
  if (!items || items.length === 0) return null;
  return (
    <div className={className} data-testid="my-leasee-access-card">
      <div className="label-eyebrow mb-2">Leasee Access</div>
      <div className="text-sm text-equine-inkMuted mb-3">
        Horses you may follow as a lessee. The owner keeps oversight and may end this access.
      </div>
      <ul className="space-y-2">
        {items.map((g) => (
          <li key={g.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 text-sm" data-testid={`my-leasee-grant-${g.id}`}>
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <span className="text-equine-ink">{g.horse?.name || g.horse_id}</span>
              <span className="text-equine-inkMuted">{g.held_note ? "on hold" : g.ends_at ? `until ${fmtDate(g.ends_at)}` : "open-ended"}</span>
            </div>
            {g.awaiting_agreement && (
              <div className="text-sm text-equine-inkMuted mt-1" data-testid={`my-leasee-awaiting-${g.id}`}>
                Starts when the lease agreement is signed.
              </div>
            )}
            {g.held_note && (   // the lead, 10 Nov 2026: held after the horse changed owners; gives nothing until decided
              <div className="text-sm text-equine-inkMuted mt-1" role="status" data-testid={`my-leasee-held-${g.id}`}>{g.held_note}</div>
            )}
            {/* The lease's own rights and requirements: what the lessee accepts by signing (a draft says so). */}
            <LeaseTermsV2Summary terms={g.lease_terms_v2} className="text-sm text-equine-inkMuted mt-1 break-words" />
            {g.lease_terms_v2 && g.awaiting_agreement && !g.lease_terms_v2_owner_approved && (
              <div className="text-sm text-equine-inkMuted" data-testid={`my-leasee-terms-draft-${g.id}`}>
                A draft: waiting for the owner's approval before the agreement goes out.
              </div>
            )}
            <LeaseTermsSummary terms={g.lease_terms} options={context.permitted_use_options} className="text-sm text-equine-inkMuted mt-1 break-words" />
          </li>
        ))}
      </ul>
      {context.record_only_notice && items.some((g) => g.lease_terms) && (
        <div className="text-sm text-equine-inkMuted mt-2" data-testid="my-leasee-record-only-notice">{context.record_only_notice}</div>
      )}
    </div>
  );
}
