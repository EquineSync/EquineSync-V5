/**
 * AdminCredentials — the provider credential review queue (FF-27-R002).
 *
 * A reviewer checks each claim by hand with the licensing authority and records
 * what they saw. The server decides what is allowed: every decision needs a
 * fresh step-up (AdminLayout opens the code box and the reviewer sends again, so
 * this page keeps what was typed), and a claim that changed since it was opened
 * is refused and reloaded. All routes are 404 while PROVIDER_FEATURES omits
 * `credentials`.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../../lib/api";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import { issuerText, namesNoIssuer } from "../../lib/credentialIssuer";
import AdminDirectoryReview from "../../features/directory/AdminDirectoryReview";

const ROUTE = "/admin/provider-credentials";
const FILTERS = [
  ["pending_review", "Waiting for review"],
  ["verified", "Verified"],
  ["suspended", "Suspended"],
  ["revoked", "Revoked"],
  ["rejected", "Not verified"],
  ["withdrawn", "Withdrawn"],
];
const KIND_LABEL = {
  veterinary_license: "Veterinary license",
  farrier_certification: "Farrier certification",
  professional_license: "Professional license",
  certification: "Certification",
};
const STATUS_LABEL = {
  pending: "Waiting for review",
  verified: "Verified",
  verified_restricted: "Verified, with restrictions",
  expired: "Expired",
  suspended: "Suspended",
  revoked: "Revoked",
  rejected: "Not verified",
  withdrawn: "Withdrawn",
};
// What the server allows from each stored status (core.provider_credentials.TRANSITIONS).
const ACTIONS = {
  pending_review: ["verify", "reject"],
  verified: ["restrict", "suspend", "revoke"],
  suspended: ["reinstate", "revoke"],
};
const ACTION_LABEL = { verify: "Verify", reject: "Not verified", restrict: "Change restrictions", suspend: "Suspend", revoke: "Revoke", reinstate: "Reinstate" };
const CHECKED = ["verify", "reinstate"];   // these record the manual check against the authority
// The lead, 15 Nov 2026: a super admin may reopen a final decline, with a reason of at least this many characters.
const REOPEN_REASON_MIN = 10;
const EMPTY = { action: null, source: "", authority_status_seen: "", identity_match: false, expires_at: "", no_expiry_confirmed: false, restrictions: "", evidence_note: "", reason: "", issuer: "" };
const FIELD = "w-full rounded-lg border border-equinesync-graphite/20 bg-equine-surface px-3 py-2 text-[14px] text-equinesync-graphite";
const LABEL = "block text-[14px] text-equinesync-graphite/70";

const detailOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
};
const listOf = (text) => text.split("\n").map((part) => part.trim()).filter(Boolean);

// The decision body: only what this action takes, so a field left over from
// another action never reaches the record. The server replaces the restrictions
// with what it is sent (and keeps them when it is sent none), so the form starts
// from the list on record and always sends the whole list the reviewer can see.
export const decisionBody = (form, revision) => {
  const body = { action: form.action, expected_revision: revision };
  // FF-02-R003 (a): the licensing authority, asked for only on a claim that names none (a sign-up's).
  if ((form.issuer || "").trim()) body.issuer = form.issuer.trim();
  if (CHECKED.includes(form.action)) {
    Object.assign(body, {
      source: form.source.trim(), authority_status_seen: form.authority_status_seen.trim(), identity_match: form.identity_match,
      evidence_note: form.evidence_note.trim() || null, no_expiry_confirmed: form.no_expiry_confirmed,
    });
    if (form.expires_at && !form.no_expiry_confirmed) body.expires_at = form.expires_at;
    body.restrictions = listOf(form.restrictions);
    return body;
  }
  body.reason = form.reason.trim();
  if (form.action === "restrict") body.restrictions = listOf(form.restrictions);
  return body;
};
const ready = (form, row) => {
  if (CHECKED.includes(form.action)) {
    // A claim that names no licensing authority is checked against the one the reviewer records here.
    if (namesNoIssuer(row) && !(form.issuer || "").trim()) return false;
    return form.source.trim() && form.authority_status_seen.trim() && form.identity_match && (form.expires_at || form.no_expiry_confirmed);
  }
  if (form.action === "restrict") return form.reason.trim() && listOf(form.restrictions).length > 0;
  return Boolean(form.reason.trim());
};

const Fact = ({ label, children }) => (
  <div>
    <div className="text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">{label}</div>
    <div className="text-[14px] text-equinesync-graphite break-words">{children || "—"}</div>
  </div>
);

function Review({ id, onChanged }) {
  const [row, setRow] = useState(null);
  const [err, setErr] = useState(null);
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [reopenReason, setReopenReason] = useState("");

  const load = useCallback(async () => {
    setErr(null);
    try {
      const { data } = await api.get(`${ROUTE}/${id}`);
      setRow(data);
    } catch (error) {
      setErr(detailOf(error, "This credential could not be loaded."));
    }
  }, [id]);
  useEffect(() => { load(); }, [load]);

  const set = (key) => (event) => {
    const value = event.target.type === "checkbox" ? event.target.checked : event.target.value;
    setForm((before) => ({ ...before, [key]: value }));
  };

  const choose = (action) => {
    const carried = row.restrictions?.length ? row.restrictions : (action === "verify" ? row.prior_restrictions : null);
    setForm({ ...EMPTY, action, restrictions: (carried || []).join("\n"), expires_at: action === "reinstate" ? (row.expires_at || "").slice(0, 10) : "" });
    setNotice(null);
  };

  const submit = async (event) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setNotice(null);
    try {
      await api.post(`${ROUTE}/${id}/decision`, decisionBody(form, row.revision));
      toast.success("Decision saved.");
      setForm(EMPTY);
      await load();
      onChanged();
    } catch (error) {
      if (privilegedSessionCode(error) === "step_up_required") {
        setNotice("Enter your authenticator code in the box that opened, then press Save again. Nothing was saved yet.");
      } else if (error?.response?.status === 409) {
        // Changed since it was opened: what was typed answered the old record, so it goes and the new one shows.
        setForm(EMPTY);
        setNotice(detailOf(error, "This credential changed. Review it again."));
        await load();
      } else {
        setNotice(detailOf(error, "The decision could not be saved."));
      }
    } finally {
      setBusy(false);
    }
  };

  const reopen = async (event) => {
    event.preventDefault();
    if (busy || reopenReason.trim().length < REOPEN_REASON_MIN) return;
    setBusy(true); setNotice(null);
    try {
      await api.post(`${ROUTE}/${id}/reopen`, { reason: reopenReason.trim(), expected_revision: row.revision });
      toast.success("Reopened. It is waiting for review again.");
      setReopenReason("");
      await load();
      onChanged();
    } catch (error) {
      if (privilegedSessionCode(error) === "step_up_required") {
        setNotice("Enter your authenticator code in the box that opened, then press Reopen again. Nothing was saved yet.");
      } else if (error?.response?.status === 409) {
        // Changed since it was opened: the reason answered the old record, so it goes and the new one shows.
        setReopenReason("");
        setNotice(detailOf(error, "This credential changed. Review it again."));
        await load();
      } else {
        setNotice(detailOf(error, "The credential could not be reopened."));
      }
    } finally {
      setBusy(false);
    }
  };

  if (err) return <div className="p-4 text-[14px] text-equinesync-graphite/80" data-testid="admin-credential-load-error">{err}</div>;
  if (!row) return <div className="p-4 text-[14px] text-equinesync-graphite/70">Loading...</div>;
  // Q24-1: support admins read the queue and the detail; the server says whether this viewer decides.
  const decidable = ACTIONS[row.status] || [];
  const actions = row.can_decide ? decidable : [];
  const checked = CHECKED.includes(form.action);
  return (
    <div className="p-4 bg-equinesync-frost space-y-4" data-testid={`admin-credential-review-${id}`}>
      <div className="grid gap-3 sm:grid-cols-3">
        <Fact label="Licensing authority">{issuerText(row)}</Fact>
        <Fact label="Jurisdiction">{row.jurisdiction}</Fact>
        <Fact label="Number">{row.license_number}</Fact>
        <Fact label="Expiry the provider gave">{row.claimed_expires_at ? fmtDate(row.claimed_expires_at) : null}</Fact>
        <Fact label="Verified expiry">{row.expires_at ? fmtDate(row.expires_at) : null}</Fact>
        <Fact label="Restrictions">{(row.restrictions || []).join(", ")}</Fact>
      </div>
      {(row.renewal_of || []).length > 0 && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-renewal">
          This renews an expired credential.{(row.prior_restrictions || []).length > 0 && ` Its restrictions (${row.prior_restrictions.join(", ")}) carry forward unless the decision changes them.`}
        </p>
      )}
      {(row.related || []).length > 0 && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-related">
          Earlier records for this number: {row.related.map((r) => STATUS_LABEL[r.effective_status] || r.effective_status).join(", ")}
        </p>
      )}
      {row.answer && (
        <div className="rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-3" data-testid="admin-credential-answer">
          <div className="text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/75">The provider's answer to a decline{row.answer.at ? `, ${fmtDate(row.answer.at)}` : ""}</div>
          <p className="text-[14px] text-equinesync-graphite break-words whitespace-pre-wrap mt-1">{row.answer.evidence}</p>
          {row.answer.source && <p className="text-[14px] text-equinesync-graphite/75 break-words mt-1">Where to check: {row.answer.source}</p>}
        </div>
      )}
      {row.decline_state === "answerable" && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-answerable">The provider can answer this decline once, with new evidence.</p>
      )}
      {row.decline_state === "final" && !row.can_reopen && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-final">This decline is final for the provider. Only a super admin can reopen it, and never their own.</p>
      )}
      {decidable.length === 0 && !row.decline_state && <p className="text-[14px] text-equinesync-graphite/75">No further decisions can be made on this credential.</p>}
      {decidable.length > 0 && !row.can_decide && row.decide_blocked === "own_decline" && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-own-decline">
          This is the provider's answer to your own decline. Another platform admin or a super admin decides it.
        </p>
      )}
      {row.account_deleted && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-account-deleted">
          This provider's account was deleted{row.provider_deleted_at ? ` on ${fmtDate(row.provider_deleted_at)}` : ""}. The record of the check is kept for at least seven years from then. It can't be decided or reopened.
        </p>
      )}
      {decidable.length > 0 && !row.can_decide && !row.account_deleted && row.decide_blocked !== "own_decline" && (
        <p className="text-[14px] text-equinesync-graphite/75" data-testid="admin-credential-read-only">
          You can read this credential. Only a platform admin or a super admin decides it, and never their own.
        </p>
      )}
      {row.can_reopen && (
        <form onSubmit={reopen} className="space-y-2 max-w-xl" data-testid="admin-credential-reopen">
          <p className="text-[14px] text-equinesync-graphite/75">This decline is final for the provider. As a super admin you can reopen it: it goes back to waiting for review, and the provider may answer once more if it is declined again.</p>
          <label className={LABEL}>Why you are reopening it (at least {REOPEN_REASON_MIN} characters; the provider doesn't see this)
            <textarea className={FIELD} rows={2} maxLength={1000} value={reopenReason} onChange={(event) => setReopenReason(event.target.value)} />
          </label>
          <button type="submit" disabled={reopenReason.trim().length < REOPEN_REASON_MIN || busy} data-testid="admin-credential-reopen-save"
            className="px-4 py-2 rounded-lg text-[14px] bg-equinesync-action text-equinesync-onAction disabled:opacity-50">
            {busy ? "Saving..." : "Reopen"}
          </button>
        </form>
      )}
      {actions.length > 0 && (
        <div className="flex gap-2 flex-wrap">
          {actions.map((action) => (
            <button key={action} type="button" data-testid={`admin-credential-action-${action}`}
              onClick={() => choose(action)}
              className={`px-3 py-1.5 rounded-lg text-[14px] border ${form.action === action ? "bg-equinesync-action text-equinesync-onAction border-equinesync-action" : "bg-equine-surface text-equinesync-graphite border-equinesync-graphite/20"}`}>
              {ACTION_LABEL[action]}
            </button>
          ))}
        </div>
      )}
      {form.action && (
        <form onSubmit={submit} className="space-y-3 max-w-xl" data-testid="admin-credential-form">
          {namesNoIssuer(row) && (
            <label className={LABEL}>Licensing authority
              <input className={FIELD} maxLength={200} value={form.issuer} onChange={set("issuer")} data-testid="admin-credential-issuer" />
            </label>
          )}
          {checked && <>
            <label className={LABEL}>Where you checked, such as the authority's website (the provider sees this)
              <input className={FIELD} maxLength={500} value={form.source} onChange={set("source")} />
            </label>
            <label className={LABEL}>Status the authority showed
              <input className={FIELD} maxLength={200} value={form.authority_status_seen} onChange={set("authority_status_seen")} />
            </label>
            <label className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
              <input type="checkbox" checked={form.identity_match} onChange={set("identity_match")} />
              The name on the record matches this provider
            </label>
            <label className={LABEL}>Expiry the authority showed
              <input className={FIELD} type="date" disabled={form.no_expiry_confirmed} value={form.expires_at} onChange={set("expires_at")} />
            </label>
            <label className="flex items-center gap-2 text-[14px] text-equinesync-graphite">
              <input type="checkbox" checked={form.no_expiry_confirmed} onChange={set("no_expiry_confirmed")} />
              The authority shows no expiry
            </label>
            <label className={LABEL}>Evidence note (optional)
              <textarea className={FIELD} rows={2} maxLength={2000} value={form.evidence_note} onChange={set("evidence_note")} />
            </label>
          </>}
          {(checked || form.action === "restrict") && (
            <label className={LABEL}>Restrictions, one per line. What's here replaces the list on record{checked ? " (leave empty for none)" : ""}
              <textarea className={FIELD} rows={3} value={form.restrictions} onChange={set("restrictions")} />
            </label>
          )}
          {!checked && (
            <label className={LABEL}>Reason (the provider sees this)
              <textarea className={FIELD} rows={2} maxLength={1000} value={form.reason} onChange={set("reason")} />
            </label>
          )}
          <button type="submit" disabled={!ready(form, row) || busy} data-testid="admin-credential-save"
            className="px-4 py-2 rounded-lg text-[14px] bg-equinesync-action text-equinesync-onAction disabled:opacity-50">
            {busy ? "Saving..." : "Save"}
          </button>
        </form>
      )}
      {notice && <p className="text-[14px] text-equinesync-graphite" role="status" data-testid="admin-credential-notice">{notice}</p>}
    </div>
  );
}

export default function AdminCredentials() {
  const [status, setStatus] = useState(FILTERS[0][0]);
  const [items, setItems] = useState(null);
  const [off, setOff] = useState(false);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(null);
  const latest = useRef(0);   // only the newest read may fill the list: a slow one must not show under another filter

  const load = useCallback(async () => {
    const ticket = latest.current + 1;
    latest.current = ticket;
    setErr(null);
    try {
      const { data } = await api.get(ROUTE, { params: { status } });
      if (ticket !== latest.current) return;
      setItems(data.items || []); setOff(false);
    } catch (error) {
      if (ticket !== latest.current) return;
      setItems(null);
      if (error?.response?.status === 404) setOff(true);
      else setErr(detailOf(error, "The credentials could not be loaded."));
    }
  }, [status]);
  useEffect(() => { load(); }, [load]);
  const newest = useRef(load);   // a decision that lands after a filter change reloads the current filter
  newest.current = load;

  return (
    <div className="max-w-5xl" data-testid="admin-credentials">
      <div className="mb-5">
        <h1 className="font-display text-2xl text-equinesync-graphite">Credentials</h1>
        <p className="text-[14px] text-equinesync-graphite/70 mt-1 max-w-2xl">
          A credential counts as verified only after a hand check with the licensing authority; what it showed is recorded. A provider's own claim never counts as verified.
        </p>
      </div>
      {off && (
        <div className="rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80" data-testid="admin-credentials-off">
          Credential review isn't switched on in this environment.
        </div>
      )}
      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80" data-testid="admin-credentials-error">
          {err}
        </div>
      )}
      {!off && (
        <>
          <label className={`${LABEL} mb-3 max-w-xs`}>Show
            <select className={FIELD} value={status} data-testid="admin-credentials-filter"
              onChange={(event) => { setStatus(event.target.value); setOpen(null); setItems(null); }}>
              {FILTERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
            {items && items.length === 0 && (
              <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-credentials-empty">Nothing here.</div>
            )}
            {(items || []).map((row) => (
              <div key={row.id} className="border-b border-equinesync-graphite/5 last:border-b-0">
                <button type="button" onClick={() => setOpen(open === row.id ? null : row.id)} data-testid={`admin-credential-row-${row.id}`}
                  aria-expanded={open === row.id}
                  className="w-full text-left px-4 py-3 hover:bg-equinesync-frost flex items-start justify-between gap-3 flex-wrap">
                  <span className="min-w-0">
                    <span className="block text-[14px] text-equinesync-graphite font-medium">{row.provider?.full_name || "Unknown provider"}</span>
                    <span className="block text-[14px] text-equinesync-graphite/70 break-all">{row.provider?.email}</span>
                  </span>
                  <span className="min-w-0 text-[14px] text-equinesync-graphite/75">
                    {row.credential_label ? `${row.credential_label} · ` : ""}{KIND_LABEL[row.kind] || row.kind}
                    <span className="block text-[14px] text-equinesync-graphite/70">{STATUS_LABEL[row.effective_status] || row.effective_status} · sent {fmtDate(row.created_at)}</span>
                    {/* Q24-2: a waiting check is overdue after 3 working days; the server counts them. */}
                    {row.working_days_waiting != null && (
                      <span className="block text-[14px] text-equinesync-graphite/75" data-testid={`admin-credential-age-${row.id}`}>
                        {row.overdue && <span className="font-semibold text-equinesync-graphite">Overdue · </span>}
                        {row.working_days_waiting === 0 ? "Waiting less than a working day"
                          : `Waiting ${row.working_days_waiting} working day${row.working_days_waiting === 1 ? "" : "s"}`}
                      </span>
                    )}
                  </span>
                </button>
                {open === row.id && <Review id={row.id} onChanged={() => newest.current()} />}
              </div>
            ))}
          </div>
        </>
      )}
      {/* FF-27-R003/R005/R011: the provider directory's platform review, for the same reader roles as this queue. It
          stays away while its own queue route answers 404 (the `directory` switch), whatever the credentials switch is. */}
      <AdminDirectoryReview />
    </div>
  );
}
