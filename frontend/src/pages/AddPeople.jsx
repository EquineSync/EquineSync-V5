// FD-2026-10-05-48: barn management and trainers add people to their barn or
// program at any time, not only during setup. An invited account belongs to
// the inviting barn from the moment it accepts (FD-2026-10-05-47).
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Send, UserPlus } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, parseDate } from "../lib/api";
import useWorkspaceEditor from "../hooks/useWorkspaceEditor";
import CareEditorStatus from "../components/CareEditorStatus";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { ADMIN_ROLES } from "../lib/permissions";
import { sendAgainNote, useRecheckAt } from "../lib/sendAgainAfter";
import { sendFailed, useReloadAfterSend } from "../lib/inviteSends";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ink focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";
const CLIENT_ROLES = [
  { v: "horse_owner", l: "Horse owner" },
  { v: "parent", l: "Parent or guardian" },
  { v: "rider", l: "Rider" },
];
const STAFF_ROLES = [
  { v: "trainer", l: "Trainer" },
  { v: "groom", l: "Groom" },
  { v: "working_student", l: "Working student" },
  { v: "barn_manager", l: "Barn manager" },
  { v: "veterinarian", l: "Veterinarian" },
  { v: "farrier", l: "Farrier" },
];
const TONE = { pending: "warning", accepted: "success", revoked: "neutral", expired: "neutral", declined: "neutral" };
const label = (v) => String(v || "").replace(/_/g, " ");
// FF-04-R001: the server's "revoked" is what Withdraw does, so the row says so in the button's own word.
const STATUS_WORDS = { revoked: "withdrawn" };
// Founder, 24 Dec 2026 (guardian_first_joins): a minor's accept waiting for a parent or guardian. One a parent or
// guardian declined reads "declined" (its status). The barn isn't told who answered, or why.
export const AWAITING_GUARDIAN = "awaiting guardian";
// FF-04-R001 (IDENTITY_FEATURES=invite_checks): what a pending invitation still needs before the invitee joins, as the
// server names it (GET /invites remaining_checks). A check not named here is left out. The words as approved in the
// product answer of 29 Dec 2026 (8175279150, card 3): no date-of-birth item, since one would tell whoever sent the
// invitation whether the address has an account.
const REMAINING_CHECK_WORDS = {
  terms: "their agreement to the Terms of Service and Privacy Policy",
  guardian: "a parent or guardian's agreement",
  expired: "a new link (use Send Again)",
};
export const remainingChecksWords = (checks) => {
  const named = (Array.isArray(checks) ? checks : []).map((c) => REMAINING_CHECK_WORDS[c]).filter(Boolean);
  if (!named.length) return null;
  const list = named.length === 1 ? named[0] : `${named.slice(0, -1).join(", ")} and ${named[named.length - 1]}`;
  return `Still needed: ${list}.`;
};
const statusWord = (status) => STATUS_WORDS[status] || label(status);
export const rolesFor = (role) => (role === "trainer" ? CLIENT_ROLES : [...CLIENT_ROLES, ...STAFF_ROLES]);

