import useCareEditor from "../hooks/useCareEditor";
import useBarnCreation from "../hooks/useBarnCreation";
import CareEditorStatus from "../components/CareEditorStatus";
// FD-2026-10-02-44: a public signup creates its own barn or joins one. Founder, 15 Nov 2026 (21n): "No profile type may
// ask to join a barn. Invites work one way and that is the originate from the barn". The server no longer offers
// asking (can_request_to_join is false for every role), so the Ask to join card below never shows; an old request can
// still be withdrawn here.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Building2, Search } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { SETUP_ROUTE } from "../lib/roleLanding";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";
const TONE = { pending: "warning", approved: "success", declined: "neutral", withdrawn: "neutral" };
const STATUS = { pending: "Waiting for the barn", approved: "Approved", declined: "Declined", withdrawn: "Withdrawn" };
const label = (v) => String(v || "").replace(/_/g, " ");

const notReleased=receipt=>!(receipt.state==="rejected"&&receipt.rejection_code==="module_action_not_applied");
// The page's editors lock for good when the signed-in account's identity changes under them (the person, the barn,
// the role: hooks/useOperationalRecovery.js useOperationalContext), and clear what the page shows. That happens
// here by design: a refused creation reads the account again, and a created barn moves the account into it. So the
// page is keyed by that same identity and starts again for the account as it now is, as leaving and opening it
// again would. Without this a refused creation left it blank, and a created barn left it blank until the
// account was taken to the barn's setup.
const identityOf = (user) => JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null, user?.role, user?.platform_role]);
export default function BarnAccess() {
  const { user } = useAuth();
  return <BarnAccessPage key={identityOf(user)} />;
}
function BarnAccessPage() {
  const navigate = useNavigate();
  const { user, refreshMe } = useAuth();
  const [access, setAccess] = useState(null);
  const [name, setName] = useState("");
  const [kind, setKind] = useState("boarding");
  const [query, setQuery] = useState("");
  const searchGeneration = useRef(0);
  useEffect(() => () => { searchGeneration.current += 1; }, []);
  const [results, setResults] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [creationReceipts, setCreationReceipts] = useState([]);
  const editor = useCareEditor({name:"barn_join",subjectId:user?.id,enabled:access?.can_request_to_join===true||(access?.requests||[]).some(r=>r.status==="pending"),form:{query,message},setForm:saved=>{setQuery(saved.query||"");setMessage(saved.message||"");},label:"Join a facility",holdsInput:saved=>Boolean(saved.query?.trim()||saved.message?.trim()),onSuccess:(_result,action)=>{if(action==="request"){setResults(null);setQuery("");setMessage("");}return reread();},onLock:()=>{setAccess(null);setResults(null);setCreationReceipts([]);}});
  const read=editor.read;
  const creation = useBarnCreation({form:{name,kind},setForm:saved=>{setName(saved.name||"");setKind(saved.kind||"boarding");},enabled:access?.can_create_barn===true,onRefused:()=>refused(),onAccepted:async()=>{toast.success("Barn creation confirmed; original private input retained");if(typeof refreshMe==="function")await refreshMe();navigate(SETUP_ROUTE);}});

  const load = useCallback(() => read("/barn-access").then((r) => setAccess(r.data)).catch(() => setAccess(null)), [read]);
  // Every read after the first: what the account may do, read again after something changed (a join request sent
  // or withdrawn, a creation the server refused or released). If it fails the page keeps what it was showing; only
  // the first load leaves nothing to show when it fails.
  const reread = () => read("/barn-access").then((r) => setAccess(r.data)).catch(() => {});
  // A refused creation can mean the account itself has changed since the page loaded: its kind may no longer create a
  // barn, or its plan has lapsed (the server's 402). So the signed-in account is read again too. An account that must
  // now pay is taken to its Subscription page by the app's payment gate (components/PaymentGate.jsx); a failed read
  // of the account changes nothing here.
  const refused = async () => {
    if (typeof refreshMe === "function") { try { await refreshMe(); } catch { /* the page stays as it is */ } }
    await reread();
  };
  useEffect(() => { load(); read("/barn-access/creation-receipts").then(r=>setCreationReceipts(r.data.receipts||[])).catch(()=>{}); }, [load,read]);
  if (!access) return null;

  const fail = (err, fallback) => toast.error(err?.response?.data?.detail || fallback);
  const create = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      await creation.execute();
    } catch (err) { fail(err, "Could not create the barn"); }
    finally { setBusy(false); }
  };
  const search = async (e) => {
    e.preventDefault();
    const generation = ++searchGeneration.current;
    try { const r = await read("/barn-access/barns", { params: { q: query.trim() } }); if (generation === searchGeneration.current) setResults(Array.isArray(r.data) ? r.data : []); }
    catch (err) { if (generation === searchGeneration.current) fail(err, "Could not search"); }
  };
  const ask = async (barn) => {
    try { if (!await editor.execute("request", { barn_id: barn.id, message: message.trim() || null })) return; toast.success(`Request sent to ${barn.name}`); }
    catch (err) { fail(err, "Could not send the request"); }
  };
  const withdraw = async (req) => {
    try { await editor.execute("withdraw", { request_id: req.id }); }
    catch (err) { fail(err, "Could not withdraw"); }
  };

  return (
    <div data-testid="barn-access-page">
      <PageHeader eyebrow="Your barn" title={access.barn ? access.barn.name : "Create a barn or join one"}
        subtitle={access.barn ? "This account belongs to this barn." : "Your account is on its own until you create a barn or join one. Nothing you enter is visible to anyone else in the meantime."} />

      <CareEditorStatus editor={editor} />
      {/* A creation the server released (it says nothing was made) is not activity to wait on or to warn about. */}
      {creationReceipts.filter(notReleased).length>0 && <Card><h3>Facility creation activity</h3>{creationReceipts.filter(notReleased).map(receipt=><p key={receipt.request_id}>{receipt.state==="completed" ? "Creation confirmed. The original private input remains retained." : "Creation outcome is awaiting confirmation; do not create another facility."}</p>)}{access.barn&&creationReceipts.some(receipt=>receipt.state==="completed")&&<button type="button" className="btn-primary" onClick={()=>navigate(SETUP_ROUTE)}>Continue facility setup</button>}</Card>}
      {access.can_create_barn && (
        <Card data-testid="barn-access-create"><CareEditorStatus editor={creation} />
          <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Building2 className="w-5 h-5 text-equine-lilac" /> Create my barn</h3>
          <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">You become the barn's manager and set it up from there. You can invite staff, owners and riders once it exists.</p>
          <form onSubmit={create}><fieldset disabled={busy || creation.busy || creation.pending || creation.locked} className="mt-4 grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
            <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Barn name</div>
              <input value={name} onChange={(e) => setName(e.target.value)} className={input} data-testid="barn-access-name" /></label>
            <label className="block"><div className="label-eyebrow mb-1.5">Type</div>
              <select value={kind} onChange={(e) => setKind(e.target.value)} className={input} data-testid="barn-access-type">
                {access.facility_types.map((t) => <option key={t} value={t}>{label(t)}</option>)}
              </select></label>
            <div className="md:col-span-3 flex justify-end"><button type="submit" disabled={name.trim().length < 2 || busy || creation.disabled} className="btn-primary disabled:opacity-40" data-testid="barn-access-create-submit">Create barn</button></div>
          </fieldset></form>
        </Card>
      )}

      {access.can_request_to_join && (
        <Card className="mt-6" data-testid="barn-access-join">
          <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Search className="w-5 h-5 text-equine-lilac" /> Ask to join a barn</h3>
          <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">Search by the barn's name. The barn's management approves or declines; you join as {label(user?.role) || "a member"} only once they approve.</p>
          <fieldset disabled={editor.busy || editor.pending || editor.locked}><form onSubmit={search} className="mt-4 flex gap-2 flex-wrap items-end">
            <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Barn name (3 letters or more)</div>
              <input value={query} onChange={(e) => { searchGeneration.current += 1; setResults(null); setQuery(e.target.value); }} className={input} data-testid="barn-access-query" /></label>
            <button type="submit" disabled={query.trim().length < 3} className="btn-secondary disabled:opacity-40" data-testid="barn-access-search">Search</button>
          </form>
          {results && results.length === 0 && <div className="text-sm text-equine-inkMuted mt-3" data-testid="barn-access-none">No barn found by that name. Check the spelling, or ask the barn to send you an invitation.</div>}
          {results && results.length > 0 && (
            <div className="mt-3">
              <label className="block mb-2"><div className="label-eyebrow mb-1.5">A note for the barn (optional)</div>
                <input value={message} onChange={(e) => setMessage(e.target.value)} maxLength={500} className={input} data-testid="barn-access-message" /></label>
              {results.map((b) => (
                <div key={b.id} className="py-2.5 hairline flex items-center justify-between gap-3" data-testid={`barn-access-result-${b.id}`}>
                  <div className="text-[15px] text-equine-ivory">{b.name}{b.facility_type ? <span className="text-equine-inkMuted text-sm"> · {label(b.facility_type)}</span> : null}</div>
                  <button type="button" disabled={editor.disabled} onClick={() => ask(b)} className="btn-primary !py-1.5 !px-3 text-sm" data-testid={`barn-access-ask-${b.id}`}>Ask to join</button>
                </div>
              ))}
            </div>
          )}
          </fieldset>
        </Card>
      )}

      {access.cannot_create_barn_note && (
        <Card className={access.can_request_to_join ? "mt-6" : ""} data-testid="barn-access-cannot-create"><p className="text-equine-inkMuted text-[15px]">{access.cannot_create_barn_note}</p></Card>
      )}

      {!access.barn && !access.can_request_to_join && (
        <Card className={access.can_create_barn || access.cannot_create_barn_note ? "mt-6" : ""} data-testid="barn-access-invite-only"><p className="text-equine-inkMuted text-[15px]">{access.join_by_invitation_note || "This account joins a barn by the barn's own invitation. Ask the barn to invite you by email."}</p></Card>
      )}

      {access.requests.length > 0 && (
        <Card className="mt-6" data-testid="barn-access-requests">
          <h3 className="font-display text-2xl text-equine-ivory">My requests</h3>
          {access.requests.map((r) => (
            <div key={r.id} className="py-2.5 hairline flex items-center justify-between gap-3 flex-wrap" data-testid={`barn-access-request-${r.id}`}>
              <div className="text-[15px] text-equine-ink">{r.barn_name}{r.decline_reason ? <span className="text-equine-inkMuted"> · {r.decline_reason}</span> : null}
                {r.status === "pending" && r.approvable === false && <div className="text-sm text-equine-inkMuted mt-1" data-testid={`barn-access-request-note-${r.id}`}>{r.not_approvable_note}</div>}</div>
              <div className="flex items-center gap-2">
                <StatusPill tone={TONE[r.status] || "neutral"}>{STATUS[r.status] || r.status}</StatusPill>
                {r.status === "pending" && <button type="button" disabled={editor.disabled} onClick={() => withdraw(r)} className="btn-secondary !py-1.5 !px-3 text-sm" data-testid={`barn-access-withdraw-${r.id}`}>Withdraw</button>}
              </div>
            </div>
          ))}
        </Card>
      )}
    </div>
  );
}
