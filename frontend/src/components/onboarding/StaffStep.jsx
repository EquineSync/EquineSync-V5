import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { toast } from "sonner";
import { StatusPill } from "../Primitives";
import {
  Send, Trash2, AlertTriangle, Copy, X,
} from "lucide-react";
import { Field, Select } from "./FormPrimitives";
import { UsageMeter } from "../UsageMeter";
import PrivacyNudge from "../PrivacyNudge";
import { inviteLimitWords, sendAgainNote, useRecheckAt } from "../../lib/sendAgainAfter";
import { CsvImportPanel } from "./RecordsStep";
import useOperationalRecovery from "../../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./OperationalRecoveryStatus";
import { useReloadAfterSend } from "../../lib/inviteSends";

const ROLE_OPTIONS = [
  { v: "barn_manager",    l: "Barn Manager" },
  { v: "trainer",         l: "Trainer" },
  { v: "groom",           l: "Groom" },
  { v: "working_student", l: "Working Student" },
  { v: "horse_owner",     l: "Horse Owner" },
  { v: "parent",          l: "Parent / Guardian" },
  { v: "veterinarian",    l: "Veterinarian" },
  { v: "farrier",         l: "Farrier" },
  { v: "admin",           l: "Barn Admin" },
];

// "saved": with C47's minor sender policy on, every invitation that did not fail reads the same (core/invite_holds).
const deliveryDescription = status => status === "saved" ? "Invitation saved."
  : status === "sent" ? "Email provider accepted the send; recipient receipt is not confirmed."
  : status === "error" || status === "failed" ? "Email sending failed. Review the invitation before using Resend."
    : status === "dev_logged" || status === "sandbox" ? "Email was not sent. Use Resend to request delivery or obtain an available private link."
      : status === "queued" ? "Email sending is queued." : "Email delivery is not confirmed.";

