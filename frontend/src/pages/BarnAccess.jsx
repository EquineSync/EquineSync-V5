// FD-2026-10-02-44: a public signup creates its own barn or asks to join an
// established one. Nothing about a barn is visible until its management
// approves; the search shows names only.
import React, { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Building2, Search } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { SETUP_ROUTE } from "../lib/roleLanding";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
const TONE = { pending: "warning", approved: "success", declined: "neutral", withdrawn: "neutral" };
const STATUS = { pending: "Waiting for the barn", approved: "Approved", declined: "Declined", withdrawn: "Withdrawn" };
const label = (v) => String(v || "").replace(/_/g, " ");

export default function BarnAccess() {
  const navigate = useNavigate();
  const { user, refreshMe } = useAuth();
  const [access, setAccess] = useState(null);
  const [name, setName] = useState("");
  const [kind, setKind] = useState("boarding");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => api.get("/barn-access").then((r) => setAccess(r.data)).catch(() => setAccess(null)), []);
  useEffect(() => { load(); }, [load]);
  if (!access) return null;

  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);
  const create = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      await api.post("/barn-access/create", { name: name.trim(), facility_type: kind });
      toast.success("Your barn is created");
      if (typeof refreshMe === "function") await refreshMe();
      navigate(SETUP_ROUTE);
    } catch (err) { fail(err, "Could not create the barn"); }
    finally { setBusy(false); }
  };
  const search = async (e) => {
    e.preventDefault();
    try { const r = await api.get("/barn-access/barns", { params: { q: query.trim() } }); setResults(Array.isArray(r.data) ? r.data : []); }
    catch (err) { fail(err, "Could not search"); }
  };
  const ask = async (barn) => {
    try { await api.post("/barn-access/requests", { barn_id: barn.id, message: message.trim() || null }); toast.success(`Request sent to ${barn.name}`); setResults(null); setQuery(""); setMessage(""); load(); }
    catch (err) { fail(err, "Could not send the request"); }
  };
  const withdraw = async (req) => {
    try { await api.post(`/barn-access/requests/${req.id}/withdraw`, {}); load(); }
    catch (err) { fail(err, "Could not withdraw"); }
  };

  return (
    <div data-testid="barn-access-page">
      <PageHeader eyebrow="Your barn" title={access.barn ? access.barn.name : "Create a barn or join one"}
        subtitle={access.barn ? "This account belongs to this barn." : "Your account is on its own until you create a barn or a barn accepts your request to join. Nothing you enter is visible to anyone else in the meantime."} />

      {access.can_create_barn && (
        <Card data-testid="barn-access-create">
          <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Building2 className="w-5 h-5 text-equine-lilac" /> Create my barn</h3>
          <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">You become the barn's manager and set it up from there. You can invite staff, owners and riders once it exists.</p>
          <form onSubmit={create} className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
            <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Barn name</div>
              <input value={name} onChange={(e) => setName(e.target.value)} className={input} data-testid="barn-access-name" /></label>
            <label className="block"><div className="label-eyebrow mb-1.5">Type</div>
              <select value={kind} onChange={(e) => setKind(e.target.value)} className={input} data-testid="barn-access-type">
                {access.facility_types.map((t) => <option key={t} value={t}>{label(t)}</option>)}
              </select></label>
            <div className="md:col-span-3 flex justify-end"><button type="submit" disabled={name.trim().length < 2 || busy} className="btn-primary disabled:opacity-40" data-testid="barn-access-create-submit">Create barn</button></div>
          </form>
        </Card>
      )}

      {access.can_request_to_join && (
        <Card className="mt-6" data-testid="barn-access-join">
          <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Search className="w-5 h-5 text-equine-lilac" /> Ask to join a barn</h3>
          <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">Search by the barn's name. The barn's management approves or declines; you join as {label(user?.role) || "a member"} only once they approve.</p>
          <form onSubmit={search} className="mt-4 flex gap-2 flex-wrap items-end">
            <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Barn name (3 letters or more)</div>
              <input value={query} onChange={(e) => setQuery(e.target.value)} className={input} data-testid="barn-access-query" /></label>
            <button type="submit" disabled={query.trim().length < 3} className="btn-secondary disabled:opacity-40" data-testid="barn-access-search">Search</button>
          </form>
          {results && results.length === 0 && <div className="text-[13px] text-equine-platinum/60 mt-3" data-testid="barn-access-none">No barn found by that name. Check the spelling, or ask the barn to send you an invitation.</div>}
          {results && results.length > 0 && (
            <div className="mt-3">
              <label className="block mb-2"><div className="label-eyebrow mb-1.5">A note for the barn (optional)</div>
                <input value={message} onChange={(e) => setMessage(e.target.value)} maxLength={500} className={input} data-testid="barn-access-message" /></label>
              {results.map((b) => (
                <div key={b.id} className="py-2.5 hairline flex items-center justify-between gap-3" data-testid={`barn-access-result-${b.id}`}>
                  <div className="text-[14px] text-equine-ivory">{b.name}{b.facility_type ? <span className="text-equine-platinum/55 text-[12.5px]"> · {label(b.facility_type)}</span> : null}</div>
                  <button type="button" onClick={() => ask(b)} className="btn-primary !py-1.5 !px-3 text-[12.5px]" data-testid={`barn-access-ask-${b.id}`}>Ask to join</button>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}

      {!access.barn && !access.can_create_barn && !access.can_request_to_join && (
        <Card data-testid="barn-access-invite-only"><p className="text-equine-silver/80 text-[14px]">This kind of account joins a barn by the barn's own invitation. Ask the barn to invite you by email.</p></Card>
      )}

      {access.requests.length > 0 && (
        <Card className="mt-6" data-testid="barn-access-requests">
          <h3 className="font-display text-2xl text-equine-ivory">My requests</h3>
          {access.requests.map((r) => (
            <div key={r.id} className="py-2.5 hairline flex items-center justify-between gap-3 flex-wrap" data-testid={`barn-access-request-${r.id}`}>
              <div className="text-[13.5px] text-equine-platinum/85">{r.barn_name}{r.decline_reason ? <span className="text-equine-platinum/55"> · {r.decline_reason}</span> : null}</div>
              <div className="flex items-center gap-2">
                <StatusPill tone={TONE[r.status] || "neutral"}>{STATUS[r.status] || r.status}</StatusPill>
                {r.status === "pending" && <button type="button" onClick={() => withdraw(r)} className="btn-secondary !py-1.5 !px-3 text-[12.5px]" data-testid={`barn-access-withdraw-${r.id}`}>Withdraw</button>}
              </div>
            </div>
          ))}
        </Card>
      )}
    </div>
  );
}
