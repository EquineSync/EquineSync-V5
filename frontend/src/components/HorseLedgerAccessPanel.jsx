import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import PrivacyNudge from "./PrivacyNudge";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";

// FD-2026-09-09-27 / FD-2026-09-09-28 — who may read this horse's ledger.
// The owner, the assigned trainer, or a barn owner/manager grants providers
// and, when the horse is listed, prospective trainers, facilities, buyers,
// and lessees; the grantor may redact owner identity, billing identity, and
// emergency contacts, never the horse's care, farrier, vet, injury, daily-
// check, or alert records. The owner may end any access at any time; ending
// access is not retroactive. Removing a barn owner, manager, or trainer is a
// reasoned request that the owner finalises by approving the transfer of
// care. The backend (routes/horse_ledger_grants.py) enforces every rule;
// this panel only shows what the caller may see and hides itself on 403.

const STATUS_TONE = { active: "success", pending: "warning", revoked: "neutral", expired: "neutral" };
const REMOVAL_TONE = {
  pending_owner_approval: "warning", blocked_account_standing: "critical", approved: "success", cancelled: "neutral",
};
const LISTING_LABEL = {
  not_listed: "Not listed", for_sale: "For sale", for_lease: "For lease", for_sale_or_lease: "For sale or lease",
};
const OVERSIGHT_ROLES = new Set(["owner", "admin", "barn_manager"]);
const endOfDayIso = (dateValue) => (dateValue ? new Date(`${dateValue}T23:59:59`).toISOString() : null);
const nice = (s) => (s || "").replace(/_/g, " ");

