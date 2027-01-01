import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
// G1 WS-E (ES-FEAT-IDENTITY-012): delegation. Hand a named capability to a
// named barn member for a window, with a reason; revoke it early; see what
// has been delegated to you.
// FF-04-R004 PR 2: while the listing says acceptance_required (the server's
// IDENTITY_FEATURES=delegation_acceptance), a delegation is an offer the
// person it names accepts or declines here (a plain request: the editor layer
// serves only those who can delegate), and the card's copy says so. Whatever
// the switch, an offer not yet answered reads "offered, not answered", and the
// listing's can_withdraw offers Withdraw to the delegator or a manager (with
// the switch off, one can be left from a time it was on); an offer ended
// before it was answered (withdrawn, or by an account or staff end) reads
// "offer ended". An answer changes a row the editor reviews, so the current
// record is then fetched for review (useCareEditor.reviewSource with acceptIf).
// It quietly becomes the editor's baseline only if, when it arrives, nothing is
// typed and the editor is not busy (acceptIf, read from the card's state then:
// the acting lead's review on #1778, 30 Nov), and the hook finds the baseline
// unmoved since the fetch was asked for, no review open and no command pending.
// A grant or withdrawal draft started while the answer or that fetch was
// outstanding, or a restored draft with a field filled, keeps its baseline and
// sees the review; a newer baseline is never replaced by it; a review the
// person opened stays theirs to accept. In its offers-only form (Settings, for the
// roles that never had the card) it shows only while offers are on and the
// person has a delegation, and offers no Revoke, which those roles cannot use.
// The lead's hold on #1778 (6 Dec): only the newest read of the list updates it or its error state. An answer is
// unconfirmed from the moment it is sent until a read of the list asked for after it came back succeeds; until then
// its offer cannot be answered again. While any answer is unconfirmed, a read that fails (whichever read it is: the
// answer's own, a grant's or a withdrawal's reload, or Check again) keeps the last list, says it may be out of date,
// turns the list's actions off and offers a Check again that only reads the list. A refusal (a 4xx other than a
// timeout, 408, or a throttle, 429, which say nothing about access: the hold of 6 Dec, 09:40), a change of context or
// a lock clears the card, as before, but not the answers still to be confirmed. While an answer is on its way no
// other is sent. Clicks read whether an answer is on its way, and whether the list is unconfirmed, from a ref, as
// they are when the click lands; an answered offer is turned off by the render of the click that sent its answer.
// Limit 13 of #1778: the server applies an accepted capability at once, but screens gated on the signed-in user's
// delegated_capabilities read it from /auth/me. So once an accept is saved, or may have been (no response came back,
// or a 5xx), or is answered 409 (the route's answer when the offer is no longer awaiting an answer, as when it was
// accepted on another tab or device, and when it has lapsed or can no longer be accepted, which the card does not
// tell apart: one read more than needed), the card has AuthContext read the signed-in user again (refreshMe, which
// keeps nothing read for a session that has since changed). A decline, an accept refused with any other 4xx, an
// offer and a withdrawal change nothing that user holds. That read comes first, and the card's own reads (the list,
// and the record when the answer may have been saved) only once it is done: the client refuses the response to any
// request sent before the session's identity version moves, and a read of the signed-in user moves it. Until it is
// done no other answer can be sent. The client has no timeout, so the card waits for that read ME_WAIT_MS at most,
// then reads the list anyway, and answers come back on. A second accept then starts its own read while the first is
// still out, and refreshMe drops the one of the two that lands second, as read under an identity version since moved
// (the lead's B04 on #1870). refreshMe returns the user when it applies a read, and null when it drops one or the read
// fails. Once the newest read the card started is applied, the accepts go on at once: an older read landing after it
// is dropped and can refuse nothing. Otherwise, once every read the card started is done, if one was started while
// another was out, the card reads the signed-in user once more, alone, so that no read the card had out can drop it (a
// later accept's read can, and is then the newest; another refreshMe caller, or a new card, still can): only for the
// account and barn the newest was started in (refreshMe drops a stale read, and none is asked for a session that has
// changed since), and only while the card is mounted. An accept reads the list once all of that is done, still
// ME_WAIT_MS at most after its own read began; a read that answers later than that can still have the list read
// refused (the card offers Check again).
// The lead's follow-up to #1870 (its known limits 2 and 3), with its review: an accept and the editor's commands
// (Offer, Confirm revoke, Confirm withdraw) are not sent together, as a read of the signed-in user landing while one is
// out has its response refused. Those are held from the moment an accept is sent until it is done: while its own
// request is out (the client sets no time limit on it), then while its reads are, ME_WAIT_MS at most for those. Accept
// is held while any of them is on its way. A click that lands before the render that turns its control off sends
// nothing. A read that lands after the hold ends (one that answers after ME_WAIT_MS, or the one more read the card may
// start alone once every read it had out, one of which overlapped another, is done, which can be after the waiting
// accepts have stopped waiting at ME_WAIT_MS) can still have a command's response refused, as it can the list's; the
// editor then holds the command as unknown until it is checked. (A check of a pending command, from the editor's status
// line, is not held either: its response can still be refused, and the editor keeps it pending.) When the client
// refuses what came back for an answer as belonging to an earlier session or barn (lib/api.js marks it:
// refusedOnReturn), as when a read of the signed-in user landed while the answer was on its way, the answer may have
// been saved: no toast says it failed, and the card reads as it does for a lost response.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { UserCheck } from "lucide-react";
import { Link, useInRouterContext } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api, fmtDate, sessionIdentity } from "../lib/api";
import { can } from "../lib/permissions";
import { normalizeStaffDirectory, staffLabel } from "../lib/staffDirectory";
import { Card, StatusPill } from "./Primitives";

