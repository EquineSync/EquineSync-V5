import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { newRequestId } from "../lib/riderAssessments";
import { Card, StatusPill } from "./Primitives";

// C72 slice c (FACILITY_FEATURES=trainer_authority). Founder, 3 Nov 2026: a trainer looks after a horse's care and
// turnout when "the horse owner's profile is attached to the trainer's profile": the trainer invites the owner as a
// client and the owner accepts; either side can end it. A minor's guardian answers for them. The server says what each
// person may do with each connection; this card only shows it. Renders nothing when switched off, and on a dashboard
// (`quiet`) nothing for someone who is not a trainer and has no connections.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const STATE = { invited: ["Invited", "warning"], active: ["Connected", "success"], declined: ["Declined", "neutral"],
  withdrawn: ["Withdrawn", "neutral"], ended: ["Ended", "neutral"] };

export default function TrainerConnectionsCard({ quiet = false }) {
  const { user } = useAuth() || {};
  const isTrainer = user?.role === "trainer";
  const [on, setOn] = useState(false);
  const [links, setLinks] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [pick, setPick] = useState("");
  const [requestId, setRequestId] = useState(() => newRequestId());
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);

  const load = useCallback(async () => {
    try {
      const caps = await api.get("/trainer-authority/capabilities");
      if (!caps.data?.enabled) { if (live.current) setOn(false); return; }
      const { data } = await api.get("/trainer-authority/clients");
      if (!live.current) return;
      setOn(true);
      setLinks(data.links || []);
      if (isTrainer) {  // a failed list of people to invite leaves the connections shown
        api.get("/trainer-authority/clients/candidates")
          .then((c) => { if (live.current) setCandidates(c.data.candidates || []); })
          .catch(() => { if (live.current) setCandidates([]); });
      }
    } catch { if (live.current) setOn(false); }
  }, [isTrainer]);
  useEffect(() => { load(); }, [load]);

  const act = async (fn, done) => {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    let saved = false;
    try { await fn(); saved = true; toast.success(done); }
    catch (err) { toast.error(refusal(err, "The change could not be saved.")); }
    try { await load(); } finally { running.current = false; if (live.current) setBusy(false); }
    return saved;
  };
  const invite = async (e) => {
    e.preventDefault();
    // The same invitation keeps its request id (a retry cannot send two); a different person gets a new one.
    if (await act(() => api.post("/trainer-authority/clients", { client_user_id: pick, request_id: requestId }), "Invitation sent.")
        && live.current) { setPick(""); setRequestId(newRequestId()); }
  };
  const move = (link, action, done) => act(() => api.post(`/trainer-authority/clients/${link.id}/${action}`, { version: link.version }), done);

  if (!on || (quiet && !isTrainer && links.length === 0)) return null;
  return (
    <Card className="mb-6" data-testid="trainer-connections-card">
      <h3 className="font-display text-2xl text-equine-ivory mb-1">Trainer connections</h3>
      <p className="text-[13px] text-equine-platinum/60 mb-3">
        {isTrainer ? "Clients who accept your invitation let you look after their horses' care and turnout here."
          : "A trainer you connect with can look after your horses' care and turnout here. Either of you can end it."}
      </p>
      {isTrainer && (
        <form onSubmit={invite} className="flex flex-wrap gap-2 items-end mb-3" data-testid="trainer-connections-invite">
          <label className="text-[12px] text-equine-platinum/70">Invite a client
            <select className="input block" value={pick} data-testid="trainer-connections-pick"
              onChange={(e) => { setPick(e.target.value); setRequestId(newRequestId()); }}>
              <option value="">Choose…</option>
              {candidates.map((c) => <option key={c.user_id} value={c.user_id}>{c.name}</option>)}
            </select>
          </label>
          <button type="submit" className="btn-primary" disabled={busy || !pick} data-testid="trainer-connections-send">Send invitation</button>
        </form>
      )}
      {links.length === 0 ? <div className="text-[13px] text-equine-platinum/60">No trainer connections yet.</div> : links.map((l) => {
        const [label, tone] = STATE[l.state] || [l.state, "neutral"];
        return (
          <div key={l.id} className="rounded-lg border border-equine-graphite/60 p-3 mb-2 flex flex-wrap items-center justify-between gap-2"
            data-testid={`trainer-connection-${l.id}`}>
            <span className="text-[14px] text-equine-ivory">{l.side === "trainer" ? l.client_name : l.trainer_name}</span>
            <span className="flex flex-wrap gap-2 items-center">
              <StatusPill tone={tone}>{label}</StatusPill>
              {l.can_accept && <button type="button" className="btn-primary" disabled={busy} onClick={() => move(l, "accept", "Connected.")}
                data-testid={`trainer-connection-accept-${l.id}`}>Accept</button>}
              {l.can_decline && <button type="button" className="btn-secondary" disabled={busy} onClick={() => move(l, "decline", "Declined.")}
                data-testid={`trainer-connection-decline-${l.id}`}>Decline</button>}
              {l.can_withdraw && <button type="button" className="btn-secondary" disabled={busy} onClick={() => move(l, "withdraw", "Invitation withdrawn.")}
                data-testid={`trainer-connection-withdraw-${l.id}`}>Withdraw</button>}
              {l.can_end && <button type="button" className="btn-secondary" disabled={busy} onClick={() => move(l, "end", "Connection ended.")}
                data-testid={`trainer-connection-end-${l.id}`}>End connection</button>}
            </span>
          </div>
        );
      })}
    </Card>
  );
}