export default function HorseLedgerAccessPanel({ horseId, tone = "dark" }) {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [forbidden, setForbidden] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({ category: "provider", target: "", redactions: [], ends_at: "", note: "" });
  const [saving, setSaving] = useState(false);
  const [revokeFor, setRevokeFor] = useState(null);
  const [revokeReason, setRevokeReason] = useState("");
  const [openHistory, setOpenHistory] = useState(null);
  const [showRemoval, setShowRemoval] = useState(false);
  const [removal, setRemoval] = useState({ target_user_id: "", reason: "", successor_user_id: "" });
  const [approveFor, setApproveFor] = useState(null);
  const [successor, setSuccessor] = useState("");

  const [listing, setListingDraft] = useState("");
  const editor = useCareEditor({ name: "access_ledger", subjectId: horseId,
    form: { grant: form, revokeFor, revokeReason, removal, approveFor, successor, listing },
    setForm: saved => { setForm(saved.grant || { category: "provider", target: "", redactions: [], ends_at: "", note: "" }); setRevokeFor(saved.revokeFor || null); setRevokeReason(saved.revokeReason || ""); setRemoval(saved.removal || { target_user_id: "", reason: "", successor_user_id: "" }); setApproveFor(saved.approveFor || null); setSuccessor(saved.successor || ""); setListingDraft(saved.listing || ""); setShowRemoval(Boolean(saved.removal?.reason)); },
    label: "Horse ledger access", onRestore: () => setShowForm(true), onSuccess: () => load(), onLock: () => { setData(null); setForbidden(true); } });
  const read = editor.read;
  const load = useCallback(() => {
    return read(`/horses/${horseId}/ledger-access`)
      .then((r) => { setData(r.data); setForbidden(false); })
      .catch((e) => {
        if (e?.response?.status === 403 || e?.response?.status === 404) setForbidden(true);
        else toast.error(e?.response?.data?.detail || "Could not load ledger access.");
      });
  }, [horseId, read]);

  useEffect(() => { load(); }, [load]);

  if (forbidden || !data) return null;

  const light = tone === "light";
  const text = light ? "text-equine-ink" : "text-equine-silver/90";
  const muted = light ? "text-equine-inkMuted" : "text-equine-platinum/60";
  const rowFrame = light
    ? "rounded-lg border border-equine-hairline bg-equine-soft/55 p-4"
    : "rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4";
  const input = light
    ? "w-full bg-white border border-equine-cloud rounded-lg px-3 py-2.5 text-equine-ink outline-none focus:border-equine-lilac"
    : "w-full bg-equine-black/60 border border-equine-silver/20 rounded-lg px-3 py-2.5 text-equine-silver outline-none focus:border-equine-silver/50";
  const button = "min-h-11 text-[11px] tracking-[0.18em] uppercase border border-equine-silver/30 bg-equine-silver/10 hover:bg-equine-silver/20 px-4 py-2 rounded disabled:opacity-50";

  const viewerRole = data.viewer_role;
  const isOwner = !!data.owner_controls;
  const canSetListing = isOwner || viewerRole === "admin" || viewerRole === "barn_manager";
  const canRevoke = (grant) => OVERSIGHT_ROLES.has(viewerRole) || grant.granted_by_user_id === user?.id;
  const items = data.items || [];
  const live = items.filter((g) => g.status === "active" || g.status === "pending");
  const past = items.filter((g) => g.status === "revoked" || g.status === "expired");
  const removals = data.custodian_removals || [];
  const openRemovals = removals.filter((r) => r.status === "pending_owner_approval" || r.status === "blocked_account_standing");
  const closedRemovals = removals.filter((r) => r.status === "approved" || r.status === "cancelled");
  const categories = data.categories || [];
  const chosen = categories.find((c) => c.key === form.category);

  const run = async (fn, okMessage) => {
    if (editor.disabled) return false;
    setSaving(true);
    try {
      if (!await fn()) return false;
      if (okMessage) toast.success(okMessage);
      await load();
      return true;
    } catch (err) {
      toast.error(err?.response?.data?.detail || "That did not work.");
      return false;
    } finally {
      setSaving(false);
    }
  };

  const submitGrant = async (e) => {
    e.preventDefault();
    const target = form.target.trim();
    if (!target) { toast.error("Enter the person's email or user id."); return; }
    const body = { category: form.category, redactions: form.redactions, note: form.note || null, ends_at: endOfDayIso(form.ends_at) };
    if (target.includes("@")) body.email = target; else body.user_id = target;
    const ok = await run(async () => {
      const r = await editor.execute("create", body); if (!r) return null;
      toast.success(r.data?.status === "pending"
        ? "Grant recorded; it activates when that email creates an account."
        : "Ledger access granted.");
      return r;
    });
    if (ok) { setForm({ category: "provider", target: "", redactions: [], ends_at: "", note: "" }); setShowForm(false); }
  };

  const submitRevoke = async (grant) => {
    if (revokeReason.trim().length < 3) { toast.error("Give a short reason."); return; }
    const ok = await run(() => editor.execute("revoke", { grant_id: grant.id, reason: revokeReason.trim() }),
      "Access ended. Nothing they already hold is removed.");
    if (ok) { setRevokeFor(null); setRevokeReason(""); }
  };

  const setListing = (state) => run(() => editor.execute("listing", { state }), `Listing: ${LISTING_LABEL[state] || state}.`);

  const submitRemoval = async (e) => {
    e.preventDefault();
    if (!removal.target_user_id.trim()) { toast.error("Enter the custodian's user id."); return; }
    if (removal.reason.trim().length < 5) { toast.error("State why this custodian is being removed."); return; }
    const ok = await run(() => editor.execute("request_removal", {
      target_user_id: removal.target_user_id.trim(),
      reason: removal.reason.trim(),
      successor_user_id: removal.successor_user_id.trim() || null,
    }), isOwner ? "Removal requested. Approve the transfer of care to finish it." : "Removal requested; the owner decides.");
    if (ok) { setRemoval({ target_user_id: "", reason: "", successor_user_id: "" }); setShowRemoval(false); }
  };

  const submitApprove = async (row) => {
    const sid = (successor || row.successor_user_id || "").trim();
    if (!sid) { toast.error("Name the new authorized party."); return; }
    const ok = await run(() => editor.execute("approve_removal", { removal_id: row.id, successor_user_id: sid }),
      "Transfer of care approved.");
    if (ok) { setApproveFor(null); setSuccessor(""); }
  };

  const cancelRemoval = (row) => run(() => editor.execute("cancel_removal", { removal_id: row.id }), "Request cancelled.");

  const toggleRedaction = (key) => setForm((f) => ({
    ...f, redactions: f.redactions.includes(key) ? f.redactions.filter((k) => k !== key) : [...f.redactions, key],
  }));

  const who = (grant) => grant.grantee?.full_name || grant.grantee_email || grant.grantee_user_id || "—";
  const named = (n, id) => (n?.full_name ? `${n.full_name}${n.role ? ` (${nice(n.role)})` : ""}` : id || "—");

  const GrantRow = ({ grant, showActions }) => (
    <li className={rowFrame} data-testid={`ledger-grant-${grant.id}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[14px] ${text} break-words`}>{who(grant)}</div>
          <div className={`text-[12px] ${muted}`}>
            {grant.category_label} · granted by {nice(grant.granted_by_role)} on {fmtDate(grant.created_at)}
            {grant.ends_at ? ` · until ${fmtDate(grant.ends_at)}` : " · open-ended"}
            {(grant.redactions || []).length ? ` · redacted: ${grant.redactions.map(nice).join(", ")}` : " · nothing redacted"}
            {grant.note ? ` · ${grant.note}` : ""}
            {grant.revoke_reason ? ` · ended: ${grant.revoke_reason}` : ""}
          </div>
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={STATUS_TONE[grant.status] || "neutral"}>{grant.status}</StatusPill>
          <a href={`/api/horses/${horseId}/ledger-view?grant_id=${grant.id}`} target="_blank" rel="noreferrer" className={`text-[11px] ${muted} underline`} data-testid={`ledger-grant-preview-${grant.id}`}>
            preview
          </a>
          <button type="button" className={`text-[11px] ${muted} underline`} onClick={() => setOpenHistory(openHistory === grant.id ? null : grant.id)} data-testid={`ledger-grant-history-${grant.id}`}>
            history
          </button>
          {showActions && canRevoke(grant) && (
            <button type="button" className={`text-[11px] ${muted} underline`} onClick={() => { setRevokeFor(grant.id); setRevokeReason(""); }} data-testid={`ledger-grant-revoke-${grant.id}`}>
              end access
            </button>
          )}
        </div>
      </div>
      {openHistory === grant.id && (
        <ul className={`mt-3 space-y-1 text-[12px] ${muted}`}>
          {(grant.history || []).map((h, i) => (
            <li key={i}>{fmtDate(h.at)} · {h.event}{h.reason ? ` · ${h.reason}` : ""}{h.via ? ` · via ${h.via}` : ""}</li>
          ))}
        </ul>
      )}
      {revokeFor === grant.id && (
        <div className="mt-3 flex flex-col sm:flex-row gap-2">
          <input disabled={editor.busy || editor.pending || editor.locked} value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} placeholder="Reason for ending this access" className={input} data-testid="ledger-revoke-reason" />
          <button type="button" disabled={saving || editor.disabled} onClick={() => submitRevoke(grant)} className={`${button} ${text}`} data-testid="ledger-revoke-confirm">Confirm</button>
          <button type="button" onClick={() => editor.guardLeave(() => setRevokeFor(null))} className={`${button} ${muted}`}>Cancel</button>
        </div>
      )}
    </li>
  );

  const RemovalRow = ({ row }) => (
    <li className={rowFrame} data-testid={`custodian-removal-${row.id}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[14px] ${text} break-words`}>Remove {named(row.target, row.target_user_id)}</div>
          <div className={`text-[12px] ${muted}`}>
            asked by {nice(row.initiated_by_role)} on {fmtDate(row.created_at)} · {row.reason}
            {row.successor_user_id ? ` · new authorized party: ${named(row.successor, row.successor_user_id)}` : ""}
          </div>
          {row.status === "blocked_account_standing" && row.account_standing?.remedy && (
            <div className="text-[12px] text-equine-rose/80 mt-1" data-testid={`custodian-removal-remedy-${row.id}`}>{row.account_standing.remedy}</div>
          )}
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={REMOVAL_TONE[row.status] || "neutral"}>{nice(row.status)}</StatusPill>
          {isOwner && (row.status === "pending_owner_approval" || row.status === "blocked_account_standing") && (
            <button type="button" className={`text-[11px] ${muted} underline`} onClick={() => { setApproveFor(row.id); setSuccessor(row.successor_user_id || ""); }} data-testid={`custodian-removal-approve-${row.id}`}>
              approve transfer of care
            </button>
          )}
          {(isOwner || row.initiated_by_user_id === user?.id) && (row.status === "pending_owner_approval" || row.status === "blocked_account_standing") && (
            <button type="button" className={`text-[11px] ${muted} underline`} onClick={() => cancelRemoval(row)} data-testid={`custodian-removal-cancel-${row.id}`}>
              cancel
            </button>
          )}
        </div>
      </div>
      {approveFor === row.id && (
        <div className="mt-3 flex flex-col sm:flex-row gap-2">
          <input disabled={editor.busy || editor.pending || editor.locked} value={successor} onChange={(e) => setSuccessor(e.target.value)} placeholder="New authorized party (trainer, barn owner, or manager user id)" className={input} data-testid="custodian-removal-successor" />
          <button type="button" disabled={saving || editor.disabled} onClick={() => submitApprove(row)} className={`${button} ${text}`} data-testid="custodian-removal-approve-confirm">Approve</button>
          <button type="button" onClick={() => editor.guardLeave(() => setApproveFor(null))} className={`${button} ${muted}`}>Back</button>
        </div>
      )}
    </li>
  );

  return (
    <div data-testid="horse-ledger-access-panel" data-viewer-role={viewerRole || ""}>
      <CareEditorStatus editor={editor} />
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-3">
        <div>
          <div className="label-eyebrow">Ledger access</div>
          <div className={`text-[12.5px] ${muted}`}>
            Who may read this horse&apos;s ledger. {isOwner ? "You see everything about your horse and decide who else does." : "The owner sees everything and may end any access at any time."}
          </div>
        </div>
        {viewerRole && (
          <button type="button" onClick={() => editor.guardLeave(() => setShowForm((v) => !v))} className={`${button} ${text}`} data-testid="ledger-grant-open">
            {showForm ? "Close" : "Grant access"}
          </button>
        )}
      </div>

      <div className={`${rowFrame} mb-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2`} data-testid="horse-listing">
        <div className={`text-[13px] ${text}`}>
          Listing: <span className={muted}>{LISTING_LABEL[data.listing?.state] || nice(data.listing?.state)}</span>
          <span className={`block text-[12px] ${muted}`}>Prospective trainers, facilities, buyers, and lessees can be granted access only while the horse is listed.</span>
        </div>
        {canSetListing && (
          <div><select value={listing || data.listing?.state || "not_listed"} onChange={(e) => setListingDraft(e.target.value)} disabled={(saving || editor.disabled) || editor.busy || editor.pending || editor.locked} className={`${input} sm:w-56`} data-testid="horse-listing-select">
            {(data.listing_states || []).map((s) => <option key={s} value={s}>{LISTING_LABEL[s] || nice(s)}</option>)}
          </select>{listing && <button type="button" disabled={editor.disabled} onClick={() => setListing(listing)}>Save listing</button>}</div>
        )}
      </div>

      {showForm && (
        <form onSubmit={submitGrant} className={`${rowFrame} mb-3 space-y-2`} data-testid="ledger-grant-form">
          <PrivacyNudge context="ledger" tone={tone} />
          <label className={`text-[12px] ${muted} block`}>
            Who is this for
            <select disabled={editor.busy || editor.pending || editor.locked} value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })} className={input} data-testid="ledger-grant-category">
              {categories.map((c) => (
                <option key={c.key} value={c.key} disabled={!c.allowed_now}>
                  {c.label}{c.requires && !c.allowed_now ? ` (horse must be ${c.requires})` : ""}
                </option>
              ))}
            </select>
          </label>
          {chosen && <div className={`text-[12px] ${muted}`}>Accounts: {chosen.grantee_roles.map(nice).join(", ")}.</div>}
          <input disabled={editor.busy || editor.pending || editor.locked} value={form.target} onChange={(e) => setForm({ ...form, target: e.target.value })} placeholder="Their email or user id" className={input} data-testid="ledger-grant-target" />
          <fieldset className={`text-[12px] ${muted}`} data-testid="ledger-grant-redactions">
            <legend className="mb-1">Redact (optional — identity only)</legend>
            {(data.redactions || []).map((r) => (
              <label key={r.key} className="flex items-center gap-2 py-1">
                <input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={form.redactions.includes(r.key)} onChange={() => toggleRedaction(r.key)} data-testid={`ledger-grant-redact-${r.key}`} />
                {r.label}
              </label>
            ))}
            <div className="mt-1" data-testid="ledger-no-hide-rule">{data.no_hide_rule}</div>
          </fieldset>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <label className={`text-[12px] ${muted}`}>
              Ends on (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} type="date" value={form.ends_at} onChange={(e) => setForm({ ...form, ends_at: e.target.value })} className={input} data-testid="ledger-grant-ends" />
            </label>
            <label className={`text-[12px] ${muted}`}>
              Note (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} className={input} data-testid="ledger-grant-note" />
            </label>
          </div>
          <button type="submit" disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="ledger-grant-submit">
            {saving ? "Saving…" : "Grant"}
          </button>
        </form>
      )}

      {live.length === 0 && past.length === 0 ? (
        <div className={`text-[13px] ${muted}`} data-testid="ledger-grants-empty">No ledger access granted on this horse.</div>
      ) : (
        <>
          {live.length > 0 && <ul className="space-y-2">{live.map((g) => <React.Fragment key={g.id}>{GrantRow({ grant: g, showActions: true })}</React.Fragment>)}</ul>}
          {past.length > 0 && (
            <details className="mt-3">
              <summary className={`text-[12px] ${muted} cursor-pointer`}>Ended access ({past.length})</summary>
              <ul className="space-y-2 mt-2">{past.map((g) => <React.Fragment key={g.id}>{GrantRow({ grant: g, showActions: false })}</React.Fragment>)}</ul>
            </details>
          )}
        </>
      )}

      <div className="mt-5 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-2">
        <div>
          <div className="label-eyebrow">Transfer of care</div>
          <div className={`text-[12.5px] ${muted}`}>
            Removing a barn owner, barn manager, or trainer needs a stated reason and is final only when the owner approves the new authorized party. Nothing the removed party already holds is taken away.
          </div>
        </div>
        {viewerRole && (
          <button type="button" onClick={() => setShowRemoval((v) => !v)} className={`${button} ${text}`} data-testid="custodian-removal-open">
            {showRemoval ? "Close" : "Request removal"}
          </button>
        )}
      </div>
      {showRemoval && (
        <form onSubmit={submitRemoval} className={`${rowFrame} mb-3 space-y-2`} data-testid="custodian-removal-form">
          <input disabled={editor.busy || editor.pending || editor.locked} value={removal.target_user_id} onChange={(e) => setRemoval({ ...removal, target_user_id: e.target.value })} placeholder="Custodian to remove (user id)" className={input} data-testid="custodian-removal-target" />
          <input disabled={editor.busy || editor.pending || editor.locked} value={removal.reason} onChange={(e) => setRemoval({ ...removal, reason: e.target.value })} placeholder="Why (required)" className={input} data-testid="custodian-removal-reason" />
          <input disabled={editor.busy || editor.pending || editor.locked} value={removal.successor_user_id} onChange={(e) => setRemoval({ ...removal, successor_user_id: e.target.value })} placeholder="Proposed new authorized party (user id, optional)" className={input} data-testid="custodian-removal-successor-proposed" />
          <button type="submit" disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="custodian-removal-submit">
            {saving ? "Saving…" : "Request"}
          </button>
        </form>
      )}
      {openRemovals.length > 0 && <ul className="space-y-2">{openRemovals.map((r) => <React.Fragment key={r.id}>{RemovalRow({ row: r })}</React.Fragment>)}</ul>}
      {closedRemovals.length > 0 && (
        <details className="mt-3">
          <summary className={`text-[12px] ${muted} cursor-pointer`}>Past requests ({closedRemovals.length})</summary>
          <ul className="space-y-2 mt-2">{closedRemovals.map((r) => <React.Fragment key={r.id}>{RemovalRow({ row: r })}</React.Fragment>)}</ul>
        </details>
      )}
    </div>
  );
}

// The grantee's side: the horses this person may read under an FD-27 grant.
export function MyLedgerAccessCard({ className = "" }) {
  const [items, setItems] = useState(null);
  useEffect(() => {
    api.get("/me/ledger-access")
      .then((r) => setItems(r.data?.items || []))
      .catch(() => setItems([]));
  }, []);
  if (!items || items.length === 0) return null;
  return (
    <div className={className} data-testid="my-ledger-access-card">
      <div className="label-eyebrow mb-2">Ledger access</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">
        Horses whose ledger you may read. The owner may end this access at any time.
      </div>
      <ul className="space-y-2">
        {items.map((g) => (
          <li key={g.id} className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 text-[13px]" data-testid={`my-ledger-grant-${g.id}`}>
            <span className="text-equine-ink">{g.horse?.name || g.horse_id} · {g.category_label}</span>
            <a href={`/api/horses/${g.horse_id}/ledger-view?grant_id=${g.id}`} target="_blank" rel="noreferrer" className="text-equine-inkMuted underline">open ledger view</a>
          </li>
        ))}
      </ul>
    </div>
  );
}