const ME_WAIT_MS = 5000;  // the longest an accept waits for the reads of the signed-in user before the card reads the list
// The account and barn the client's session is in now, or "" while it has none confirmed (lib/api.js).
const sessionContext = () => {
  const userId = sessionIdentity?.get?.()?.userId;
  return userId ? JSON.stringify([userId, activeBarn?.get?.() || null]) : "";
};

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";
const humanize = (v) => String(v || "").replace(/[:_]/g, " ");
// A read refused: a 4xx, except a timeout (408) or a throttle (429), which fail like a lost response or a 5xx.
const refused = (status) => status >= 400 && status < 500 && status !== 408 && status !== 429;
// The client refused what came back for a request it had sent, as belonging to a session, identity version or barn that
// has since moved (lib/api.js marks each such error): whether the server applied it is not known here.
const refusedOnReturn = (err) => err?.refusedOnReturn === true;

// FF-13-R001: a delegate holding training:write can't open Training Sessions (/training admits management and trainers
// only), so their way to the program editor is their own delegation row here. It shows while that row is live, names
// training:write and is to the signed-in person, and while their session holds the capability, which the editor's
// route guard reads (after an accept the card reads /auth/me again). In a router it is a Link; outside one, an anchor.
const PROGRAMS_PATH = "/training/programs";
const opensPrograms = (d, user) => d.live === true && Boolean(user?.id) && d.to_user_id === user.id
  && Array.isArray(d.capabilities) && d.capabilities.includes("training:write") && can(user, "training:write");
function ProgramsLink() {
  const routed = useInRouterContext();
  const props = { className: "btn-secondary text-sm !py-1.5 !px-3", "data-testid": "delegation-training-programs" };
  return routed ? <Link to={PROGRAMS_PATH} {...props}>Training Programs</Link> : <a href={PROGRAMS_PATH} {...props}>Training Programs</a>;
}

