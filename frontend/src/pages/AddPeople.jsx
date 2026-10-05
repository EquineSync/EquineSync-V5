// FD-2026-10-05-48: barn management and trainers add people to their barn or
// program at any time, not only during setup. An invited account belongs to
// the inviting barn from the moment it accepts (FD-2026-10-05-47).
import React, { useCallback, useEffect, useState } from "react";
import { Send, UserPlus } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader, StatusPill } from "../components/Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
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
const TONE = { pending: "warning", accepted: "success", revoked: "neutral", expired: "neutral" };
const label = (v) => String(v || "").replace(/_/g, " ");
export const rolesFor = (role) => (role === "trainer" ? CLIENT_ROLES : [...CLIENT_ROLES, ...STAFF_ROLES]);

export default function AddPeople() {
  const { user } = useAuth();
  const isTrainer = user?.role === "trainer";
  const roles = rolesFor(user?.role);
  const blank = { full_name: "", email: "", role: "horse_owner", message: "" };
  const [form, setForm] = useState(blank);
  const [invites, setInvites] = useState([]);
  const [busy, setBusy] = useState(false);
  const [devLink, setDevLink] = useState(null);

  const load = useCallback(() => api.get("/invites").then((r) => setInvites(Array.isArray(r.data) ? r.data : [])).catch(() => setInvites([])), []);
  useEffect(() => { load(); }, [load]);

  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);
  const send = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      const r = await api.post("/invites", { full_name: form.full_name.trim() || null, email: form.email.trim(), role: form.role, message: form.message.trim() || null });
      toast.success(`Invitation sent to ${form.email.trim()}`);
      setDevLink(r.data?.dev_accept_url ? { url: r.data.dev_accept_url, email: form.email.trim() } : null);
      setForm(blank); load();
    } catch (err) { fail(err, "Could not send the invitation"); }
    finally { setBusy(false); }
  };
  const resend = async (inv) => {
    try { await api.post(`/invites/${inv.id}/resend`, {}); toast.success("Sent again"); load(); }
    catch (err) { fail(err, "Could not resend"); }
  };
  const revoke = async (inv) => {
    if (!window.confirm(`Withdraw the invitation to ${inv.email}?`)) return;
    try { await api.post(`/invites/${inv.id}/revoke`, {}); toast.success("Invitation withdrawn"); load(); }
    catch (err) { fail(err, "Could not withdraw"); }
  };

  return (
    <div data-testid="add-people-page">
      <PageHeader eyebrow="People" title="Add people"
        subtitle={isTrainer
          ? "Invite the owners, parents and riders you work with. They join this barn under your program as soon as they accept."
          : "Invite owners, parents, riders and staff at any time. Each person joins this barn as soon as they accept; nobody has to sign up separately."} />

      <Card data-testid="add-people-form-card">
        <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><UserPlus className="w-5 h-5 text-equine-lilac" /> Send an invitation</h3>
        <form onSubmit={send} className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-3">
          <label className="block"><div className="label-eyebrow mb-1.5">Name</div>
            <input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} className={input} data-testid="add-people-name" /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Email</div>
            <input type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} className={input} data-testid="add-people-email" /></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Joins as</div>
            <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} className={input} data-testid="add-people-role">
              {roles.map((r) => <option key={r.v} value={r.v}>{r.l}</option>)}
            </select></label>
          <label className="block md:col-span-3"><div className="label-eyebrow mb-1.5">A note to include (optional)</div>
            <input value={form.message} onChange={(e) => setForm({ ...form, message: e.target.value })} maxLength={500} className={input} data-testid="add-people-message" /></label>
          <div className="md:col-span-3 flex items-center justify-between gap-3 flex-wrap">
            <div className="text-[12.5px] text-equine-platinum/60 max-w-xl">
              {isTrainer ? "Staff are invited by barn management." : "A person who already has an account in another barn keeps it; they are added here alongside it."}
            </div>
            <button type="submit" disabled={!form.email.trim() || busy} className="btn-primary inline-flex items-center gap-2 disabled:opacity-40" data-testid="add-people-send">
              <Send className="w-4 h-4" /> {busy ? "Sending…" : "Send invitation"}
            </button>
          </div>
        </form>
        {devLink && (
          <div className="mt-3 text-[12.5px] text-equine-platinum/70 break-all" data-testid="add-people-dev-link">
            No mail service here, so the accept link for {devLink.email} is: {devLink.url}
          </div>
        )}
      </Card>

      <Card className="mt-6" data-testid="add-people-list-card">
        <h3 className="font-display text-2xl text-equine-ivory">{isTrainer ? "Invitations I sent" : "Invitations"}</h3>
        {invites.length === 0 && <div className="text-[12.5px] text-equine-platinum/55 mt-3" data-testid="add-people-empty">No invitations yet.</div>}
        {invites.map((inv) => (
          <div key={inv.id} className="py-2.5 hairline flex items-center justify-between gap-3 flex-wrap" data-testid={`add-people-invite-${inv.id}`}>
            <div className="text-[13.5px] text-equine-platinum/85">
              {inv.full_name || inv.email} <span className="text-equine-platinum/55 text-[12.5px]">· {label(inv.role)} · {inv.email} · sent {fmtDate(inv.created_at)}{inv.invited_by_name ? ` by ${inv.invited_by_name}` : ""}</span>
            </div>
            <div className="flex items-center gap-2">
              <StatusPill tone={TONE[inv.status] || "neutral"}>{label(inv.status)}</StatusPill>
              {inv.status === "pending" && (
                <>
                  <button type="button" onClick={() => resend(inv)} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`add-people-resend-${inv.id}`}>Send again</button>
                  <button type="button" onClick={() => revoke(inv)} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`add-people-revoke-${inv.id}`}>Withdraw</button>
                </>
              )}
            </div>
          </div>
        ))}
      </Card>
    </div>
  );
}
