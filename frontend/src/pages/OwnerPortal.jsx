import React, { useCallback, useEffect, useMemo, useState, useRef } from "react";
import { Link, useLocation } from "react-router-dom";
import { api, fmtDate, activeBarn } from "../lib/api";
import { isMergedHorse, withMergedHorses } from "../lib/ownerNeeded";
import HorseIdentityEdit from "../components/HorseIdentityEdit";
import ArenaDecisionNotice from "../components/ArenaDecisionNotice";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Logo } from "../components/Logo";
import CuratedTimeline from "../components/CuratedTimeline";
import OwnerDigestCard from "../components/OwnerDigestCard";
import OwnerUpdatesFeed from "../components/OwnerUpdatesFeed";
import OwnerBillingCard from "../components/OwnerBillingCard";
import { isBillingPayer } from "../lib/billingAccess";
import TrainerPackagesShop from "../components/TrainerPackagesShop";
import OwnerProviderInvoicesCard from "../components/OwnerProviderInvoicesCard";
import OwnerClientRequestsCard from "../components/OwnerClientRequestsCard";
import OwnerTackCard from "../components/OwnerTackCard";
import { RecurringOrdersCard } from "../components/RecurringSuppliesCard";
import OwnerCareRemindersCard from "../components/OwnerCareRemindersCard";
import OwnerUpcomingCard from "../components/OwnerUpcomingCard";
import { MyLeaseeAccessCard } from "../components/LeaseeGrantsPanel";
import { MyLedgerAccessCard } from "../components/HorseLedgerAccessPanel";
import { useAuth } from "../context/AuthContext";
import { useLook } from "../lib/looks";
import { CalendarDays, Heart, X, Check } from "lucide-react";
import { toast } from "sonner";
import useWorkspaceEditor from "../hooks/useWorkspaceEditor";
import {useOperationalContext} from "../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "../components/onboarding/OperationalRecoveryStatus";
import WardAgeNotice from "../components/WardAgeNotice";
import FindProviderLink from "../features/directory/FindProviderLink";

const DURATION_OPTIONS = [
  { value: "30_min", label: "30 minutes" },
  { value: "1_hour", label: "1 hour" },
  { value: "half_day", label: "Half day" },
  { value: "full_day", label: "Full day" },
];

const DURATION_LABEL = Object.fromEntries(DURATION_OPTIONS.map((item) => [item.value, item.label]));
const OWNER_PORTAL_HORSE_ROLES = new Set(["horse_owner", "parent"]);
// G1 A14 (V5F-068): arena use is not a care-ledger note. It goes to
// /service-requests as a structured request so approval books the arena.
const mergeRequests = (ledgerRows, arenaRows) => {
  const seen = new Set();
  return [...arenaRows, ...ledgerRows]
    .filter((row) => row && row.id && !seen.has(row.id) && seen.add(row.id))
    .sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
};

const normalizeItems = (data) => (Array.isArray(data) ? data : data?.items || []);