export default function DelegationCard({ className = "", offersOnly = false }) {
  const auth = useAuth();  // null outside AuthProvider: nothing is read again
  const [data, setData] = useState(null);
  const [staff, setStaff] = useState([]);
  const [form, setForm] = useState({ to_user_id: "", capabilities: [], ends_at: "", reason: "" });
  const [busy, setBusy] = useState(false);
  const [revokeId, setRevokeId] = useState(""); const [revokeReason, setRevokeReason] = useState("");
  const [answering, setAnswering] = useState(""); const [declineId, setDeclineId] = useState(""); const [declineReason, setDeclineReason] = useState("");
  const [unconfirmed, setUnconfirmed] = useState(false); const [sent, setSent] = useState([]);
  const listRead = useRef(0);  // the newest read of the list asked for; a lock drops every read still outstanding
  // sending: an answer is on its way; sent: each offer answered that no read has shown yet, with the newest read
  // asked for when its answer came back (Infinity while it is on its way), so only a read asked for after that shows
  // it; failed: the newest read failed with an answer unconfirmed, so the list is unconfirmed and its actions are off.
  const answers = useRef({ sending: false, sent: new Map(), failed: false });
  // A refusal, a change of context or a lock clears the card and its notice. An answer stays counted until a read
  // shows it, so one still on its way, or one whose read is outstanding, cannot be sent again once the card is back.
  const clearCard = () => { answers.current.failed = false; setUnconfirmed(false); setData(null); };
  const editor = useCareEditor({ name: "access_delegation", subjectId: null, form: { ...form, revokeId, revokeReason },
    setForm: saved => { const { revokeId: id, revokeReason: reason, ...raw } = saved; setForm({ to_user_id: "", capabilities: [], ends_at: "", reason: "", ...raw }); setRevokeId(id || ""); setRevokeReason(reason || ""); },
    label: "Delegation", enabled: Boolean(data?.can_delegate),
    holdsInput: saved => Boolean(saved.to_user_id || saved.capabilities?.length || saved.ends_at || saved.reason || saved.revokeId || saved.revokeReason),
    onSuccess: (_result, action) => {
      if (action === "grant") setForm({ to_user_id: "", capabilities: [], ends_at: "", reason: "" });
      if (action === "revoke") { setRevokeId(""); setRevokeReason(""); }
      return load();
    }, onLock: () => { listRead.current += 1; clearCard(); setStaff([]); } });
  // Read when the review after an answer arrives, not when the answer was clicked: a draft can start in between.
  const latest = useRef(null);
  latest.current = { form, revokeId, revokeReason, editor };
  const nothingToLose = () => {
    const { form: f, revokeId: id, revokeReason: why, editor: e } = latest.current;
    return !f.to_user_id && !f.capabilities.length && !f.ends_at && !f.reason && !id && !why && !e.busy;
  };
  const read = editor.read;
  const load = useCallback(() => {
    const n = ++listRead.current; const current = latest.current.editor.capture();
    return read("/delegations").then((r) => {
      if (n !== listRead.current) return;
      const a = answers.current;
      for (const [id, back] of a.sent) if (back < n) a.sent.delete(id);  // asked for after that answer came back: it shows it
      setSent([...a.sent.keys()]);
      a.failed = false; setData(r.data); setUnconfirmed(false);
    }).catch((err) => {
      if (n !== listRead.current) return;
      const a = answers.current; const status = err?.response?.status;
      a.failed = a.sent.size > 0 && current() && !refused(status);
      if (a.failed) setUnconfirmed(true);
      else clearCard();
    });
  }, [read]);
  useEffect(() => { load(); if (!offersOnly) read("/staff-portal/staff-directory").then((r) => setStaff(normalizeStaffDirectory(r.data))).catch(() => setStaff([])); }, [load, read, offersOnly]);
  // The card's reads of the signed-in user (the lead's B04 on #1870): how many are out, whether one was started while
  // another was out, which was started last and the session it was started in, and the accepts waiting.
  const me = useRef({ out: 0, overlapped: false, newest: 0, context: "", waiting: new Set(), accepting: 0 });
  // Offer, Confirm revoke and Confirm withdraw are held from the moment an accept is sent until it is done: its request
  // back, then its reads (ME_WAIT_MS at most for those). accepting counts the accepts on their way; held is its render.
  const holding = () => me.current.accepting > 0;
  const [held, setHeld] = useState(false);
  const commands = useRef(0);  // Offers, revokes and withdrawals sent from here and not back yet: Accept is held meanwhile
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  // Has AuthContext read the signed-in user again. Once the newest read is applied, the accepts waiting go on. When the
  // last read out is done and the newest was not applied, one that overlapped another is followed by one more, started
  // alone, for the same account and barn and while the card is mounted; then the accepts waiting go on.
  const askMe = () => {
    const m = me.current;
    if (m.out > 0) m.overlapped = true;
    m.out += 1; m.context = sessionContext();
    const nth = ++m.newest;
    Promise.resolve(auth?.refreshMe?.()).catch(() => null).then((applied) => {
      m.out -= 1;
      if (applied && nth === m.newest) { m.overlapped = false; for (const done of [...m.waiting]) done(); return; }
      if (m.out > 0) return;
      const again = m.overlapped && mounted.current && m.context !== "" && m.context === sessionContext();
      m.overlapped = false;
      if (again) { askMe(); return; }
      for (const done of [...m.waiting]) done();
    });
  };
  if (!data) return null;
  const offers = data.acceptance_required === true;
  if (offersOnly && !(offers && data.delegations.length > 0)) return null;

  const submit = async (e) => {
    e.preventDefault(); if (editor.disabled || holding()) return;  // the refs, as they are when the click lands
    commands.current += 1; setBusy(true);
    try {
      if (!await editor.execute("grant", { to_user_id: form.to_user_id, capabilities: form.capabilities, ends_at: new Date(form.ends_at).toISOString(), reason: form.reason.trim() })) return;
      toast.success(offers ? "Offered; it applies once they accept it" : "Delegated; it applies on their next request"); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not delegate"); }
    finally { commands.current -= 1; setBusy(commands.current > 0); }
  };
  const revoke = async (d) => {
    if (!revokeReason.trim() || editor.disabled || answers.current.failed || holding()) return;
    commands.current += 1; setBusy(true);
    try { if (!await editor.execute("revoke", { delegation_id: d.id, reason: revokeReason.trim() })) return; toast.success(d.status === "pending" ? "Withdrawn" : "Revoked"); }
    catch (err) { toast.error(err?.response?.data?.detail || (d.status === "pending" ? "Could not withdraw" : "Could not revoke")); }
    finally { commands.current -= 1; setBusy(commands.current > 0); }
  };
  const respond = async (d, decision, reason = "") => {
    const a = answers.current; const accept = decision === "accept";
    if (a.sending || a.failed || (accept && commands.current > 0)) return;  // as it is now: a click can land before the render that shows it
    a.sending = true; a.sent.set(d.id, Infinity); setSent([...a.sent.keys()]); setAnswering(d.id);
    if (accept) { me.current.accepting += 1; setHeld(true); }  // from the moment it is sent
    const back = () => { a.sent.set(d.id, listRead.current); load(); };  // a read asked for from here on shows the answer
    // An accept saved, perhaps saved, or already answered: read the signed-in user again (limit 13), before the card's
    // own reads, waiting until every read of it is done, for ME_WAIT_MS at most; it never fails, and a failure there
    // changes nothing here. A decline reads nothing and waits for nothing.
    const readMe = () => new Promise((resolve) => {
      const m = me.current; let waited = null;
      const done = () => { clearTimeout(waited); m.waiting.delete(done); resolve(); };
      waited = setTimeout(done, ME_WAIT_MS);
      m.waiting.add(done);
      askMe();
    });
    try {
      await api.post(`/delegations/${encodeURIComponent(d.id)}/respond`, { decision, ...(reason.trim() ? { reason: reason.trim() } : {}) }, editor.requestConfig);
      toast.success(accept ? "Accepted" : "Declined"); setDeclineId(""); setDeclineReason("");
      if (accept) await readMe();
      back();
      editor.reviewSource({ acceptIf: nothingToLose });  // nothing is fetched while the editor is off
    } catch (err) {
      if (!refusedOnReturn(err)) toast.error(err?.response?.data?.detail || (accept ? "Could not accept" : "Could not decline"));
      const unsure = !err?.response || err.response.status >= 500;  // the answer may have been saved though its response was lost
      if (accept && (unsure || err.response.status === 409)) await readMe();  // any 409: perhaps already accepted elsewhere
      back();  // show what was saved, never send it again
      if (unsure) editor.reviewSource({ acceptIf: nothingToLose });  // and read the record
    } finally { a.sending = false; setAnswering(""); if (accept) { me.current.accepting -= 1; setHeld(holding()); } }
  };
  const unanswered = (d) => d.status === "revoked" && Boolean(d.offered_at) && !d.accepted_at;  // ended before an answer
  const pill = (d) => d.live ? "live" : d.status === "active" ? "scheduled or ended" : d.status === "pending" ? (d.lapsed ? "offer lapsed" : "offered, not answered") : unanswered(d) ? "offer ended" : d.status;
  const toggle = (c) => setForm((f) => ({ ...f, capabilities: f.capabilities.includes(c) ? f.capabilities.filter((x) => x !== c) : [...f.capabilities, c] }));

  return (
    <Card className={className} data-testid="delegation-card">
      <CareEditorStatus editor={editor} /><div className="label-eyebrow">Cover</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><UserCheck className="w-5 h-5 text-equine-lilac" /> Delegation</h3>
      <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">{offers && !data.can_delegate
        ? "A delegation offered to you hands you one or more of the delegator's capabilities for a window. It grants nothing until you accept it, works only while they are a current member here, and ends on its date or when it is revoked. An offer you don't answer lapses at that date. Nothing here changes your role."
        : offers
        ? "Offer one or more of your capabilities to a named person for a window, with a reason. It applies once they accept it, while you are a current member here, and ends on the date or when you revoke it. An offer nobody answers lapses at that date. Nothing here changes anyone's role."
        : "Hand one of your capabilities to a named person for a window, with a reason. It applies on their next request and ends on the date or when you revoke it. Nothing here changes anyone's role."}</p>
      {unconfirmed && <div role="status" className="mt-3 text-sm text-equine-ivory flex flex-wrap items-center gap-3" data-testid="delegation-unconfirmed"><span>The list could not be read again, so what it shows may be out of date. Check again to see what was saved.</span><button type="button" onClick={() => load()} data-testid="delegation-check-again" className="btn-secondary text-sm !py-1.5 !px-3">Check again</button></div>}
      {data.active_for_me.length > 0 && <div className="mt-3 text-sm text-equine-ivory" data-testid="delegation-active-for-me">Delegated to you now: {data.active_for_me.map(humanize).join(", ")}</div>}
      {data.can_delegate && (
        <form onSubmit={submit} className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3" data-testid="delegation-form">
          <label className="block"><div className="label-eyebrow mb-1.5">To</div>
            <select disabled={editor.busy || editor.pending || editor.locked} value={form.to_user_id} onChange={(e) => setForm({ ...form, to_user_id: e.target.value })} data-testid="delegation-to" className={input}><option value="">Choose a person…</option>{staff.map((p) => <option key={p.id} value={p.id}>{staffLabel(p)}</option>)}</select></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Until</div><input disabled={editor.busy || editor.pending || editor.locked} type="datetime-local" value={form.ends_at} onChange={(e) => setForm({ ...form, ends_at: e.target.value })} data-testid="delegation-until" className={input} /></label>
          <div className="md:col-span-2 flex flex-wrap gap-3">
            {data.delegable_capabilities.map((c) => <label key={c} className="flex items-center gap-1.5 text-sm text-equine-inkMuted"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={form.capabilities.includes(c)} onChange={() => toggle(c)} data-testid={`delegation-cap-${c}`} /> {humanize(c)}</label>)}
          </div>
          <label className="block md:col-span-2"><div className="label-eyebrow mb-1.5">Reason (required)</div><input disabled={editor.busy || editor.pending || editor.locked} value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} data-testid="delegation-reason" className={input} /></label>
          <div className="md:col-span-2 flex justify-end"><button type="submit" disabled={!form.to_user_id || !form.capabilities.length || !form.ends_at || !form.reason.trim() || busy || editor.disabled || held} data-testid="delegation-submit" className="btn-primary disabled:opacity-40">{offers ? "Offer" : "Delegate"}</button></div>
        </form>
      )}
      {data.delegations.length > 0 && (
        <div className="mt-4" data-testid="delegation-list">
          {data.delegations.map((d) => (
            <div key={d.id} className="py-2 hairline flex items-start justify-between gap-3" data-testid={`delegation-${d.id}`}>
              <div className="min-w-0 text-sm">
                <div className="text-equine-ivory">{d.from_name} → {d.to_name}: {d.capabilities.map(humanize).join(", ")}</div>
                <div className="text-equine-inkMuted text-sm">{fmtDate(d.starts_at)} to {fmtDate(d.ends_at)} · {d.reason}{d.status === "revoked" ? ` · ${unanswered(d) ? "ended" : "revoked"}: ${d.revoke_reason}` : ""}{d.status === "declined" && d.decline_reason ? ` · declined: ${d.decline_reason}` : ""}</div>
              </div>
              {revokeId === d.id && <div><input disabled={editor.busy || editor.pending || editor.locked} aria-label={d.status === "pending" ? "Reason for withdrawing the offer" : "Reason for revoking delegation"} value={revokeReason} onChange={e => setRevokeReason(e.target.value)} className={input} /><button type="button" className="btn-secondary" disabled={!revokeReason.trim() || editor.disabled || unconfirmed || held} onClick={() => revoke(d)}>{d.status === "pending" ? "Confirm withdraw" : "Confirm revoke"}</button><button type="button" onClick={() => editor.guardLeave(() => setRevokeId(""))}>Cancel</button></div>}
              {declineId === d.id && d.can_respond && <div><input disabled={Boolean(answering)} aria-label="Reason for declining (optional)" value={declineReason} onChange={e => setDeclineReason(e.target.value)} className={input} /><button type="button" className="btn-secondary" disabled={Boolean(answering) || unconfirmed || sent.includes(d.id)} onClick={() => respond(d, "decline", declineReason)} data-testid={`delegation-decline-confirm-${d.id}`}>Confirm decline</button><button type="button" onClick={() => { setDeclineId(""); setDeclineReason(""); }}>Cancel</button></div>}
              <div className="flex items-center gap-2">
                <StatusPill tone={d.live ? "success" : d.status === "revoked" ? "critical" : "neutral"}>{pill(d)}</StatusPill>
                {opensPrograms(d, auth?.user) && <ProgramsLink />}
                {d.status === "active" && !offersOnly && <button type="button" disabled={unconfirmed} onClick={() => { setRevokeId(d.id); setRevokeReason(""); }} data-testid={`delegation-revoke-${d.id}`} className="btn-secondary text-sm !py-1.5 !px-3 disabled:opacity-40">Revoke</button>}
                {d.status === "pending" && d.can_withdraw && <button type="button" disabled={unconfirmed} onClick={() => { setRevokeId(d.id); setRevokeReason(""); }} data-testid={`delegation-withdraw-${d.id}`} className="btn-secondary text-sm !py-1.5 !px-3 disabled:opacity-40">Withdraw</button>}
                {d.can_respond && <button type="button" disabled={Boolean(answering) || unconfirmed || sent.includes(d.id) || busy} onClick={() => respond(d, "accept")} data-testid={`delegation-accept-${d.id}`} className="btn-primary text-sm !py-1.5 !px-3 disabled:opacity-40">Accept</button>}
                {d.can_respond && <button type="button" disabled={Boolean(answering) || unconfirmed || sent.includes(d.id)} onClick={() => { setDeclineId(d.id); setDeclineReason(""); }} data-testid={`delegation-decline-${d.id}`} className="btn-secondary text-sm !py-1.5 !px-3 disabled:opacity-40">Decline</button>}
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