export default function AddPeople() {
  const { user } = useAuth();
  const isTrainer = user?.role === "trainer";
  const roles = rolesFor(user?.role);
  const blank = { full_name: "", email: "", role: "horse_owner", message: "" };
  const [form, setForm] = useState(blank);
  const [invites, setInvites] = useState([]);
  // A completed action reads every editor's version before the list (the hook reads its own first), so neither base is
  // newer than the invitations shown: a change landing in between is refused, never acted on unseen.
  const editor = useWorkspaceEditor({ adapter: "workspace_invite", form, setForm, emptyForm: blank, label: "Invite a person",
    onLock: () => setInvites([]), onSuccess: async result => { toast.success(result.mail_status === "saved" ? "Invitation saved" : `Invitation prepared · ${result.mail_status === "unknown" ? "email delivery not confirmed" : `email ${result.mail_status || "status unavailable"}`}`); await actionEditor.refreshSource(); await load(); reloadAfterSend(); },
    // A create refused before anything was written (R1: the daily invitation mail limit): the form is released with the
    // typed name and address kept, and both editors' versions and the list are read again so the next action works.
    onRejected: async () => { await editor.refreshSource(); await actionEditor.refreshSource(); await load(); } });
  const [actionForm, setActionForm] = useState({target_id:""});
  const actionEditor = useWorkspaceEditor({ adapter: "workspace_invite_action", form: actionForm, setForm: setActionForm, emptyForm: {target_id:""}, label: "Invitation action", onSuccess: async () => { await editor.refreshSource(); await load(); reloadAfterSend(); },
    // Released (nothing was saved), usually because the list changed: read both editors' versions, then the list, so
    // the next action of either kind works from what is shown.
    onRejected: async () => { await actionEditor.refreshSource(); await editor.refreshSource(); await load(); } });
  const busy = editor.busy || actionEditor.busy;
  const {capture, requestConfig} = editor;

  useRecheckAt(invites.map(inv => (inv.status === "pending" ? inv.mail_available_at : null)));
  const listRead = useRef(0);   // only the newest read of the list is shown (a slower, older one never brings a row back)
  const load = useCallback(async () => { const current = capture(); const read = ++listRead.current; const newest = () => current() && read === listRead.current; try { const r = await api.get("/invites", requestConfig); if(newest()) setInvites(Array.isArray(r.data) ? r.data : []); } catch { if(newest()) setInvites([]); } }, [capture, requestConfig]);
  const reloadAfterSend = useReloadAfterSend(load);   // a send settles after the answer: show a real failure
  useEffect(() => { load(); }, [load]);

  const send = async e => {
    e.preventDefault();
    await editor.execute("create", {full_name:form.full_name.trim() || null,email:form.email.trim(),role:form.role,message:form.message.trim() || null});
  };
  const resend = async inv => { await actionEditor.execute("resend", {target_id:inv.id}); };
  const revoke = async inv => {
    if (!window.confirm(`Withdraw the invitation to ${inv.email}?`)) return;
    await actionEditor.execute("revoke", {target_id:inv.id});
  };

  return (
    <div data-testid="add-people-page">
      <PageHeader eyebrow="People" title="Add People"
        subtitle={isTrainer
          ? "Invite the owners, parents and riders you work with. They join this barn under your program as soon as they accept."
          : "Invite owners, parents, riders and staff at any time. Each person joins this barn as soon as they accept; nobody has to sign up separately."} />

      {ADMIN_ROLES.includes(user?.role) && (
        <p className="text-sm text-equine-inkMuted mb-4" data-testid="add-people-staff-link">
          Already on your staff? Manage them on <Link to="/staff" className="underline">Staff</Link>.
        </p>
      )}

      <Card data-testid="add-people-form-card">
        <h3 className="font-display text-2xl text-equine-ink flex items-center gap-2"><UserPlus className="w-5 h-5 text-equine-lilac" /> Send an Invitation</h3>
        <CareEditorStatus editor={editor} />
        <CareEditorStatus editor={actionEditor} />
        <form onSubmit={send} className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-3">
          <label className="block"><div className="label-eyebrow mb-1.5">Name</div>
            <input disabled={editor.disabled} value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} className={input} data-testid="add-people-name" /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Email</div>
            <input type="email" required disabled={editor.disabled} value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} className={input} data-testid="add-people-email" /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Joins as</div>
            <select disabled={editor.disabled} value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className={input} data-testid="add-people-role">
              {roles.map((r) => <option key={r.v} value={r.v}>{r.l}</option>)}
            </select></label>
          <label className="block md:col-span-3"><div className="label-eyebrow mb-1.5">A note to include (optional)</div>
            <input disabled={editor.disabled} value={form.message} onChange={(e) => setForm({ ...form, message: e.target.value })} maxLength={500} className={input} data-testid="add-people-message" /></label>
          <div className="md:col-span-3 flex items-center justify-between gap-3 flex-wrap">
            <div className="text-sm text-equine-inkMuted max-w-xl">
              {isTrainer ? "Staff are invited by barn management." : "A person who already has an account in another barn keeps it; they are added here alongside it."}
            </div>
            <button type="submit" disabled={!form.email.trim() || busy || editor.disabled} className="btn-primary inline-flex items-center gap-2 disabled:opacity-40" data-testid="add-people-send">
              <Send className="w-4 h-4" /> {busy ? "Sending…" : "Send Invitation"}
            </button>
          </div>
        </form>

      </Card>

      <Card className="mt-6" data-testid="add-people-list-card">
        <h3 className="font-display text-2xl text-equine-ink">{isTrainer ? "Invitations I Sent" : "Invitations"}</h3>
        {invites.length === 0 && <div className="text-sm text-equine-inkMuted mt-3" data-testid="add-people-empty">No invitations yet.</div>}
        {invites.map((inv) => { const later = sendAgainNote(inv.mail_available_at); return (
          <div key={inv.id} className="py-2.5 hairline flex items-center justify-between gap-3 flex-wrap" data-testid={`add-people-invite-${inv.id}`}>
            <div className="text-[15px] text-equine-ink">
              {inv.full_name || inv.email} <span className="text-equine-inkMuted text-sm">· {label(inv.role)} · {inv.email} · sent {fmtDate(inv.created_at)}{inv.invited_by_name ? ` by ${inv.invited_by_name}` : ""}
                {/* FF-04-R001: a pending invitation's link stops working at expires_at (routes/invites.py); Send Again sets a new
                    one. The row stays pending until someone opens the link, so a passed deadline reads "expired". */}
                {inv.status === "pending" && inv.expires_at && <span data-testid={`add-people-expires-${inv.id}`}> · {parseDate(inv.expires_at) < new Date() ? "expired" : "expires"} {fmtDate(inv.expires_at)}</span>}</span>
              {inv.status === "pending" && remainingChecksWords(inv.remaining_checks) && (
                <div className="text-sm text-equine-inkMuted mt-0.5" data-testid={`add-people-remaining-${inv.id}`}>
                  {remainingChecksWords(inv.remaining_checks)}
                </div>
              )}
              {inv.status === "pending" && sendFailed(inv) && (
                <div className="text-sm text-equine-clay mt-0.5" data-testid={`add-people-not-delivered-${inv.id}`}>
                  Not delivered. Check the email address, then use Send Again.
                </div>
              )}
            </div>
            <div className="flex items-center gap-2">
              {inv.status === "pending" && inv.awaiting_guardian === true
                ? <StatusPill tone="warning" data-testid={`add-people-awaiting-guardian-${inv.id}`}>{AWAITING_GUARDIAN}</StatusPill>
                : <StatusPill tone={TONE[inv.status] || "neutral"}>{statusWord(inv.status)}</StatusPill>}
              {inv.status === "pending" && (
                <>
                  {later && <span className="text-sm text-equine-inkMuted" data-testid={`add-people-send-again-after-${inv.id}`}>{later}</span>}
                  <button type="button" disabled={actionEditor.disabled || Boolean(later)} onClick={() => resend(inv)} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`add-people-resend-${inv.id}`}>Send Again</button>
                  <button type="button" disabled={actionEditor.disabled} onClick={() => revoke(inv)} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`add-people-revoke-${inv.id}`}>Withdraw</button>
                </>
              )}
            </div>
          </div>
        ); })}
      </Card>
    </div>
  );
}
