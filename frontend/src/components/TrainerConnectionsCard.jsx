import React, { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { newRequestId } from "../lib/riderAssessments";
import useWidgetRead, { isRecord, isRow } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";
import WidgetReadNote from "./WidgetReadNote";
import { Card, StatusPill } from "./Primitives";

// C72 slice c (FACILITY_FEATURES=trainer_authority). Founder, 3 Nov 2026: a trainer looks after a horse's care and
// turnout when "the horse owner's profile is attached to the trainer's profile": the trainer invites the owner as a
// client and the owner accepts; either side can end it. A minor's guardian answers for them. The server says what each
// person may do with each connection; this card only shows it. Renders nothing when switched off, and on a dashboard
// (`quiet`) nothing for someone who is not a trainer and has no connections.
// FF-01-R006 (R006-1c-5). The lead's ruling on 1c-5's reach (29 Nov 2026): "choice A. Change the three components, so
// every surface that renders them gets the same states, with your quiet-mode exception on the owner and guardian
// dashboards (a failed first read stays hidden, since nothing says the person has a connection to show; a failed
// refresh after rows were shown keeps them, marked "Not refreshed since <time>")." The lead's ruling 3 (29 Nov 2026):
// "With nothing shown yet, the quiet connections card stays hidden on a 401, as on any failed first read." ... "Once
// the card has shown rows, a 401 clears them and says the sign-in line ...". Otherwise the cards' rules (the lead, 23 and 24
// Nov 2026): a failed first read says so, with Try again, never "No trainer connections yet."; a failed reload keeps
// the connections shown, marked, with Try again; a refused read (403/404) hides the card; a 401 clears it and says to
// sign in again; a decision's own 401/403/404 feeds the read. The exception is for someone who is not a trainer: on
// the trainer's own dashboard (also quiet), a trainer's failed first read is said.
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const STATE = { invited: ["Invited", "warning"], active: ["Connected", "success"], declined: ["Declined", "neutral"],
  withdrawn: ["Withdrawn", "neutral"], ended: ["Ended", "neutral"] };
// The switch's answer, the connections (each a record with its own id) and the people a trainer may invite. An answer
// that is none of these is a failed read, never "none".
const pickSwitch = (data) => (isRecord(data) ? data : null);
const pickLinks = (data) => (Array.isArray(data?.links) && data.links.every(isRow) ? data.links : null);
const pickCandidates = (data) => (Array.isArray(data?.candidates)
  && data.candidates.every((c) => isRecord(c) && typeof c.user_id === "string") ? data.candidates : null);
// A refresh that failed after an answer: the rows it kept are still shown.
const stale = (read) => read.status === "failed" && Boolean(read.rows);

function Frame({ isTrainer, children }) {
  return (
    <Card className="mb-6" data-testid="trainer-connections-card">
      <h3 className="font-display text-2xl text-equine-ivory mb-1">Trainer connections</h3>
      <p className="text-[13px] text-equine-inkMuted mb-3">
        {isTrainer ? "Clients who accept your invitation let you look after their horses' care and turnout here."
          : "A trainer you connect with can look after your horses' care and turnout here. Either of you can end it."}
      </p>
      {children}
    </Card>
  );
}

export default function TrainerConnectionsCard({ quiet = false }) {
  const { user } = useAuth() || {};
  const isTrainer = user?.role === "trainer";
  const [caps, loadCaps] = useWidgetRead("/trainer-authority/capabilities", pickSwitch);
  // Quiet, for someone who is not a trainer: whether the last answer showed connections. Until one has, nothing is said.
  const [shown, setShown] = useState(false);
  const silent = quiet && !isTrainer && !shown;
  if (caps.status === "loading" || caps.status === "refused") return null;
  if (caps.status === "signedOut" || (caps.status === "failed" && !caps.rows)) {
    if (silent) return null;
    return (
      <Frame isTrainer={isTrainer}>
        {caps.status === "signedOut" ? <SignInAgain testid="trainer-connections" />
          : <ReadProblem kind="failed" what="Trainer connections" testid="trainer-connections" onRetry={loadCaps} retrying={caps.retrying} />}
      </Frame>
    );
  }
  if (!caps.rows.enabled) return null;
  return <Connections quiet={quiet} silent={silent} isTrainer={isTrainer} loadCaps={loadCaps} onShown={setShown} />;
}

function Connections({ quiet, silent, isTrainer, loadCaps, onShown }) {
  const [read, loadLinks, , hear] = useWidgetRead("/trainer-authority/clients", pickLinks);
  const [busy, setBusy] = useState(false);
  // Each reload after a decision, so the people a trainer may invite are read again with the connections.
  const [round, setRound] = useState(0);
  const running = useRef(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  useEffect(() => { if (read.status === "answered") onShown(read.rows.length > 0); }, [read, onShown]);

  const act = async (fn, done, id) => {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    let saved = false;
    // What is read again afterwards: everything ("all"), all but the connections, which read again on their own
    // ("beside"), or nothing ("none").
    let again = "all";
    try { await fn(); saved = true; toast.success(done); }
    catch (err) {
      // The decision's own answer feeds the read: a 401 is the sign-in line at once, never also a toast, and nothing is
      // read; a 403 removes the connections and reads them again; a 404 drops this one and reads them again. After a
      // 403 or 404 the switch and the people to invite are read again too, as after every decision before.
      const heard = hear(err, id);
      if (heard) again = err?.response?.status === 401 ? "none" : "beside";
      if (!(heard && err?.response?.status === 401)) toast.error(refusal(err, "The change could not be saved."));
    }
    try {
      if (again !== "none") { setRound((n) => n + 1); await Promise.all([loadCaps(), again === "all" ? loadLinks() : null]); }
    } finally { running.current = false; if (live.current) setBusy(false); }
    return saved;
  };
  const move = (link, action, done) => act(() => api.post(`/trainer-authority/clients/${link.id}/${action}`, { version: link.version }), done, link.id);

  const links = read.rows || [];
  if (read.status === "loading" || read.status === "refused") return null;
  // Quiet, for someone who is not a trainer: only connections are shown. An answer with none shows nothing, and so does
  // a read that did not answer before any were shown.
  if (quiet && !isTrainer && links.length === 0 && (read.rows || silent)) return null;
  return (
    <Frame isTrainer={isTrainer}>
      {isTrainer && read.status !== "signedOut" && <InviteForm act={act} busy={busy} round={round} />}
      {read.status === "signedOut" ? <SignInAgain testid="trainer-connections" />
        : read.status === "failed" && !read.rows
          ? <ReadProblem kind="failed" what="Trainer connections" testid="trainer-connections" onRetry={loadLinks} retrying={read.retrying} />
          : links.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No trainer connections yet.</div> : links.map((l) => {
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
      {/* The switch is read again with the connections; their own answer is what is shown, so only theirs is marked. */}
      {stale(read) && <WidgetReadNote read={read} testid="trainer-connections" onRetry={loadLinks} />}
    </Frame>
  );
}

// A trainer's invitation, with the people they may invite. A failed list of them leaves the connections shown.
function InviteForm({ act, busy, round }) {
  const [read, load] = useWidgetRead("/trainer-authority/clients/candidates", pickCandidates);
  const [pick, setPick] = useState("");
  const [requestId, setRequestId] = useState(() => newRequestId());
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const reloaded = useRef(round);
  useEffect(() => {
    if (reloaded.current === round) return;
    reloaded.current = round;
    load();
  }, [round, load]);
  const invite = async (e) => {
    e.preventDefault();
    // The same invitation keeps its request id (a retry cannot send two); a different person gets a new one.
    if (await act(() => api.post("/trainer-authority/clients", { client_user_id: pick, request_id: requestId }), "Invitation sent.")
        && live.current) { setPick(""); setRequestId(newRequestId()); }
  };
  if (read.status === "refused") return null;
  if (read.status === "signedOut") return <SignInAgain testid="trainer-connections-candidates" />;
  const candidates = read.rows || [];
  return (
    <>
      <form onSubmit={invite} className="flex flex-wrap gap-2 items-end mb-3" data-testid="trainer-connections-invite">
        <label className="text-[12px] text-equine-inkMuted">Invite a client
          <select className="input block" value={pick} data-testid="trainer-connections-pick"
            onChange={(e) => { setPick(e.target.value); setRequestId(newRequestId()); }}>
            <option value="">Choose…</option>
            {candidates.map((c) => <option key={c.user_id} value={c.user_id}>{c.name}</option>)}
          </select>
        </label>
        <button type="submit" className="btn-primary" disabled={busy || !pick} data-testid="trainer-connections-send">Send invitation</button>
      </form>
      {read.status === "failed" && !read.rows && (
        <ReadProblem kind="failed" what="People you can invite" testid="trainer-connections-candidates" onRetry={load} retrying={read.retrying} />
      )}
      {stale(read) && <WidgetReadNote read={read} testid="trainer-connections-candidates" onRetry={load} />}
    </>
  );
}