const StaffStep = ({ onAnyChange }) => {
  const [invites, setInvites] = useState([]);
  const [form, setForm] = useState({ email: "", full_name: "", role: "trainer" });
  const [lastDevLink, setLastDevLink] = useState(null);
  const [usage, setUsage] = useState(null);
  const usageRef = useRef(null);

  const loadRef = useRef(null);
  const actionGate = useRef(false);
  const [loaded, setLoaded] = useState(false);
  const editor = useOperationalRecovery({ adapter: "onboarding_staff", action: "staff-invite", form, setForm,
    emptyForm: { email: "", full_name: "", role: "trainer" }, label: "Team invitation",
    onLock: () => { setInvites([]); setLastDevLink(null); setLoaded(false); setUsage(null); },
    onSuccess: async (result) => {
      setLastDevLink(null);
      const status = result.mail_status;
      const message = status === "saved" ? "Invitation saved." : `Invitation recorded. ${deliveryDescription(status)}`;
      if (["failed", "error", "dev_logged", "sandbox"].includes(status)) editor.setError(message); else toast.success(message);
      await Promise.all([loadRef.current?.(), usageRef.current?.()]);
      reloadAfterSend();   // a send settles after the answer (C47): the list then shows a real failure
    },
  });
  const { capture, requestConfig } = editor;
  useRecheckAt(invites.map(iv => (iv.status === "pending" ? iv.mail_available_at : null)));
  const listRead = useRef(0);   // only the newest read of the list is shown (a slower, older one never brings a row back)
  const load = useCallback(async () => {
    const current = capture();
    const read = ++listRead.current;
    const newest = () => current() && read === listRead.current;
    try { const r = await api.get("/invites", requestConfig); if (newest()) { setInvites(r.data); setLoaded(true); } }
    catch { if (newest()) { setLoaded(false); editor.setError("Invitations could not be loaded. Reopen this step to refresh the list."); } }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capture, requestConfig]);
  loadRef.current = load;
  const reloadAfterSend = useReloadAfterSend(load);
  const loadUsage = useCallback(async () => {
    const current = capture();
    try { const r = await api.get("/billing/usage", requestConfig); if (current()) setUsage(r.data && !Array.isArray(r.data) ? r.data : null); }
    catch { if (current()) setUsage(null); }
  }, [capture, requestConfig]);
  usageRef.current = loadUsage;
  useEffect(() => { load(); loadUsage(); }, [load, loadUsage]);
  const submit = async (e) => {
    e.preventDefault();
    if (!form.email || !form.role) { editor.setError("Email and role required"); return; }
    await editor.submit(form);
  };
  const resend = async (id) => {
    if (actionGate.current || editor.disabled || !window.confirm("Send this invitation again?")) return;
    actionGate.current = true; const current = capture();
    try {
      const r = await api.post(`/invites/${id}/resend`, {}, requestConfig);
      if (!current()) return;
      toast.message(deliveryDescription(r.data.sends?.[r.data.sends.length - 1]?.status));
      setLastDevLink(r.data.dev_accept_url ? { url: r.data.dev_accept_url, email: r.data.email } : null);
      await load();
      reloadAfterSend();
    } catch (err) { if (current()) editor.setError(inviteLimitWords(err) || "Reminder delivery could not be confirmed. Check the recipient before manually trying again."); }
    finally { if (current()) actionGate.current = false; }
  };
  const revoke = async (id) => {
    if (actionGate.current || editor.disabled || !window.confirm("Revoke this invitation?")) return;
    actionGate.current = true; const current = capture();
    try { await api.post(`/invites/${id}/revoke`, {}, requestConfig); if (current()) { toast.success("Invitation revoked"); await load(); } }
    catch { if (current()) editor.setError("Revocation could not be confirmed. Refresh the invitation list before trying again."); }
    finally { if (current()) actionGate.current = false; }
  };

  const copy = (text) => { navigator.clipboard?.writeText(text); toast.success("Link copied"); };

  return (
    <div data-testid="step-staff">
      <p className="text-equine-inkMuted text-[14px] mb-5">
        Invite barn managers, trainers, grooms, vets, parents and owners. Each invitee receives a private accept link to set their password — no separate signup required.
        Roles with setup permissions (Owner / Barn Manager) will be guided through this setup automatically on first login.
      </p>

      {/* Phase 15.F — soft-warn staff-seats meter. Hidden for unlimited
          plans and non-`barn:manage` users by the meter itself. */}
      {usage && !editor.locked && (
        <div className="mb-5" data-testid="staff-invite-usage-card-wrap">
          <UsageMeter usage={usage} kind="users" variant="card" />
        </div>
      )}

      <PrivacyNudge context="invite" className="mb-4" />

      {/* G1 WS-D5: a roster CSV creates pending invitations without sending
          anything; each one goes out from the list below with Resend. */}
      <CsvImportPanel kind="staff" label="team invitations" onImported={load} onAnyChange={onAnyChange} />

      <OperationalRecoveryStatus editor={editor} />
      <form onSubmit={submit} className="mb-4">
        <fieldset disabled={editor.disabled} className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Field label="Full name" value={form.full_name}
               onChange={(v) => setForm({ ...form, full_name: v })}
               testid="staff-name" placeholder="Staff name" />
        <Field label="Email" type="email" value={form.email}
               onChange={(v) => setForm({ ...form, email: v })}
               testid="staff-email" placeholder="staff@…" />
        <Select label="Role" value={form.role}
                onChange={(v) => setForm({ ...form, role: v })}
                testid="staff-role" options={ROLE_OPTIONS} />
        <div className="md:col-span-3">
          <button disabled={editor.disabled} className="btn-primary inline-flex items-center gap-2" data-testid="staff-invite">
            <Send className="w-4 h-4" /> {editor.busy ? "Sending…" : "Send invitation"}
          </button>
        </div>
        </fieldset>
      </form>

      {lastDevLink && (
        <div className="mb-5 p-4 rounded-xl bg-equine-amber/10 border border-equine-amber/40" data-testid="dev-link-banner">
          <div className="flex items-start gap-3">
            <AlertTriangle className="w-4 h-4 text-equine-clay mt-0.5 flex-shrink-0" />
            <div className="flex-1 min-w-0">
              <div className="text-[12.5px] text-equine-clay font-medium mb-1">Invite link available</div>
              <div className="text-[12px] text-equine-inkMuted mb-2">
                Email delivery is not available for this invite. Copy this secure accept link and share it directly with{" "}
                <strong className="text-equine-ivory">{lastDevLink.email}</strong>:
              </div>
              <div className="flex items-center gap-2">
                <code className="flex-1 truncate bg-equine-card px-3 py-2 rounded-lg text-[11.5px] text-equine-ink font-mono">
                  {lastDevLink.url}
                </code>
                <button onClick={() => copy(lastDevLink.url)} className="btn-secondary !py-1.5 !px-3 text-[12px] inline-flex items-center gap-1">
                  <Copy className="w-3.5 h-3.5" /> Copy
                </button>
              </div>
            </div>
            <button onClick={() => setLastDevLink(null)} className="text-equine-inkMuted hover:text-equine-ivory">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>
      )}

      <div className="label-eyebrow mb-2">Invitations · {loaded ? invites.length : "unavailable"}</div>
      <div className="space-y-2">
        {loaded && invites.length === 0 && <div className="text-equine-inkMuted text-sm py-3">No invitations yet.</div>}
        {invites.map((iv) => {
          const later = iv.status === "pending" ? sendAgainNote(iv.mail_available_at) : null;
          const tone = iv.status === "accepted" ? "success"
            : iv.status === "revoked" || iv.status === "expired" ? "neutral"
            : "info";
          return (
            <div key={iv.id} className="flex items-center gap-3 py-3 px-4 rounded-lg bg-equine-soft border border-equine-graphite/40">
              <div className="flex-1 min-w-0">
                <div className="text-equine-silver text-[13.5px] truncate">{iv.full_name || iv.email}</div>
                <div className="text-[11.5px] text-equine-inkMuted capitalize truncate">
                  {iv.role.replace("_", " ")} · {iv.email}
                </div>
                <div className="text-xs text-equine-inkMuted mt-1">{deliveryDescription(iv.sends?.[iv.sends.length - 1]?.status)}</div>
                {later && <div className="text-xs text-equine-inkMuted mt-1" data-testid={`invite-send-again-after-${iv.id}`}>{later}</div>}
              </div>
              <StatusPill tone={tone}>{iv.status}</StatusPill>
              {iv.status === "pending" && (
                <>
                  <button disabled={editor.disabled || Boolean(later)} onClick={() => resend(iv.id)} data-testid={`invite-resend-${iv.id}`}
                          className="text-equine-inkMuted hover:text-equine-ink p-1.5" title={later || "Resend"}>
                    <Send className="w-4 h-4" />
                  </button>
                  <button disabled={editor.disabled} onClick={() => revoke(iv.id)} data-testid={`invite-revoke-${iv.id}`}
                          className="text-equine-inkMuted hover:text-equine-clay p-1.5" title="Revoke">
                    <Trash2 className="w-4 h-4" />
                  </button>
                </>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
};

export default StaffStep;
