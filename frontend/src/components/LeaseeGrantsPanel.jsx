import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useState } from "react";
import PrivacyNudge from "./PrivacyNudge";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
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

export default function LeaseeGrantsPanel({ horseId, tone = "dark" }) {
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [forbidden, setForbidden] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({ target: "", ends_at: "", note: "" });
  const [saving, setSaving] = useState(false);
  const [revokeFor, setRevokeFor] = useState(null);
  const [revokeReason, setRevokeReason] = useState("");
  const [openHistory, setOpenHistory] = useState(null);

  const editor = useCareEditor({ name: "access_lease", subjectId: horseId,
    form: { grant: form, revokeFor, revokeReason },
    setForm: saved => { setForm(saved.grant || { target: "", ends_at: "", note: "" }); setRevokeFor(saved.revokeFor || null); setRevokeReason(saved.revokeReason || "");  },
    label: "Horse lease access", onRestore: () => setShowForm(true), onSuccess: () => load(), onLock: () => { setData(null); setForbidden(true); } });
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
  const canRevoke = (grant) => OVERSIGHT_ROLES.has(viewerRole) || grant.granted_by_user_id === user?.id;
  const items = data.items || [];
  const live = items.filter((g) => g.status === "active" || g.status === "pending");
  const past = items.filter((g) => g.status === "revoked" || g.status === "expired");

  const submitGrant = async (e) => {
    e.preventDefault(); if (editor.disabled) return;
    const target = form.target.trim();
    if (!target) { toast.error("Enter the lessee's email or user id."); return; }
    setSaving(true);
    try {
      const body = { note: form.note || null, ends_at: endOfDayIso(form.ends_at) };
      if (target.includes("@")) body.email = target; else body.user_id = target;
      const r = await editor.execute("create", body); if (!r) return;
      toast.success(r.data?.status === "pending"
        ? "Grant recorded; it activates when that email joins the barn."
        : "Leasee access granted.");
      setForm({ target: "", ends_at: "", note: "" });
      setShowForm(false);
      await load();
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
      setRevokeFor(null);
      setRevokeReason("");
      await load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not revoke.");
    } finally {
      setSaving(false);
    }
  };

  const who = (grant) => grant.grantee?.full_name || grant.grantee_email || grant.grantee_user_id || "—";

  const GrantRow = ({ grant, showActions }) => (
    <li className={rowFrame} data-testid={`leasee-grant-${grant.id}`}>
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
        <div className="min-w-0">
          <div className={`text-[14px] ${text} break-words`}>{who(grant)}</div>
          <div className={`text-[12px] ${muted}`}>
            {grant.grantee?.role ? `${grant.grantee.role.replace(/_/g, " ")} · ` : ""}
            granted by {grant.granted_by_role?.replace(/_/g, " ")} on {fmtDate(grant.created_at)}
            {grant.ends_at ? ` · until ${fmtDate(grant.ends_at)}` : " · open-ended"}
            {grant.note ? ` · ${grant.note}` : ""}
            {grant.revoke_reason ? ` · revoked: ${grant.revoke_reason}` : ""}
          </div>
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <StatusPill tone={STATUS_TONE[grant.status] || "neutral"}>{grant.status}</StatusPill>
          <button type="button" className={`text-[11px] ${muted} underline`} onClick={() => setOpenHistory(openHistory === grant.id ? null : grant.id)} data-testid={`leasee-grant-history-${grant.id}`}>
            history
          </button>
          {showActions && canRevoke(grant) && (
            <button type="button" className={`text-[11px] ${muted} underline`} onClick={() => { setRevokeFor(grant.id); setRevokeReason(""); }} data-testid={`leasee-grant-revoke-${grant.id}`}>
              revoke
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
          <div className="label-eyebrow">Leasee access</div>
          <div className={`text-[12.5px] ${muted}`}>
            Read access to this horse for a lessee. The owner keeps oversight and may end any grant.
          </div>
        </div>
        {viewerRole && (
          <button type="button" onClick={() => editor.guardLeave(() => setShowForm((v) => !v))} className={`${button} ${text}`} data-testid="leasee-grant-open">
            {showForm ? "Close" : "Grant access"}
          </button>
        )}
      </div>

      {showForm && (
        <form onSubmit={submitGrant} className={`${rowFrame} mb-3 space-y-2`} data-testid="leasee-grant-form">
          <PrivacyNudge context="leasee" tone={tone} />
          <input disabled={editor.busy || editor.pending || editor.locked} value={form.target} onChange={(e) => setForm({ ...form, target: e.target.value })} placeholder="Lessee's email or user id" className={input} data-testid="leasee-grant-target" />
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <label className={`text-[12px] ${muted}`}>
              Ends on (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} type="date" value={form.ends_at} onChange={(e) => setForm({ ...form, ends_at: e.target.value })} className={input} data-testid="leasee-grant-ends" />
            </label>
            <label className={`text-[12px] ${muted}`}>
              Note (optional)
              <input disabled={editor.busy || editor.pending || editor.locked} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} className={input} data-testid="leasee-grant-note" />
            </label>
          </div>
          <div className={`text-[12px] ${muted}`}>
            An email without an account yet waits as pending and activates when that person joins the barn.
          </div>
          <button type="submit" disabled={saving || editor.disabled} className={`${button} ${text}`} data-testid="leasee-grant-submit">
            {saving ? "Saving…" : "Grant"}
          </button>
        </form>
      )}

      {live.length === 0 && past.length === 0 ? (
        <div className={`text-[13px] ${muted}`}>No leasee access on this horse.</div>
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
    </div>
  );
}

// The lessee's side: the horses this person holds leasee access to.
export function MyLeaseeAccessCard({ className = "" }) {
  const [items, setItems] = useState(null);
  useEffect(() => {
    api.get("/me/leasee-grants")
      .then((r) => setItems(r.data?.items || []))
      .catch(() => setItems([]));
  }, []);
  if (!items || items.length === 0) return null;
  return (
    <div className={className} data-testid="my-leasee-access-card">
      <div className="label-eyebrow mb-2">Leasee access</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">
        Horses you may follow as a lessee. The owner keeps oversight and may end this access.
      </div>
      <ul className="space-y-2">
        {items.map((g) => (
          <li key={g.id} className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 rounded-lg border border-equine-hairline bg-equine-soft/55 p-3 text-[13px]" data-testid={`my-leasee-grant-${g.id}`}>
            <span className="text-equine-ink">{g.horse?.name || g.horse_id}</span>
            <span className="text-equine-inkMuted">{g.ends_at ? `until ${fmtDate(g.ends_at)}` : "open-ended"}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