export default function OwnerPortal() {const {user}=useAuth();return <OwnerPortalWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id,user?.role])}/>;}
function OwnerPortalWorkspace() {
  const { user } = useAuth();
  const look = useLook(user);
  const { hash, search } = useLocation();
  const linkedHorse = new URLSearchParams(search).get("horse");
  useEffect(() => {
    if (hash === "#billing") {
      const target = document.getElementById("billing");
      target?.focus({ preventScroll: true });
      target?.scrollIntoView?.({ block: "start" });
    }
  }, [hash, user?.id, user?.barn_id]);
  const isOwner = user?.role === "horse_owner";
  const isPayer = isBillingPayer(user);  // FD-2026-10-02-41: owners and parents; never a minor account
  const usesOwnerSafeHorseList = OWNER_PORTAL_HORSE_ROLES.has(user?.role);
  const usesOwnerCareRequests = OWNER_PORTAL_HORSE_ROLES.has(user?.role);
  const canDecide = ["admin", "barn_manager", "trainer"].includes(user?.role);

  const [horses, setHorses] = useState([]);
  const [requests, setRequests] = useState([]);
  const [requestsLoaded, setRequestsLoaded] = useState(false);
  const [requestsFailed, setRequestsFailed] = useState(false);
  const [arenaBoard, setArenaBoard] = useState(null);
  const [form, setForm] = useState({
    horse_id: "",
    type: "extra_ride",
    details: "",
    arena_name: "",
    requested_date: "",
    requested_time: "",
    rental_duration: "1_hour",
  });
  const [activeHorseId, setActiveHorseId] = useState("");
  const [declineFor, setDeclineFor] = useState(null);
  const [declineReason, setDeclineReason] = useState("");
  const [declineVisible,setDeclineVisible]=useState(true);
  const scope=useOperationalContext(()=>{setHorses([]);setRequests([]);setRequestsLoaded(false);setRequestsFailed(false);setArenaBoard(null);setDeclineFor(null);setDeclineReason("");});
  const {capture,requestConfig}=scope;
  const loadGeneration=useRef(0);

  const load = useCallback(() => {
    const currentScope=capture(),generation=++loadGeneration.current,current=()=>currentScope()&&generation===loadGeneration.current;
    const horseEndpoint = usesOwnerSafeHorseList ? "/owner-portal/horses" : "/horses";
    // A merged profile stays readable here, for requests still open on it, but is never picked for a new one.
    api.get(horseEndpoint,withMergedHorses(requestConfig)).then((r) => {
      if(!current())return;
      const rows = normalizeItems(r.data);
      setHorses(rows);
      // A notice names the horse it is about.
      if (rows.length && !activeHorseId) setActiveHorseId((rows.find((h) => h.id === linkedHorse) || rows.find((h) => !isMergedHorse(h)) || rows[0]).id);
    });
    if (usesOwnerCareRequests) {
      const ledger = activeHorseId
        ? api.get(`/horse-ledger/${activeHorseId}/owner-service-requests`,requestConfig).then((r) => normalizeItems(r.data)).catch(() => [])
        : Promise.resolve([]);
      // the owner's own structured requests (arena use), listed by the same route the barn approves from
      const arena = api.get("/service-requests",requestConfig).then((r) => normalizeItems(r.data)).catch(() => []);
      Promise.all([ledger, arena]).then(([ledgerRows, arenaRows]) => {if(current()){setRequests(mergeRequests(ledgerRows, arenaRows));setRequestsLoaded(true);}});
    } else {
      api.get("/service-requests",requestConfig).then((r) => {if(current()){setRequests(r.data);setRequestsLoaded(true);setRequestsFailed(false);}})
        .catch(() => {if(current())setRequestsFailed(true);});
    }
    api.get("/arena-schedule-share",requestConfig)
      .then((r) => {if(current())setArenaBoard(r.data);})
      .catch(() => {if(current())setArenaBoard(null);});
  }, [linkedHorse, activeHorseId, usesOwnerCareRequests, usesOwnerSafeHorseList,capture,requestConfig]);
  useEffect(() => { load(); }, [load]);

  const editor=useWorkspaceEditor({adapter:"service_request_editor",form,setForm,emptyForm:{horse_id:"",type:"extra_ride",details:"",arena_name:"",requested_date:"",requested_time:"",rental_duration:"1_hour"},label:"Service request",onSuccess:()=>{if(form.horse_id)setActiveHorseId(form.horse_id);load();}});
  const [arenaDecision, setArenaDecision] = useState(null);
  const decisionEditor=useWorkspaceEditor({adapter:"service_decision_portal",enabled:canDecide,form:{target_id:declineFor?.id||"",reason:declineReason},setForm:value=>{setDeclineFor(value.target_id?{id:value.target_id}:null);setDeclineReason(value.reason||"");},emptyForm:{target_id:"",reason:""},label:"Service request decision",onRestore:()=>setDeclineVisible(true),onSuccess:(result, action)=>{setArenaDecision(result?.notice_operation_id ? {result, action} : null);return load();}});
  const submit=async e=>{e.preventDefault();const action=usesOwnerCareRequests&&form.type!=="arena_use"?"create_owner_request":"create";if(await editor.execute(action,form))toast.success("Service request saved for review.");};
  const approve=async id=>{const result=await decisionEditor.execute("approve",{target_id:id,reason:""});if(result)toast.success(result.data.status==="reservation_review_required"?"Arena availability changed. Review the pending request again.":"Request approved.");};
  const openDecline=sr=>{if(decisionEditor.disabled)return;setDeclineFor(sr);setDeclineReason("");setDeclineVisible(true);};
  // A restored Decline box names only its request: its horse and kind come from the request as loaded, never the horse
  // picked on the page. One no longer on the list keeps its words and can't be declined (lead, #1700, 17 Dec).
  const declineRequest=declineFor?requests.find((r)=>r.id===declineFor.id)||null:null;
  // Declined only while it is pending, as the row's own buttons are offered.
  const canDecline=declineRequest?.status==="pending";
  const submitDecline=async()=>{if(canDecline&&await decisionEditor.execute("decline",{target_id:declineFor.id,reason:declineReason.trim()}))toast.success("Request declined with a note.");};
  const submittingDecline=decisionEditor.busy;

  const activeHorse = useMemo(
    () => horses.find((h) => h.id === activeHorseId),
    [horses, activeHorseId],
  );

  return (
    <div data-testid="owner-portal-page">
      <div className="mb-5"><Logo size={68} circuits={look} /></div>
      <PageHeader
        eyebrow="Concierge"
        title="Owner Portal"
        subtitle="Curated updates from the barn — medications, vet visits, farrier work, rehab and feeding — all in one calm stream."
      />
      {arenaDecision && <ArenaDecisionNotice key={arenaDecision.result.notice_operation_id + arenaDecision.action} adapter="service_decision_portal" {...arenaDecision} />}
      {usesOwnerSafeHorseList && <WardAgeNotice onSaved={load} />}

      {/* ───── Daily Digest (owner only) ───────────────────────────────── */}
      {isOwner && <OwnerDigestCard />}

      {/* ───── Updates from your barn (owner only) — Phase 7C-1 ─────────── */}
      {isOwner && <OwnerUpdatesFeed horses={horses} />}

      {/* ───── Looking ahead (owner only) — Phase 7D-2 ──────────────────── */}
      {isOwner && <OwnerUpcomingCard />}

      {/* ───── Provider requests (FD-2026-09-28-38 item 3): approve or decline ── */}
      {isOwner && <OwnerClientRequestsCard className="mb-8" />}

      {/* ───── Care schedules (FD-2026-09-28-38 item 4): reminders under the provider's name ── */}
      {isOwner && <OwnerCareRemindersCard className="mb-8" />}

      {/* ───── Billing (owner only) — Phase 7D-1 ────────────────────────── */}
      {isPayer && <section id="billing" aria-label="Your bills" tabIndex={-1}><OwnerBillingCard key={`${user.id}:${user.barn_id || "primary"}`} /></section>}

      {/* ───── Provider invoices (FD-2026-09-28-39): pay vets and farriers ── */}
      {isOwner && <OwnerProviderInvoicesCard className="mb-8" />}

      {/* ───── Provider directory (FF-27-R004): shown only once GET /directory/providers answers ── */}
      <FindProviderLink className="mb-8" />

      {/* ───── Lesson packages (G1 close-out A6): buy trainer lesson credits ── */}
      {isPayer && <TrainerPackagesShop className="mb-8" />}

      {/* ───── Leasee access (FD-2026-09-09-08): horses followed as a lessee ─ */}
      {usesOwnerSafeHorseList && <MyLeaseeAccessCard className="equine-card p-6 mb-8" />}
      {usesOwnerSafeHorseList && <MyLedgerAccessCard className="equine-card p-6 mb-8" />}

      {/* ───── B7-5: a guardian's tack and recurring orders, for themselves and a minor (/my-horses refuses parent) ─ */}
      {user?.role === "parent" && <div className="mb-8 space-y-5"><OwnerTackCard className="" /><RecurringOrdersCard horses={horses.filter((h) => h.owned && !isMergedHorse(h))} /></div>}

      {/* ───── Arena schedule preview (owner only) ──────────────────────── */}
      {isOwner && arenaBoard && (
        <Card className="mb-8" data-testid="owner-arena-schedule-card">
          <div className="flex items-center justify-between mb-5 gap-4 flex-wrap">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center">
                <CalendarDays strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
              </div>
              <div>
                <h2 className="font-display text-2xl text-equine-ink">{arenaBoard.share?.title || "Arena Schedule"}</h2>
                <div className="text-sm text-equine-inkMuted">
                  Shared arena availability and confirmed reservations.
                </div>
              </div>
            </div>
            <StatusPill tone={arenaBoard.share?.enabled ? "success" : "warning"}>
              {arenaBoard.share?.enabled ? "shared" : "paused"}
            </StatusPill>
          </div>
          {arenaBoard.share?.note && (
            <div className="text-sm text-equine-inkMuted leading-relaxed mb-4">{arenaBoard.share.note}</div>
          )}
          {(arenaBoard.blocks || []).length === 0 ? (
            <div className="text-equine-inkMuted text-sm py-6 text-center">No arena blocks shared yet.</div>
          ) : (
            <div className="space-y-3">
              {(arenaBoard.blocks || []).slice(0, 6).map((block) => (
                <div key={block.id} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="font-display text-2xl text-equine-ink">{block.title || block.arena_name || "Arena block"}</div>
                      <div className="text-sm text-equine-inkMuted">
                        {block.date || "Date TBD"} · {block.start_time || "—"} to {block.end_time || "—"} · {DURATION_LABEL[block.rental_duration] || "Flexible"}
                      </div>
                    </div>
                    <StatusPill tone={block.status === "open" ? "success" : block.status === "maintenance" ? "critical" : "info"}>
                      {String(block.status || "open").replace(/_/g, " ")}
                    </StatusPill>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}

      {/* ───── Curated Timeline ──────────────────────────────────────────── */}
      <Card className="mb-8" data-testid="owner-timeline-card">
        <div className="flex items-center justify-between mb-5 gap-4 flex-wrap">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center">
              <Heart strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
            </div>
            <div>
              <h2 className="font-display text-2xl text-equine-ink">Care Timeline</h2>
              <div className="text-sm text-equine-inkMuted">
                Recorded care for this horse: every care task the barn schedules and records.
              </div>
            </div>
          </div>
          {activeHorse?.guarded && !isMergedHorse(activeHorse) && (
            <Link to={`/owner/horses/${encodeURIComponent(activeHorse.id)}`} data-testid="guardian-horse-open"
              className="inline-flex min-h-11 items-center text-sm underline text-equine-ink">
              Documents and details for {activeHorse.name}
            </Link>
          )}
          {horses.length > 1 && (
            <div className="flex items-center gap-1.5 overflow-x-auto scrollbar-luxe">
              {horses.map((h) => (
                <button
                  key={h.id}
                  data-testid={`timeline-horse-${h.id}`}
                  onClick={() => setActiveHorseId(h.id)}
                  className={`shrink-0 px-3 py-1.5 rounded-full text-sm tracking-wide border transition-colors ${
                    activeHorseId === h.id
                      ? "bg-equine-chosen text-white border-equine-chosen"
                      : "bg-equine-card text-equine-inkMuted border-equine-hairline hover:border-equine-graphite"
                  }`}
                >
                  {h.name}{isMergedHorse(h) ? " (merged)" : ""}
                </button>
              ))}
            </div>
          )}
        </div>
        {activeHorseId ? (
          <><CuratedTimeline horseId={activeHorseId} />{!isOwner && <HorseIdentityEdit key={activeHorseId} horseId={activeHorseId} />}</>
        ) : (
          <div className="text-equine-inkMuted text-sm py-8 text-center">
            No horses linked yet.
          </div>
        )}
        {activeHorse && (
          <div className="mt-6 pt-5 border-t border-equine-hairline text-sm text-equine-inkMuted text-center">
            Viewing care for <span className="text-equine-ink font-medium">{activeHorse.name}</span>
          </div>
        )}
      </Card>

      {/* ───── Concierge form + request log ───────────────────────────── */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card className="lg:col-span-1">
          <h2 className="font-display text-2xl mb-4 text-equine-ink">Request a service</h2>
          <OperationalRecoveryStatus editor={editor}/>{editor.sourceError&&<p role="alert">{editor.sourceError}</p>}<fieldset disabled={editor.disabled}><form onSubmit={submit} className="space-y-3" data-testid="sr-form">
            <select
              required
              value={form.horse_id}
              onChange={(e) => setForm({ ...form, horse_id: e.target.value })}
              className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2"
            
              data-testid="sr-horse"
            >
              <option value="">Choose horse…</option>
              {horses.filter((h) => !isMergedHorse(h)).map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
            <select
              value={form.type}
              onChange={(e) => setForm({ ...form, type: e.target.value })}
              className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2"
            
              data-testid="sr-type"
            >
              <option value="extra_ride">Extra Ride</option>
              <option value="grooming">Grooming</option>
              <option value="body_clip">Body Clip</option>
              <option value="hand_walk">Hand Walking</option>
              <option value="lesson">Private Lesson</option>
              <option value="hauling">Hauling</option>
              <option value="show_prep">Show Prep</option>
              <option value="arena_use">Arena Use</option>
            </select>
            {form.type === "arena_use" && (
              <div className="space-y-3" data-testid="arena-request-fields">
                <input
                  value={form.arena_name}
                  onChange={(e) => setForm({ ...form, arena_name: e.target.value })}
                  placeholder="Arena name"
                  className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2"
                  data-testid="arena-request-name"
                />
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <input
                    type="date"
                    value={form.requested_date}
                    onChange={(e) => setForm({ ...form, requested_date: e.target.value })}
                    className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2"
                    data-testid="arena-request-date"
                  />
                  <input
                    type="time"
                    value={form.requested_time}
                    onChange={(e) => setForm({ ...form, requested_time: e.target.value })}
                    required={form.type === "arena_use"}
                    aria-label="Start time"
                    className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 disabled:opacity-50"
                    data-testid="arena-request-time"
                  />
                </div>
                <select
                  value={form.rental_duration}
                  onChange={(e) => setForm({ ...form, rental_duration: e.target.value })}
                  className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2"
                  data-testid="arena-request-duration"
                >
                  {DURATION_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>{option.label}</option>
                  ))}
                </select>
              </div>
            )}
            <textarea
              value={form.details}
              onChange={(e) => setForm({ ...form, details: e.target.value })}
              placeholder="Details / preferences"
              rows={4}
              className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2"
            />
            <button className="btn-primary w-full" data-testid="sr-submit">Submit Request</button>
          </form></fieldset>
        </Card>

        <Card className="lg:col-span-2">
          <h2 className="font-display text-2xl mb-4 text-equine-ink">Recent updates & requests</h2>{canDecide&&<><OperationalRecoveryStatus editor={decisionEditor}/>{decisionEditor.sourceError&&<p role="alert">{decisionEditor.sourceError}</p>}</>}
          {requests.length === 0 && (
            <div className="text-sm text-equine-inkMuted py-6 text-center">
              No requests yet.
            </div>
          )}
          {requests.map((s) => {
            const requestType = s.type || s.request_type || "request";
            const requestDetails = s.details || s.message || "No additional notes";
            return (
            <div key={s.id} className="py-3 hairline flex items-start gap-4 flex-wrap">
              <div className="flex-1 min-w-[200px]">
                <div className="text-equine-ink">
                  {/* FD-27: a request sent as its author sent it names no horse, and never borrows the active horse's name */}
                  {s.status === "sent" ? "Horse" : (s.horse_name || activeHorse?.name || "Horse")} — <span className="capitalize">{requestType.replace(/_/g, " ")}</span>
                </div>
                <div className="text-sm text-equine-inkMuted">
                  {requestDetails} · {fmtDate(s.created_at)}
                </div>
                {requestType === "arena_use" && (
                  <div className="text-sm text-equine-inkMuted mt-1">
                    {s.arena_name || "Arena"} · {s.requested_date || "Date TBD"} {s.requested_time || ""} · {DURATION_LABEL[s.rental_duration] || "Duration TBD"}
                  </div>
                )}
                {requestType === "arena_use" && s.status === "pending" && (
                  // FF-19-R003: a request is not a booking until the barn approves it.
                  <div className="text-sm text-equine-inkMuted mt-1" data-testid={`arena-request-under-review-${s.id}`}>
                    Under review: the arena is not booked until the barn approves this request.
                  </div>
                )}
                {s.status === "declined" && s.decline_reason && (
                  <div className="text-sm text-equine-inkMuted mt-1 italic">
                    Note from the barn: {s.decline_reason}
                  </div>
                )}
              </div>
              <StatusPill tone={
                s.status === "approved" ? "success" :
                s.status === "declined" || s.status === "sent" ? "neutral" : "warning"
              }>{s.status === "sent"
                  // FD-27 (lead, #1700, 29 Nov 00:37Z): the horse's owner removed this reader, so the barn's decision
                  // isn't theirs to see: the request reads as they sent it, and nothing after it.
                  ? `Sent on ${fmtDate(s.created_at)}`
                  : requestType === "arena_use"
                  ? (s.status === "pending" ? "under review" : s.status === "approved" && s.arena_projection?.state === "complete" ? "booked" : s.status)
                  : s.status}</StatusPill>
              {s.status === "pending" && canDecide && (
                <div className="flex items-center gap-2">
                  <button
                    disabled={decisionEditor.disabled} onClick={() => approve(s.id)}
                    data-testid={`approve-${s.id}`}
                    className="btn-secondary !py-1.5 !px-3 text-sm inline-flex items-center gap-1"
                  >
                    <Check className="w-3.5 h-3.5" /> Approve
                  </button>
                  <button
                    disabled={decisionEditor.disabled} onClick={() => openDecline(s)}
                    data-testid={`decline-${s.id}`}
                    className="!py-1.5 !px-3 text-sm inline-flex items-center gap-1 rounded-lg border border-equine-hairline text-equine-inkMuted hover:text-equine-ink hover:border-equine-graphite transition-colors"
                  >
                    <X className="w-3.5 h-3.5" /> Decline
                  </button>
                </div>
              )}
            </div>
            );
          })}
        </Card>
      </div>

      {/* ───── Decline modal ──────────────────────────────────────────── */}
      {declineFor && declineVisible && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-equine-navyDeep/40 backdrop-blur-sm px-4"
          data-testid="decline-modal"
          onClick={(e) => { if (e.target === e.currentTarget) decisionEditor.guardLeave(()=>setDeclineVisible(false)); }}
        >
          <div className="bg-equine-card border border-equine-hairline rounded-2xl shadow-xl max-w-md w-full p-6">
            <div className="uppercase tracking-[0.06em] text-sm text-equine-inkMuted mb-1">Decline request</div>
            <h3 className="font-display text-xl text-equine-ink mb-1">
              {declineRequest ? (
                <>{declineRequest.horse_name || "Horse"} · <span className="capitalize">{(declineRequest.type || declineRequest.request_type || "request").replace(/_/g, " ")}</span></>
              ) : requestsFailed ? "Your requests didn't load. Close this and try again."
                : requestsLoaded ? "This request is no longer on your list" : "Loading the request…"}
            </h3>
            <p className="text-sm text-equine-inkMuted mb-4">
              Add a brief, owner-facing note (optional). Keep it warm and professional — the owner will see this in their portal.
            </p>
            <textarea
              data-testid="decline-reason-input"
              value={declineReason}
              disabled={decisionEditor.disabled}
              onChange={(e) => setDeclineReason(e.target.value)}
              rows={3}
              maxLength={500}
              placeholder="e.g. Farrier visit scheduled the same morning — we'll book this for next week."
              className="w-full bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-[15px] text-equine-ink placeholder:text-equine-inkMuted focus:outline-none focus:border-equine-navy"
            />
            <div className="flex justify-end gap-2 mt-4">
              <button
                onClick={() => decisionEditor.guardLeave(()=>setDeclineVisible(false))}
                className="px-4 py-2 text-sm text-equine-inkMuted hover:text-equine-ink"
              >
                Cancel
              </button>
              <button
                data-testid="decline-confirm-btn"
                onClick={submitDecline}
                disabled={decisionEditor.disabled || !canDecline}
                className="btn-primary !py-2 !px-4 text-sm disabled:opacity-60"
              >
                {submittingDecline ? "Declining…" : "Decline request"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
