import HorseIdentityEdit from "../components/HorseIdentityEdit";
import useCareRead from "../hooks/useCareRead";
/**
 * OwnerCareLedger — Phase HorseOps-1E.
 *
 * Calm, owner-facing filtered view of a horse's care ledger plus the
 * "Ask the Barn" follow-up flow. Backend is authoritative on every
 * owner-safe projection; this component never decides what an owner
 * may see.
 *
 * Route: /owner/horses/:horseId  (mounted in App.js)
 */
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "../components/CareEditorStatus";
import React, { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import HorseHelp from "../components/HorseHelp";
import { Link, useParams, useLocation, useNavigate } from "react-router-dom";
import { returnTargetFor } from "../lib/navigationOrigin";
import { api, activeBarn, fmtDate, fmtTime, fmtDateTime, money } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import LeaseeGrantsPanel from "../components/LeaseeGrantsPanel";
import PlannedRidesPanel from "../components/PlannedRidesPanel";
import ShowApprovalsPanel from "../components/ShowApprovalsPanel";
import HorseLedgerAccessPanel from "../components/HorseLedgerAccessPanel";
import { ArrivalEntryLink } from "./HorseStays";
import { OWNER_SIDE } from "./HorseProfileEdit";
import HorseDocumentsSection from "../components/HorseDocumentsSection";
import HealthReviewGrantToggle from "../components/HealthReviewGrantToggle";
import EmergencyVetAuthorizationCard from "../components/EmergencyVetAuthorizationCard";
import StallRestPanel from "../components/StallRestPanel";
import CarePlanChangesPanel from "../components/CarePlanChangesPanel";
import ProviderDocumentsList from "../components/ProviderDocumentsList";
import DocumentHandoffsReceived from "../components/DocumentHandoffsReceived";
import HorseVisitPrepPanel from "../components/HorseVisitPrepPanel";
import OwnerDormantProvidersPanel from "../components/OwnerDormantProvidersPanel";
import OwnerHandoverPanel from "../components/OwnerHandoverPanel";
import TrainingEnrollmentsPanel from "../components/TrainingEnrollmentsPanel";
import TrainingProgramOwnerUpdates from "../components/TrainingProgramOwnerUpdates";
import TrainingWeekPanel from "../components/TrainingWeekPanel";
import OwnerProviderVisitsPanel from "../components/OwnerProviderVisitsPanel";
import OwnerProviderServices from "../components/OwnerProviderServices";
import { OwnerHorseServicePlans } from "../features/servicePlans/ServicePlanLinks";
import ProviderRecommendationsPanel from "../components/ProviderRecommendationsPanel";
import OwnerCareDetails, { OwnerCareSection } from "../components/OwnerCareDetails";
import { ClinicalAskProvider } from "../components/ClinicalCorrectionRequests";
import CuratedTimeline from "../components/CuratedTimeline";
import { ownerHorsePurpose } from "../lib/ownerHorsePurposes";
import LifeEventsPanel from "../components/LifeEventsPanel";
import IdentityCapabilitiesCard from "../components/IdentityCapabilitiesCard";
import HorseWeek from "../components/HorseWeek";
import OwnerWellnessPulse from "../components/OwnerWellnessPulse";
import OwnerCareRecords from "../components/OwnerCareRecords";
import OwnerIncidentsPanel from "../components/OwnerIncidentsPanel";
import HorsePassportView from "../components/HorsePassportView";
import HorseRelationshipsPanel from "../components/HorseRelationshipsPanel";
import { ownerRequestBody } from "../lib/ownerRequestBody";
import { browserZone, zoneOptions } from "../lib/barnZones";
import CareOwnerRequestDetails, { AFTERWARD_LABELS, CARE_MESSAGE_REMOVED, RequestMessages, answeredOff, careRequestsPath, isRequestFor, listFor, newRequestId,
  refused, requestPath, serverText, useRequestMessages } from "../components/CareOwnerRequestDetails";
import RequestDocuments, { asSent, DOCUMENT_REFUSED, useRequestDocuments } from "../components/RequestDocuments";
import useHashLanding from "../hooks/useHashLanding";
import { ownerRecordLink } from "../lib/historyRecordLinks";

// A server error, a timeout, too many reads at once or no answer at all is a failed read; anything else (a refusal, or
// an answer for another horse or account) leaves the horse unavailable.
const readFailed = (e) => (e?.response ? e.response.status >= 500 || [408, 429].includes(e.response.status)
  : Boolean(e?.isAxiosError || e?.code === "ECONNABORTED" || e?.message === "Network Error"));

const CARE_STATUS_COPY = {
  all_clear:            { label: "Care overview", message: "Review current instructions and recorded care activity below." },
  barn_reviewing:       { label: "Barn team reviewing", message: "The barn team is reviewing care for this horse." },
  follow_up_available:  { label: "Follow-up in progress", message: "A follow-up is with the barn team." },
};
// FF-11-R006: what is open and when care was last recorded, never a conclusion from what is missing.
function careStateCopy(state) {
  if (!state) return null;
  if (state.state === "alerts_open") return { label: "Barn team reviewing", message: "The barn team is reviewing an open alert for this horse." };
  if (state.state === "owner_request_open") return { label: "Follow-up in progress", message: "A follow-up is with the barn team." };
  if (state.state !== "nothing_open") return null;
  const last = state.last_recorded_at
    ? `The most recent care record is from ${fmtDateTime(state.last_recorded_at)}.`
    : "No care has been recorded for this horse yet.";
  return { label: "Care overview", message: `No open alerts or requests are recorded. ${last} This is not a statement about this horse's health.` };
}

const REQUEST_TYPES = [
  { value: "question",            label: "General question" },
  { value: "care_follow_up",      label: "Care follow-up" },
  { value: "appointment_request", label: "Appointment request" },
  { value: "other",               label: "Other" },
];
// FF-11-R002 (lead, B12): while Request a change shows, care changes and services are asked for there, so Ask the
// Barn keeps only a question and other. Its route still takes every type; requests already sent stay listed.
const ASKED_WITH_CHANGE_REQUESTS = new Set(["care_follow_up", "appointment_request"]);
// Who the services read may say a reader asks as (FF-11-R002), and the page's state before Request a change answers.
const ASKERS = new Set(["owner", "lessee"]);
const NO_CHANGE_REQUESTS = { list: null, asking: null };

// The list of requests sent with Ask the Barn says what it holds while a second list (change requests) sits beside it.
// Off, it keeps today's words.
const AskTheBarnWords = createContext(null);
const ASK_THE_BARN_WORDS = {
  title: "Barn Requests",
  note: "Showing up to 10 recent requests sent with Ask the Barn for this horse.",
  empty: "No recent requests sent with Ask the Barn were returned for this horse.",
};

const CONTACT_OPTIONS = [
  { value: "app",   label: "In-app" },
  { value: "email", label: "Email" },
  { value: "phone", label: "Phone" },
];

const STATUS_LABELS = { new: "New", in_progress: "In progress", resolved: "Resolved" };

const TRANSFER_SAFE_CATEGORIES = [
  { value: "identity_public", label: "Public identity" },
  { value: "ownership_record", label: "Ownership record" },
  { value: "care_summary", label: "Care summary" },
  // Founder 18c (FD11): health documents follow the horse; the transfer carries what they are and who filed them.
  // "Horse documents" as the horse's Care section names them (Coggins, CVI, vaccinations): not the Health Documents page.
  { value: "health_documents", label: "Horse documents" },
];

const TRANSFER_BLOCKED_CATEGORIES = [
  "Daily checks",
  "Alerts",
  "Private team notes",
  "Messages",
  "Invoices",
  "Provider data",
];

const Pill = ({ status }) => (
  <span
    data-testid={`owner-request-row-status-${status}`}
    className="text-sm tracking-[0.06em] uppercase px-2 py-0.5 rounded border border-equine-silver/25 text-equine-inkMuted"
  >
    {STATUS_LABELS[status] || status}
  </span>
);

const TrainingSummarySection = ({ summary, showEmpty = false }) => {
  const lessons = summary?.upcoming_lessons || [];
  const training = summary?.recent_training || [];
  const plans = summary?.active_plans || [];
  if (!lessons.length && !training.length && !plans.length) return showEmpty ? <p role="status">No shared training logs, lesson summaries or plan summaries were returned for this horse.</p> : null;

  return (
    <section
      data-testid="owner-training-summary"
      className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4"
    >
      <div className="label-eyebrow mb-3">Training & Lessons</div>
      <div className="grid gap-3">
        {lessons.map((lesson) => (
          <div key={lesson.id} data-testid={`owner-training-lesson-${lesson.id}`} className="rounded border border-equine-silver/10 bg-equine-silver/5 p-3">
            <div className="text-sm text-equine-silver/85">Lesson scheduled</div>
            <div className="text-sm text-equine-inkMuted mt-1">
              {[lesson.start_time ? `${fmtDate(lesson.start_time)} ${fmtTime(lesson.start_time)}` : null, lesson.trainer_name, lesson.focus].filter(Boolean).join(" · ")}
            </div>
          </div>
        ))}
        {training.map((row) => (
          <div key={row.id} data-testid={`owner-training-log-${row.id}`} className="rounded border border-equine-silver/10 bg-equine-silver/5 p-3">
            {row.cancelled === true && (
              <div className="text-sm text-equine-clay mb-1" data-testid={`owner-training-log-cancelled-${row.id}`}>
                <span>Cancelled</span>
                {row.cancelled_at && <> · <time dateTime={row.cancelled_at}>{/^\d{4}-\d{2}-\d{2}$/.test(row.cancelled_at) ? fmtDate(row.cancelled_at) : fmtDateTime(row.cancelled_at)}</time></>}
              </div>
            )}
            <div className="text-sm text-equine-silver/85">
              {[row.discipline || "Training update", row.date].filter(Boolean).join(" · ")}
            </div>
            <div className="text-sm text-equine-inkMuted mt-1">
              {[row.exercises, row.homework, row.rating != null && row.rating !== "" ? `Rating ${row.rating}/10` : null].filter(Boolean).join(" · ")}
            </div>
            {row.shared_at && (
              <div className="text-sm text-equine-inkMuted mt-1" data-testid={`owner-training-log-shared-${row.id}`}>
                Shared by your trainer
              </div>
            )}
          </div>
        ))}
        {plans.map((plan) => (
          <div key={plan.id} data-testid={`owner-training-plan-${plan.id}`} className="rounded border border-equine-silver/10 bg-equine-silver/5 p-3">
            <div className="text-sm text-equine-silver/85">{plan.goal || "Training plan"}</div>
            <div className="text-sm text-equine-inkMuted mt-1">
              {[plan.status, plan.trainer_name].filter(Boolean).join(" · ")}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
};

function RecentOwnerRequests({ requests, showEmpty = false }) {
  const words = useContext(AskTheBarnWords);
  if (!requests?.length && !showEmpty) return null;
  return <section className="rounded-lg border border-equine-hairline bg-equine-card p-4" data-testid="owner-recent-requests">
    <h2 className="label-eyebrow mb-3">{words?.title || "Recent Requests"}</h2>
    {(showEmpty || words) && <p className="text-sm text-equine-inkMuted mb-3">{words?.note || "Showing up to 10 recent care requests for this horse."}</p>}
    {requests?.length ? <ul className="space-y-4">{requests.map(request => <li key={request.id} data-testid={`owner-request-row-${request.id}`} className="space-y-2 text-sm">
      <div className="flex flex-wrap items-start justify-between gap-2">{!request.message && request.sender_deleted_at ? <p className="break-words">{CARE_MESSAGE_REMOVED}</p> : <p className="break-words">{request.message}</p>}<Pill status={request.status} /></div>
      {typeof request.staff_note === "string" && request.staff_note.trim() && <div className="border-l-2 border-equine-hairline pl-3"><div className="text-sm text-equine-inkMuted">Barn team note</div><p className="break-words">{request.staff_note}</p></div>}
    </li>)}</ul> : <p role="status">{words?.empty || "No recent care requests were returned for this horse."}</p>}
  </section>;
}

export default function OwnerCareLedger({ purpose = null }) {
  const { horseId } = useParams();
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const selectedPurpose = ownerHorsePurpose(purpose);
  // The app shell around this page is its main landmark (AppShell.jsx), so this is a plain box: one main per page.
  return <div className="min-h-screen bg-equine-black text-equine-ink"><ClinicalAskProvider key={JSON.stringify([horseId, user?.id, barn])} horseId={horseId}><OwnerCareLedgerBody key={JSON.stringify([horseId, user?.id, barn, user?.role, selectedPurpose?.key])} horseId={horseId} purpose={selectedPurpose} /></ClinicalAskProvider></div>;
}

function OwnerCareLedgerBody({ horseId, purpose: requestedPurpose }) {
  const scope = useOperationalContext();
  const { user } = scope;
  const [accessRead, setAccessRead] = useState(0);   // an accepted handover or ended access: Ledger access reads again
  const location = useLocation();
  const cameFrom = returnTargetFor(location);   // FF-06-R009: Back returns to the page this was opened from
  const navigate = useNavigate();
  const origin = new URLSearchParams(location.search).get("from");
  const staffPreview = ["admin", "barn_manager"].includes(user?.role);
  const [visitProviders, setVisitProviders] = useState([]);   // the providers on this horse's visits (FF-46-R002)
  const purpose = staffPreview ? null : requestedPurpose;
  const returnPurpose = purpose || ownerHorsePurpose(origin);
  // A guardian reaches a minor's horse from the Owner Portal: /my-horses refuses a parent.
  const guardian = user?.role === "parent";
  const backTo = staffPreview ? "/horses" : guardian ? "/owner-portal" : returnPurpose?.home || (origin === "care" ? "/my-horses/care" : "/my-horses");
  const backLabel = staffPreview ? "Back to Horses" : guardian ? "Back to Owner Portal" : returnPurpose ? `Back to ${returnPurpose.title}` : "Back to My Horses";
  const [data, setData] = useState(null);
  const [err, setErr]   = useState(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [transferOpen, setTransferOpen] = useState(false);
  const [requestNotice, setRequestNotice] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const readEpoch = useRef(0);
  const [familyRefresh, setFamilyRefresh] = useState(0);
  const [lifeShown, setLifeShown] = useState(false);   // FF-06-R003: the life events panel shows, so the history may open it
  const [passportShown, setPassportShown] = useState(false);   // FF-06-R009: a passport section is on the page
  // FF-06-R004: a decision or save in HorseIdentityEdit (which can settle a disputed field) and Refresh care ask
  // HorsePassportView to read again in place, so its section, its link and a #passport landing don't flicker or jump.
  const [passportRead, setPassportRead] = useState(0);
  const [canShare, setCanShare] = useState(false);   // FF-07-R009: this person can share (the ledger access panel says)
  const [shareTarget, setShareTarget] = useState(false);   // and there is something for a Share Passport link to land on
  // FF-11-R002: what Request a change's reads said (its list, and who the services read says this reader asks as). Ask
  // the Barn drops the two types Request a change asks for exactly where Request a change shows to this reader.
  const [changeRequests, setChangeRequests] = useState(NO_CHANGE_REQUESTS);
  const changeRequestsOn = ASKERS.has(changeRequests.asking);

  const read=useCareRead(()=>{setData(null);setDrawerOpen(false);setTransferOpen(false);},horseId);
  const refetch = useCallback(() => {
    const epoch = ++readEpoch.current;
    setErr(null); setRefreshing(true);
    return read(`/horse-ledger/${encodeURIComponent(horseId)}/owner-summary`)
      .then((r) => {
        if (r.data?.horse_id !== horseId) throw new Error("The horse care record could not be confirmed.");
        if (epoch === readEpoch.current) { setData(r.data); setErr(null); }
      })
      .catch((e) => {
        if (epoch !== readEpoch.current) return;
        setData(null); setDrawerOpen(false); setTransferOpen(false); setPassportShown(false);
        // FF-07-R009: the ledger access panel goes with the page, so its share is no target: a Share Passport link
        // followed meanwhile isn't latched as opened, and the new panel opens it once the page is back.
        setShareTarget(false);
        // FF-06-R009: a read that failed is not a horse that isn't theirs. A refusal (or an answer that isn't for this
        // horse, or a changed account) says unavailable; a server error or no answer says it could not be loaded.
        setErr(readFailed(e) ? "This horse's care could not be loaded. Try again in a moment."
          : purpose ? "This view is unavailable in this account or facility. Return to the horse chooser or try again."
            : "Care is unavailable in this account or facility. Go back or try again.");
      })
      .finally(() => { if (epoch === readEpoch.current) setRefreshing(false); });
  }, [horseId,read,purpose]);

  useEffect(() => {
    refetch();
    const resume = () => { if (document.visibilityState === "visible") refetch(); };
    window.addEventListener("focus", resume);
    document.addEventListener("visibilitychange", resume);
    return () => { readEpoch.current += 1; window.removeEventListener("focus", resume); document.removeEventListener("visibilitychange", resume); };
  }, [refetch]);
  useEffect(() => { if (data && new URLSearchParams(location.search).get("careDraft") === "transfer") setTransferOpen(true); }, [data, location.search]);
  // FF-06-R009: a link to this page's care history or passport lands on it, and stays there while panels above load.
  // A passport link waits until there is a passport on the page, so it never lands on an empty place.
  // FF-07-R009: and so do links to its relationships, its ledger access and the share (which opens it).
  // A share link waits for the share (or what the panel says instead), however long its read takes.
  // Once a share link has landed, the page stays landed for that navigation: a new panel (an accepted handover reads
  // Ledger access again) or the share closed and opened again moves nothing, and a share opened isn't opened again.
  // A failed read is no landing to keep: Try again lands on what it brings, the share it opens included.
  const sharingNow = location.hash === "#share-passport";
  const [shareLandedFor, setShareLandedFor] = useState(null);
  const [shareOpenedFor, setShareOpenedFor] = useState(null);
  useEffect(() => {
    if (!sharingNow || !shareTarget) return;
    if (shareTarget !== "failed") setShareLandedFor(location.key);
    if (shareTarget === "share") setShareOpenedFor(location.key);
  }, [sharingNow, shareTarget, location.key]);
  const shareLanded = sharingNow && shareLandedFor === location.key;
  const shareOpened = sharingNow && shareOpenedFor === location.key;
  useHashLanding(Boolean(data) && (location.hash !== "#passport" || passportShown) && (location.hash !== "#life-events" || lifeShown)
                 && (!sharingNow || Boolean(shareTarget) || shareLanded),
                 ["care-history", "passport", "relationships", "ledger-access", "share-passport", "incidents", "life-events", "care-health"]);
  // FF-06-R003 (Q8): a history entry opens where this page shows its record to this reader, only while it is shown
  // (lib/historyRecordLinks): the Health section's veterinary records, the life events panel or the passport.
  const vetShown = (data?.visible_sections?.health?.vet_records_recent?.length || 0) > 0;
  const recordLink = useCallback((ev) => ownerRecordLink(ev, { here: `${location.pathname}${location.search}`, lifeShown,
    passportShown, vetShown }), [location.pathname, location.search, lifeShown, passportShown, vetShown]);
  // A link that asked for one of these panels hears when it is refused; a failure is said wherever it happens.
  const askedFor = (...ids) => ids.some((id) => location.hash === `#${id}`);
  // As BackLink does: through history when the origin is entries back, so no new entry offers a way "back" here.
  const backThroughHistory = (event) => {
    if (!cameFrom?.origin || !cameFrom.steps || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(-cameFrom.steps);
  };
  const originIsHome = !cameFrom?.origin || cameFrom.to.split(/[?#]/)[0] === backTo;

  // The error state keeps the way back the page had: to where the person came from (its filters kept), and home.
  if (err)   return <div className="p-6 text-equine-inkMuted space-y-4" data-testid="owner-care-error"><p role="alert">{err}</p>
    {!originIsHome && <Link to={cameFrom.to} state={{ appBack: true }} onClick={backThroughHistory} className="underline block"
      data-testid="owner-care-error-back">Back</Link>}
    <Link to={cameFrom?.origin && originIsHome ? cameFrom.to : backTo} state={cameFrom?.origin && originIsHome ? { appBack: true } : undefined}
      onClick={originIsHome ? backThroughHistory : undefined} className="underline">{backLabel}</Link>
    <button type="button" onClick={refetch} className="btn-secondary">Try again</button></div>;
  if (!data) return <div className="p-6 text-equine-inkMuted" data-testid="owner-care-loading">Loading…</div>;

  const statusCopy = careStateCopy(data.care_state) || CARE_STATUS_COPY[data.care_status] || { label: "Status unavailable", message: "Current care status could not be confirmed. Ask the barn to review it." };

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6" data-testid="owner-care-ledger">
      {requestNotice && <p role="status">{requestNotice}</p>}
      <Link to={cameFrom?.origin ? cameFrom.to : backTo} state={cameFrom?.origin ? { appBack: true } : undefined}
        onClick={backThroughHistory}
        className="inline-block underline underline-offset-4 min-h-[44px] py-2" data-testid="owner-care-back">
        {originIsHome ? backLabel : "Back"}</Link>
      <header className="space-y-2">
        <div className="label-eyebrow">{purpose ? "This Horse" : "Care Ledger"}</div>
        <h1 className="text-3xl sm:text-4xl font-serif text-equine-silver"><Link to={backTo} title="Open this feature's home" data-testid="feature-home-title" className="rounded-sm hover:underline underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4">{purpose?.title || "This Horse's Care"}</Link></h1>
      {(!purpose || purpose.key === "requests") && <HorseIdentityEdit horseId={horseId} onChanged={() => { refetch(); setPassportRead((n) => n + 1); }} />}
      {purpose && <p className="text-lg" data-testid="owner-purpose-horse">{data.visible_sections?.identity?.name || "Selected horse"}</p>}
      <ArrivalEntryLink horseId={horseId} />
      {/* FF-06-R010 (a): the owner side edits the profile details on their own page. A manager's preview isn't the owner
          side (they edit from the horse's page). A person the server won't let save is told so there. */}
      {!purpose && OWNER_SIDE.includes(user?.role)
        && <Link to={`/horses/${encodeURIComponent(horseId)}/edit`} data-testid="owner-profile-edit-link"
          className="block underline underline-offset-4 min-h-[44px] py-2">Edit Profile</Link>}
      {!purpose && <HorseHelp horseId={horseId} />}
      </header>

      {!purpose && <>
      {/* FF-46-R009 part C: a provider handing over, for the owner side to answer (hidden while there's none, or the
          feature is off). First of all: it's a decision waiting, and a notice lands on it. */}
      <OwnerHandoverPanel horseId={horseId} onDecided={() => setAccessRead((read) => read + 1)} />
      {/* FF-46-R009 part A: a provider inactive for a year who can still see this horse. Hidden while there's none. */}
      <OwnerDormantProvidersPanel horseId={horseId} onEnded={() => setAccessRead((read) => read + 1)} />
      {/* FF-46-R008-F1: the horse's provider visits, and sharing what a provider wrote (hidden while the feature is off).
          Above the panels that load later, and a notice's link must land on it, not where it was a moment before. Only
          a handover or dormant-provider row above it, rare and read at the same moment, can move that landing. */}
      <OwnerProviderVisitsPanel horseId={horseId} onProviders={setVisitProviders} />
      {/* FF-46-R002: the owner side's service requests, behind their own reads (service_menu), below the visits so they
          never move a visit notice's landing. The providers to ask are those on this horse's visits, so asking also
          needs provider_visits on; a person's own requests, and withdrawing one, don't. Not in a manager's preview. */}
      {!staffPreview && <OwnerProviderServices horseId={horseId} providers={visitProviders} />}
      {/* FF-46-R006: the owner side's recurring service plans for this horse, when there are any (hidden while off). */}
      {!staffPreview && <OwnerHorseServicePlans horseId={horseId} />}
      <ProviderRecommendationsPanel key={horseId} horseId={horseId} side="owner" />
      {/* FF-26-R004: a provider's visit prep for this horse (hidden while there is none, or the feature is off). */}
      <HorseVisitPrepPanel horseId={horseId} testid="owner-visit-prep" />
      {/* FF-13-R001 (D1): the horse's training programs; the owner side accepts or declines a proposal and may end one.
          Below the provider visits so it never moves their landing; hidden while programs are off. */}
      <section className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mt-4 empty:hidden">
        <TrainingEnrollmentsPanel horseId={horseId} />
      </section>
      {!staffPreview && <TrainingWeekPanel horseId={horseId} user={user} scope={scope} ownerView />}
      <div id="life-events"><LifeEventsPanel horseId={horseId} onShown={setLifeShown} /></div>
      {/* care_status banner */}
      <section
        data-testid="owner-care-status"
        data-status={data.care_status}
        data-state={data.care_state?.state}
        className="rounded-lg border border-equine-silver/15 bg-equine-black/40 p-5"
      >
        <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted mb-1">
          {statusCopy.label}
        </div>
        <div className="text-[15px] text-equine-silver/90">{statusCopy.message}</div>
      </section>

      {/* summary cards */}
      <section className="grid sm:grid-cols-2 gap-3">
        {(data.summary_cards || []).map((c) => (
          <div
            key={c.key}
            data-testid={`owner-summary-card-${c.key}`}
            className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4"
          >
            <div className="label-eyebrow">{c.label}</div>
            <div className="text-sm text-equine-silver/80 mt-2">{c.message}</div>
          </div>
        ))}
      </section>

      <TrainingSummarySection summary={data.training_summary} />
      <div className="flex flex-wrap gap-x-6">
        <Link to={`${location.pathname}${location.search}#care-history`} className="inline-flex items-center min-h-11 underline">View recent care activity</Link>
        {/* FF-06-R009: offered only while the passport section is on the page (it hides when the read is off or refused). */}
        {passportShown && <Link to={`${location.pathname}${location.search}#passport`} className="inline-flex items-center min-h-11 underline"
          data-testid="owner-passport-link">Passport</Link>}
        {/* FF-07-R009 (lead L1): the reviewed share below, offered only to someone the panel says can share. */}
        {canShare && <Link to={`${location.pathname}${location.search}#share-passport`} className="inline-flex items-center min-h-11 underline"
          data-testid="owner-share-passport-link">Share Passport</Link>}
      </div>
      <OwnerCareDetails sections={data.visible_sections} />
      <OwnerWellnessPulse horseId={horseId} />
      <OwnerCareRecords horseId={horseId} />
      {/* FF-41-R003 PR 1: the horse's incidents as the owner side reads them; an incident notice lands here. */}
      <OwnerIncidentsPanel horseId={horseId} />
      <section id="care-history" aria-labelledby="care-history-title" className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-3">
        <h2 id="care-history-title" className="font-display text-3xl">Recent Care Activity</h2>
        <p>{data.visible_sections?.identity?.name || "Selected horse"}</p>
        <p className="text-sm text-equine-inkMuted">Recent recorded care milestones. Current care instructions are shown separately above.</p>
        <CuratedTimeline horseId={horseId} ownerView limit={40} recordLink={recordLink}/>
      </section>
      <HorseWeek horseId={horseId} />
      </>}
      {!staffPreview && (!purpose || purpose.key === "training") && <TrainingProgramOwnerUpdates horseId={horseId} refreshVersion={familyRefresh} />}
      {purpose?.key === "training" && <section className="space-y-4" data-testid="owner-purpose-training">
        <p className="text-sm text-equine-inkMuted">Recent shared training, returned lesson and plan summaries, and recorded riding instructions. This is not a complete training history.</p>
        <TrainingSummarySection summary={data.training_summary} showEmpty />
        <OwnerCareSection name="riding_training" sections={data.visible_sections} />
      </section>}
      {purpose?.key === "health" && <section className="space-y-4" data-testid="owner-purpose-health">
        <p className="text-sm text-equine-inkMuted">Recorded health information and the existing documents available for this horse.</p>
        <OwnerCareSection name="health" sections={data.visible_sections} />
        <HorseDocumentsSection horseId={horseId} testid="owner-horse-documents" />
        <HealthReviewGrantToggle horseId={horseId} />
        <ProviderDocumentsList horseId={horseId} testid="owner-provider-documents" />
        {/* FF-26-R006: documents a provider handed to this person for this horse (hidden while there are none). */}
        <DocumentHandoffsReceived horseId={horseId} testid="owner-document-handoffs" />
      </section>}
      {(!purpose || purpose.key === "requests") && <OwnerChangeRequests horseId={horseId} refreshVersion={familyRefresh} onAvailability={setChangeRequests} />}
      {purpose?.key === "requests" && <AskTheBarnWords.Provider value={changeRequests.list === "on" ? ASK_THE_BARN_WORDS : null}>
        <RecentOwnerRequests requests={data.recent_owner_requests} showEmpty />
      </AskTheBarnWords.Provider>}
      {purpose && <Link className="inline-flex min-h-11 items-center underline" to={`/owner/horses/${encodeURIComponent(horseId)}?from=${purpose.key}`}>View full horse care</Link>}
      <button type="button" onClick={() => {
        refetch();
        setFamilyRefresh(version => version + 1);
        setPassportRead((n) => n + 1);
      }} disabled={refreshing} className="btn-secondary">{refreshing ? "Refreshing…" : purpose ? `Refresh ${purpose.title.toLowerCase()}` : "Refresh care"}</button>

      {(!purpose || purpose.key === "requests") && !data.owner_writes_closed && <button
        type="button"
        onClick={() => setDrawerOpen(true)}
        data-testid="owner-request-ask-button"
        className="min-h-11 w-full sm:w-auto text-sm tracking-[0.06em] uppercase border border-equine-silver/30 bg-equine-silver/10 hover:bg-equine-silver/20 text-equine-silver px-5 py-2.5 rounded"
      >
        Ask the Barn
      </button>}

      {!purpose && <>
      <PassportTransferPanel
        horseId={horseId}
        onOpenTransfer={() => setTransferOpen(true)}
        canStart={!data.owner_writes_closed && !data.transfer_closed}
      />

      {/* FF-06-R004: the passport as one projection (hidden unless HLC_FEATURES=passport_projection) */}
      <div id="passport"><HorsePassportView horseId={horseId} purpose="owner_view" reread={passportRead} onShown={setPassportShown} /></div>

      {/* G1 WS-E: stall rest and care-plan changes, as the owner may see them */}
      <StallRestPanel horseId={horseId} readOnly />
      <CarePlanChangesPanel horseId={horseId} ownerView />

      {/* FF-07-R001: everyone this horse is related to, in one read (hidden unless the viewer may see it) */}
      <section id="relationships" data-testid="owner-relationships-section" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 empty:hidden">
        <HorseRelationshipsPanel horseId={horseId} showUnavailable={askedFor("relationships")} showFailure />
      </section>

      {/* FD-2026-09-09-08: leasee access, owner oversight (hidden unless the viewer may see it) */}
      <section
        data-testid="owner-leasee-access-section"
        className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 empty:hidden"
      >
        <LeaseeGrantsPanel horseId={horseId} />
        {/* FF-07-R002 slice R: the lessee's planned rides (hidden while the feature is off) */}
        <PlannedRidesPanel horseId={horseId} className="mt-4" />
        {/* FF-07-R002 slice S: asking for and approving a show (hidden while the feature is off) */}
        <ShowApprovalsPanel horseId={horseId} className="mt-4" />
      </section>

      {/* FD-2026-09-09-27 / -28: who else may read this horse's ledger; the owner decides and may end any access */}
      <section
        id="ledger-access"
        data-testid="owner-ledger-access-section"
        className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 empty:hidden"
      >
        <HorseLedgerAccessPanel key={accessRead} horseId={horseId} showUnavailable={askedFor("ledger-access", "share-passport")}
          showFailure startShare={askedFor("share-passport") ? location.key : null} shareOpened={shareOpened} onCanShare={setCanShare}
          onShareTarget={setShareTarget} />
      </section>

      {/* G1 A9 (D-V11): the horse's certificates, the owner's documents */}
      <HorseDocumentsSection horseId={horseId} testid="owner-horse-documents" />
      {/* FF-10-R007 slice 3: the owner's grant of document review (hidden unless the review lane is on) */}
      <HealthReviewGrantToggle horseId={horseId} />

      {/* G1 WS-E (HLF-116): the owner's standing emergency vet authorization */}
      <EmergencyVetAuthorizationCard horseId={horseId} />

      {/* FD-2026-09-09-28 (A8): the owner sees every provider report on their horse */}
      <ProviderDocumentsList horseId={horseId} testid="owner-provider-documents" />
      {/* FF-26-R006: documents a provider handed to this person for this horse (hidden while there are none). Here as
          well as in the health view: a parent or a rider who owns the horse has this page and not that one. */}
      <DocumentHandoffsReceived horseId={horseId} testid="owner-document-handoffs" />

      <AskTheBarnWords.Provider value={changeRequests.list === "on" ? ASK_THE_BARN_WORDS : null}>
        <RecentOwnerRequests requests={data.recent_owner_requests} />
      </AskTheBarnWords.Provider>
      {/* FF-06-R011: the owner side reads which identity actions exist for its horse, who holds each and why the rest
          are unavailable. Last on the page, so it never moves a link's landing; hidden where the server has no answer. */}
      {!staffPreview && <IdentityCapabilitiesCard key={`capabilities-${horseId}`} horseId={horseId} />}
      </>}

      {drawerOpen ? (
        <OwnerRequestDrawer horseId={horseId} changeRequestsOn={changeRequestsOn} onClose={() => setDrawerOpen(false)} onSaved={() => { setDrawerOpen(false); setRequestNotice("Your request is recorded in the care ledger. A separate staff notification was not sent."); refetch(); }} />
      ) : null}

      {transferOpen ? (
        <PassportTransferDrawer
          key={horseId} horseId={horseId}
          onClose={() => setTransferOpen(false)}
        />
      ) : null}
    </div>
  );
}

function PassportTransferPanel({ horseId, onOpenTransfer, canStart }) {
  return (
    <section
      data-testid="horse-passport-transfer-panel"
      className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4"
    >
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="min-w-0">
          <div className="label-eyebrow">Horse Passport</div>
          <div className="text-sm text-equine-silver/80 mt-2">
            Transfer safe passport contents when ownership changes.
          </div>
        </div>
        <div className="flex flex-col sm:flex-row gap-2">
          <Link
            to={`/horse-transfers?horse_id=${encodeURIComponent(horseId)}`}
            data-testid="horse-passport-transfer-pending-link"
            className="min-h-11 inline-flex items-center justify-center text-sm tracking-[0.06em] uppercase border border-equine-silver/20 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-silver/10 px-4 py-2 rounded"
          >
            Pending
          </Link>
          {canStart && <button
            type="button"
            onClick={onOpenTransfer}
            data-testid="horse-passport-transfer-start"
            className="min-h-11 text-sm tracking-[0.06em] uppercase border border-equine-silver/30 bg-equine-silver/10 hover:bg-equine-silver/20 text-equine-silver px-4 py-2 rounded"
          >
            Start Transfer
          </button>}
        </div>
      </div>
    </section>
  );
}

function PassportTransferDrawer({ horseId, onClose }) {
  const [newOwnerUserId, setNewOwnerUserId] = useState("");
  const [destinationBarnId, setDestinationBarnId] = useState("");
  const [categories, setCategories] = useState(new Set(TRANSFER_SAFE_CATEGORIES.map((c) => c.value)));
  const [preview, setPreview] = useState(null);
  const [created, setCreated] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);

  const editor = useCareEditor({ name: "transfer", subjectId: horseId,
    form: { newOwnerUserId, destinationBarnId, categories: Array.from(categories), createdId: created?.id || null },
    setForm: saved => { setNewOwnerUserId(saved.newOwnerUserId || ""); setDestinationBarnId(saved.destinationBarnId || ""); setCategories(new Set(saved.categories || [])); setCreated(saved.createdId ? { id: saved.createdId } : null); setPreview(null); },
    // The created transfer's id lives only in this copy, and reopening the drawer to cancel it needs that id.
    retainOnSuccess: (_result, action) => action === "create",
    label: "Horse passport transfer", onSuccess: async (result, action) => {
      if (action === "cancel") { onClose(); return; }
      setCreated(result);
      const current = editor.capture();
      try { const response = await api.get(`/horse-transfers/${result.id}/export-preview`, editor.requestConfig); if (current()) setPreview(response.data); }
      catch { if (current()) setError("The transfer was created. Its current preview could not be loaded; retry the preview below."); }
    }, onLock: () => { setCreated(null); setPreview(null); } });
  const toggle = (value) => {
    const next = new Set(categories);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    setCategories(next);
  };

  const createTransfer = async () => {
    if (editor.disabled) return;
    setError(null);
    setPreview(null);
    if (!newOwnerUserId.trim()) {
      setError("New owner user ID is required.");
      return;
    }
    setSaving(true);
    try {
      const response = await editor.execute("create", {
        horse_id: horseId,
        new_owner_user_id: newOwnerUserId.trim(),
        destination_barn_id: destinationBarnId.trim() || null,
        categories: Array.from(categories),
      });
      if (!response) return;

    } catch (e) {
      setError(e?.response?.data?.detail || "Could not start transfer.");
    } finally {
      setSaving(false);
    }
  };

  const reloadPreview = async () => {
    if (!created?.id || editor.locked) return;
    const current = editor.capture();
    try { const response = await api.get(`/horse-transfers/${created.id}/export-preview`, editor.requestConfig); if (current()) setPreview(response.data); }
    catch { if (current()) setError("The transfer preview is unavailable in the current context."); }
  };
  const cancelTransfer = async () => {
    if (!created?.id || editor.disabled) return;
    setSaving(true);
    setError(null);
    try {
      if (!await editor.execute("cancel", { transfer_id: created.id })) return;
      onClose();
    } catch (e) {
      setError(e?.response?.data?.detail || "Could not cancel transfer.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-stretch justify-end" data-testid="horse-passport-transfer-drawer">
      <div className="flex-1 bg-equine-black/70 backdrop-blur-sm" onClick={() => editor.guardLeave(onClose)} />
      <div className="h-full max-h-dvh w-full max-w-md bg-equine-black border-l border-equine-silver/15 flex flex-col">
        <header className="shrink-0 px-5 py-4 border-b border-equine-silver/10 flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="label-eyebrow text-equine-inkMuted">Horse Passport</div>
            <div className="text-[18px] font-serif text-equine-silver mt-1">Ownership Transfer</div>
          </div>
          <button
            type="button"
            onClick={() => editor.guardLeave(onClose)}
            disabled={saving || editor.disabled}
            aria-label="Close"
            data-testid="horse-passport-transfer-close"
            className="min-h-11 min-w-11 rounded border border-equine-silver/15 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-silver/10 disabled:opacity-40"
          >
            ×
          </button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 pb-6 space-y-4">
          <CareEditorStatus editor={editor} />
          {created?.id && !preview && <button type="button" className="btn-secondary" disabled={editor.locked} onClick={reloadPreview}>Load current transfer preview</button>}
          <label className="block">
            <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">New owner user ID</span>
            <input
              value={newOwnerUserId}
              onChange={(e) => setNewOwnerUserId(e.target.value)}
              disabled={(Boolean(created)) || editor.busy || editor.pending || editor.locked}
              data-testid="horse-passport-transfer-new-owner"
              className="min-h-11 w-full bg-equine-black/60 border border-equine-silver/15 rounded px-3 py-2 text-sm text-equine-silver focus:border-equine-silver/35 outline-none disabled:opacity-60"
            />
          </label>
          <label className="block">
            <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">Destination barn ID</span>
            <input
              value={destinationBarnId}
              onChange={(e) => setDestinationBarnId(e.target.value)}
              disabled={(Boolean(created)) || editor.busy || editor.pending || editor.locked}
              data-testid="horse-passport-transfer-destination-barn"
              className="min-h-11 w-full bg-equine-black/60 border border-equine-silver/15 rounded px-3 py-2 text-sm text-equine-silver focus:border-equine-silver/35 outline-none disabled:opacity-60"
            />
          </label>
          <div>
            <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted mb-2">Transfer contents</div>
            <div className="space-y-2">
              {TRANSFER_SAFE_CATEGORIES.map((category) => (
                <label
                  key={category.value}
                  className="flex items-center gap-3 rounded border border-equine-silver/10 bg-equine-silver/5 px-3 py-2"
                >
                  <input
                    type="checkbox"
                    checked={categories.has(category.value)}
                    onChange={() => toggle(category.value)}
                    disabled={(Boolean(created)) || editor.busy || editor.pending || editor.locked}
                    data-testid={`horse-passport-transfer-category-${category.value}`}
                  />
                  <span className="text-sm text-equine-silver/85">{category.label}</span>
                </label>
              ))}
            </div>
          </div>
          <div>
            <div className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted mb-2">Blocked pending policy</div>
            <div className="flex flex-wrap gap-2">
              {TRANSFER_BLOCKED_CATEGORIES.map((label) => (
                <span
                  key={label}
                  data-testid={`horse-passport-transfer-blocked-${label.toLowerCase().replaceAll(" ", "-")}`}
                  className="text-sm border border-equine-silver/10 bg-equine-silver/5 text-equine-inkMuted rounded px-2 py-1"
                >
                  {label}
                </span>
              ))}
            </div>
          </div>
          {preview ? (
            <section
              data-testid="horse-passport-transfer-preview"
              className="rounded border border-equine-silver/10 bg-equine-silver/5 p-3"
            >
              <div className="label-eyebrow mb-2">Export Preview</div>
              <div className="text-sm text-equine-inkMuted">
                {preview.categories?.length || 0} safe categories ready for new-owner acceptance.
              </div>
              <pre className="mt-3 max-h-48 overflow-auto whitespace-pre-wrap text-sm text-equine-inkMuted">
                {JSON.stringify(preview, null, 2)}
              </pre>
            </section>
          ) : null}
          {error ? (
            <div
              data-testid="horse-passport-transfer-error"
              className="text-sm text-equine-inkMuted border border-equine-silver/30 bg-equine-silver/5 px-3 py-2 rounded"
            >
              {error}
            </div>
          ) : null}
        </div>
        <footer className="shrink-0 px-5 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] border-t border-equine-silver/10 flex justify-end gap-2">
          {created ? (
            <button
              type="button"
              onClick={cancelTransfer}
              disabled={saving || editor.disabled}
              data-testid="horse-passport-transfer-cancel"
              className="min-h-11 text-sm tracking-[0.06em] uppercase text-equine-inkMuted px-4 py-2 hover:text-equine-ink disabled:opacity-40"
            >
              Cancel Request
            </button>
          ) : null}
          <button
            type="button"
            onClick={created ? onClose : createTransfer}
            disabled={saving || editor.disabled}
            data-testid="horse-passport-transfer-submit"
            className="min-h-11 text-sm tracking-[0.06em] uppercase bg-equine-silver/15 hover:bg-equine-silver/25 text-equine-silver border border-equine-silver/25 px-5 py-2 rounded disabled:opacity-40"
          >
            {saving ? "Working…" : created ? "Done" : "Create Preview"}
          </button>
        </footer>
      </div>
    </div>
  );
}

export function OwnerRequestDrawer({ horseId, changeRequestsOn = false, onClose, onSaved }) {
  const [chosenType, setType] = useState("question");
  const [contact, setContact] = useState("app");
  const [message, setMessage] = useState("");
  const [saving, setSaving]   = useState(false);
  const [error, setError]     = useState(null);
  const [submission, setSubmission] = useState(null);
  // FF-11-R002: with Request a change on the page, a care follow-up or an appointment isn't offered here. A type no
  // longer offered reads as a question; a request already sent keeps the type it went with (shown, never changed).
  const offeredTypes = changeRequestsOn ? REQUEST_TYPES.filter((r) => !ASKED_WITH_CHANGE_REQUESTS.has(r.value)) : REQUEST_TYPES;
  // A care follow-up or an appointment chosen (or restored) before the list said Request a change is open stays shown, but
  // it isn't sent from here: Send waits for another type. Any other type no longer offered reads as a question.
  const retired = !submission && changeRequestsOn && ASKED_WITH_CHANGE_REQUESTS.has(chosenType);
  const type = submission || retired || offeredTypes.some((r) => r.value === chosenType) ? chosenType : "question";
  const typeOptions = offeredTypes.some((r) => r.value === type) ? offeredTypes : [...offeredTypes, ...REQUEST_TYPES.filter((r) => r.value === type)];
  const gate = useRef(false);
  const scope = useOperationalContext(() => { setMessage(""); setSubmission(null); setSaving(false); onClose(); });
  const firstHorse = useRef(horseId), currentHorse = useRef(horseId); currentHorse.current = horseId;
  const locked = scope.locked || firstHorse.current !== horseId;
  const lock = scope.lock;
  useEffect(() => { if (firstHorse.current !== horseId) lock(); }, [horseId, lock]);
  const capture = () => { const current = scope.capture(), capturedHorse = horseId; return () => current() && currentHorse.current === capturedHorse && firstHorse.current === capturedHorse; };
  const recovery = useProtectedDraft({ adapter: "owner_request", subjectId: horseId, enabled: !locked,
    value: { request_type: type, preferred_contact: contact, message, submission }, label: "Owner request",
    onRestore: (value) => { if (locked) return; setType(value.request_type || "question"); setContact(value.preferred_contact || "app"); setMessage(value.message || ""); setSubmission(value.submission || null); },
    onLock: scope.lock,
    onSubmit: () => save(), onDiscard: () => { setType("question"); setContact("app"); setMessage(""); } });
  const close = () => recovery.guardLeave(onClose);

  const finish = async (current) => {
    if (!current()) return false;
    await recovery.complete(); if (!current()) return false; setSubmission(null); onSaved(); return true;
  };
  const save = async () => {
    if (locked || gate.current || !recovery.ready || retired) return false;
    const current = capture();
    setError(null);
    if (!submission && !message.trim()) { setError("Please add a short message."); return false; }
    if (!submission && message.length > 1000) { setError("Message too long."); return false; }
    gate.current = true; setSaving(true); let submitted = false;
    try {
      if (submission) {
        if (!submission.request_id) { setError("This older request has no confirmation reference. Review your request history; it will not be sent again automatically."); return false; }
        const { data: receipt } = await api.get(`/horse-ledger/${encodeURIComponent(horseId)}/owner-service-requests/create-receipts/${encodeURIComponent(submission.request_id)}`, scope.requestConfig);
        if (!current()) return false;
        if (receipt.state === "complete" && receipt.request) return await finish(current);
        setError("The request outcome is still unknown. Keep this reference and check again; another request was not sent."); return false;
      }
      const body = ownerRequestBody(type, message, contact);
      const request_id = globalThis.crypto?.randomUUID?.() || `request-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const pending = { state: "unknown", request_id, body };
      await recovery.preserve({ request_type: type, preferred_contact: contact, message, submission: pending });
      if (!current()) return false;
      setSubmission(pending); submitted = true;
      const response = await api.post(`/horse-ledger/${encodeURIComponent(horseId)}/owner-service-requests`, { ...body, request_id }, scope.requestConfig);
      if (!current()) return false;
      if (!response.data?.ok || !response.data?.id || response.data?.request_created !== true) throw new Error("The request needs a verified receipt before it can be cleared.");
      return await finish(current);
    } catch (e) {
      if (!current()) return false;
      const code = e?.response?.status;
      if (!submission && (!submitted || (code && code >= 400 && code < 500 && ![408,409,429].includes(code)))) setSubmission(null);
      setError(e?.response?.data?.detail || (!submitted && !submission ? (e.message || "Private recovery is unavailable. No request was sent.") : "The request outcome needs confirmation. Check this request before sending again."));
    } finally { gate.current = false; if (current()) setSaving(false); }
    return false;
  };

  return (
    <div className="fixed inset-0 z-50 flex items-stretch justify-end" data-testid="owner-request-drawer">
      <div className="flex-1 bg-equine-black/70 backdrop-blur-sm" onClick={close} />
      <div onKeyDown={(event) => { if (event.key === "Escape") close(); }} className="h-full max-h-dvh w-full max-w-md bg-equine-black border-l border-equine-silver/15 flex flex-col">
        <header className="shrink-0 px-5 py-4 border-b border-equine-silver/10 flex items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="label-eyebrow text-equine-inkMuted">Ask the Barn</div>
            <div className="text-[18px] font-serif text-equine-silver mt-1">New Request</div>
          </div>
          <button
            type="button"
            onClick={close}
            disabled={saving || locked || !recovery.ready}
            aria-label="Close"
            data-testid="owner-request-drawer-close"
            className="min-h-11 min-w-11 rounded border border-equine-silver/15 text-equine-inkMuted hover:text-equine-ink hover:bg-equine-silver/10 disabled:opacity-40"
          >
            ×
          </button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 pb-6 space-y-3">
          <RecoveryStatus recovery={recovery} />
          {submission && <div role="alert" className="text-sm text-equine-clay">The request outcome needs confirmation. Check this saved request; it will not send automatically.</div>}
          <fieldset disabled={saving || locked || Boolean(submission)} className="space-y-3">
          <label className="block">
            <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">Type</span>
            <select
              value={type}
              onChange={(e) => setType(e.target.value)}
              data-testid="owner-request-drawer-type"
              className="min-h-11 w-full bg-equine-black/60 border border-equine-silver/15 rounded px-3 py-2 text-sm text-equine-silver focus:border-equine-silver/35 outline-none"
            >
              {typeOptions.map((r) => (
                <option key={r.value} value={r.value} data-testid={`owner-request-drawer-type-${r.value}`}>{r.label}</option>
              ))}
            </select>
            {changeRequestsOn && <span className="text-sm text-equine-inkMuted block mt-1" data-testid="owner-request-drawer-change-note">
              To ask for a care change or a service, use Request a change on this page.</span>}
            {retired && <span role="alert" className="text-sm text-equine-ink block mt-1" data-testid="owner-request-drawer-retired">
              {REQUEST_TYPES.find((r) => r.value === chosenType)?.label} is now asked with Request a change, so it isn't sent from here. Choose another type to send this here.</span>}
          </label>
          <label className="block">
            <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">Preferred contact</span>
            <select
              value={contact}
              onChange={(e) => setContact(e.target.value)}
              data-testid="owner-request-drawer-contact"
              className="min-h-11 w-full bg-equine-black/60 border border-equine-silver/15 rounded px-3 py-2 text-sm text-equine-silver focus:border-equine-silver/35 outline-none"
            >
              {CONTACT_OPTIONS.map((c) => (
                <option key={c.value} value={c.value} data-testid={`owner-request-drawer-contact-${c.value}`}>{c.label}</option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-sm tracking-[0.06em] uppercase text-equine-inkMuted block mb-1">Message</span>
            <textarea
              rows={5}
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              maxLength={1000}
              data-testid="owner-request-drawer-message"
              className="w-full bg-equine-black/60 border border-equine-silver/15 rounded px-3 py-2 text-sm text-equine-silver focus:border-equine-silver/35 outline-none resize-y"
            />
            <div className="text-sm text-equine-inkMuted mt-1">{message.length}/1000</div>
          </label>
          </fieldset>
          {error ? (
            <div
              data-testid="owner-request-error"
              className="text-sm text-equine-inkMuted border border-equine-silver/30 bg-equine-silver/5 px-3 py-2 rounded"
            >
              {error}
            </div>
          ) : null}
        </div>
        <footer className="shrink-0 px-5 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] border-t border-equine-silver/10 flex justify-end gap-2">
          <button
            type="button"
            onClick={close}
            disabled={saving || locked || !recovery.ready}
            data-testid="owner-request-cancel"
            className="min-h-11 text-sm tracking-[0.06em] uppercase text-equine-inkMuted px-4 py-2 hover:text-equine-ink"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={save}
            disabled={saving || locked || !recovery.ready || retired}
            data-testid="owner-request-submit"
            className="min-h-11 text-sm tracking-[0.06em] uppercase bg-equine-silver/15 hover:bg-equine-silver/25 text-equine-silver border border-equine-silver/25 px-5 py-2 rounded disabled:opacity-40"
          >
            {saving ? "Working…" : submission ? "Check Saved Request" : "Send"}
          </button>
        </footer>
      </div>
    </div>
  );
}

// =====================================================================
// FF-11-R002/R004/R007/R008: Request a change, on the horse's Requests view and its full view.
// =====================================================================
// Two reads, one per part. The list shows only while GET /horses/{id}/care-requests answers 200
// (CARE_OWNER_REQUESTS_ENABLED on); a 404 (the switch off, or a reader the list refuses) shows nothing new, and any
// other failure says the read failed and offers nothing. Request a change itself shows only while the services read
// answers: it runs the same check as sending (the owner side, a minor owner's verified guardian, or a lessee whose lease
// grants care requests), and says which (asking_as). Its 403 (staff, a minor owner or lessee, a lessee without the grant) or
// 404 shows no Request a change, whatever the list shows.
// A failed read after the list showed keeps what was shown (and a form holding an unclear send) and says the refresh
// failed; a first read that fails shows only the failure. A 404 is the server saying the requests are off.
const stale = (now) => (now.state === "on" ? { ...now, refreshFailed: true } : { state: "failed", items: [] });
// Who the services read says this reader asks as; anything else in a 200 is a failed read.
const askerFrom = (data) => (Array.isArray(data?.items) && ASKERS.has(data?.asking_as) ? data.asking_as : null);
// A failed re-read keeps a known answer (who asks, or that this reader can't ask here), as the list does.
const keptAsker = (now) => (ASKERS.has(now) || now === "off" ? now : "failed");

// headingLevel: 2 on the horse's own pages; deeper where it sits under a horse's heading (the rider dashboard).
// lessee: where every reader is a lessee (the rider dashboard lists only leased horses).
export function OwnerChangeRequests({ horseId, refreshVersion = 0, onAvailability, headingLevel = 2, lessee = false }) {
  const Heading = `h${headingLevel}`;
  const titleId = useId(), listTitleId = useId();   // unique: a page may hold one per horse
  const [list, setList] = useState({ state: "loading", items: [] });
  const [asking, setAsking] = useState(null);   // "owner" | "lessee" | "off" | "failed", null before the first answer
  const [retry, setRetry] = useState(0);
  const [formOpen, setFormOpen] = useState(false);
  const [formAs, setFormAs] = useState(null);   // who the open form asks as: kept until it closes
  const [notice, setNotice] = useState("");
  // A lock (another person, role or barn) clears what was shown; an answer from before it is never applied.
  const scope = useOperationalContext(() => { setList({ state: "locked", items: [] }); setAsking(null); setFormOpen(false); setNotice(""); });
  const { capture, requestConfig } = scope;
  const reads = useRef(0);
  useEffect(() => {
    const order = ++reads.current, current = capture();
    (async () => {
      try {
        const { data } = await api.get(careRequestsPath(horseId), requestConfig);
        if (!current() || order !== reads.current) return;
        const items = listFor(data, horseId);
        setList((now) => (items ? { state: "on", items } : stale(now)));
      } catch (error) {
        if (current() && order === reads.current) setList((now) => (answeredOff(error) ? { state: "off", items: [] } : stale(now)));
      }
    })();
  }, [horseId, refreshVersion, retry, capture, requestConfig]);
  const asks = useRef(0);
  useEffect(() => {
    const order = ++asks.current, current = capture();
    (async () => {
      try {
        const { data } = await api.get(careRequestsPath(horseId, "/services"), requestConfig);
        if (!current() || order !== asks.current) return;
        const asker = askerFrom(data);
        setAsking((now) => asker || keptAsker(now));
      } catch (error) {
        if (!current() || order !== asks.current) return;
        setAsking((now) => ([403, 404].includes(error?.response?.status) ? "off" : keptAsker(now)));
      }
    })();
  }, [horseId, refreshVersion, retry, capture, requestConfig]);
  const tell = useRef(onAvailability); tell.current = onAvailability;
  // The parent narrows Ask the Barn by what this shows: Request a change shows only with the list, and an open form keeps its asker.
  const shown = list.state === "on" ? (formOpen ? formAs : asking) : null;
  useEffect(() => { tell.current?.({ list: list.state, asking: shown }); }, [list.state, shown]);

  const replace = (next) => setList((now) => ({ ...now, items: now.items.map((item) => (item.id === next.id ? next : item)) }));
  const recorded = (request) => {
    setList((now) => ({ ...now, items: [request, ...now.items.filter((item) => item.id !== request.id)] }));
    setFormOpen(false);
    setNotice("Your request reached the barn. Nothing changes until the barn answers.");
  };

  // Whose list this is, for its words: a lessee's holds only their own requests and never a visibility change
  // (care_owner_requests.list_for and submit); an owner's can hold visibility changes. A refusal (staff's read-only
  // list, or a minor's, owner or lessee: _owner_side refuses a minor after finding their standing) and an answer not
  // known yet name neither.
  const listOf = lessee || asking === "lessee" ? "lessee" : asking === "owner" ? "owner" : null;
  if (list.state === "failed") return <section data-testid="owner-change-requests-failed" className="rounded-lg border border-equine-hairline bg-equine-card p-4 space-y-2">
    <p role="alert">{{ lessee: "Your care change and service requests", owner: "Care change, service and visibility requests" }[listOf] || "Change requests"} could not be loaded for this horse. Try again in a moment.</p>
    <button type="button" className="btn-secondary min-h-11" onClick={() => setRetry((n) => n + 1)}>Try again</button>
  </section>;
  if (list.state !== "on") return null;
  // An open form stays until it is closed, even if a re-read now refuses: it may hold a send whose answer is unclear.
  const as = shown;
  return <>
    {ASKERS.has(as) && <section aria-labelledby={titleId} data-testid="owner-change-requests" className="rounded-lg border border-equine-hairline bg-equine-card p-4 space-y-3">
      <Heading id={titleId} className="label-eyebrow">Request a change</Heading>
      {as === "lessee"
        ? <>
          <p className="text-sm">Ask the barn for a change to this horse's care, or for a service.</p>
          <p className="text-sm" data-testid="owner-change-request-lessee">You're asking as this horse's lessee. Your request is marked as a lessee's, and the horse's owner (or a minor owner's guardian) is told of it and of each change.</p>
        </>
        : <p className="text-sm">Ask the barn for a change to this horse's care, for a service, or for a change to who sees this horse's information.</p>}
      {notice && <p role="status" className="text-sm">{notice}</p>}
      {formOpen
        ? <ChangeRequestForm horseId={horseId} scope={scope} asking={as} onRecorded={recorded} onClose={() => setFormOpen(false)} />
        : <button type="button" className="btn-secondary min-h-11 w-full sm:w-auto" data-testid="owner-change-request-open"
            onClick={() => { setNotice(""); setFormAs(asking); setFormOpen(true); }}>Request a change</button>}
    </section>}
    {as === "failed" && <div role="alert" className="text-sm space-y-2" data-testid="owner-change-requests-asking-failed">
      <p>Whether you can request a change here could not be checked. Try again in a moment.</p>
      <button type="button" className="btn-secondary min-h-11" onClick={() => setRetry((n) => n + 1)}>Try again</button>
    </div>}
    <section aria-labelledby={listTitleId} data-testid="owner-change-request-list" className="rounded-lg border border-equine-hairline bg-equine-card p-4">
      <Heading id={listTitleId} className="label-eyebrow mb-3">Change Requests</Heading>
      <p className="text-sm text-equine-inkMuted mb-3" data-testid="owner-change-request-list-note">
        {{ lessee: "Care changes and services you asked for with Request a change.",
          owner: "Care changes, services and visibility changes asked for with Request a change." }[listOf]
          || "Requests asked for with Request a change."}
      </p>
      {list.refreshFailed && <div role="alert" className="text-sm space-y-2 mb-3" data-testid="owner-change-requests-refresh-failed">
        <p>The change requests could not be refreshed. What shows here is from the last read.</p>
        <button type="button" className="btn-secondary min-h-11" onClick={() => setRetry((n) => n + 1)}>Try again</button>
      </div>}
      {list.items.length
        ? <ul className="space-y-4">{list.items.map((item) => <OwnerChangeRequestRow key={item.id} item={item} horseId={horseId} scope={scope} askRefused={asking === "off"} onReplaced={replace} />)}</ul>
        : <p role="status">No change requests were returned for this horse.</p>}
    </section>
  </>;
}

const NEW_CHANGE = { category: "care_change", details: "", duration: "ongoing", start_date: "", end_date: "", timezone: "", afterward: "",
  source: "catalogue", catalog_item_id: "", custom: "", what: "", with_whom: "" };
const CHANGE_CATEGORIES = [
  { value: "care_change", label: "A change to this horse's care" },
  { value: "service", label: "A service" },
  { value: "visibility", label: "A change to who sees this horse's information" },
];
const FIELD = "min-h-11 w-full rounded border border-equine-hairline bg-white px-3 py-2 text-sm text-equine-ink";

// The fields the core validates for each kind (backend/core/care_owner_requests.py _clean), checked here first.
const changeProblem = (form) => {
  if (!form.details.trim()) return "Add the details of what you are asking for.";
  if (form.category === "care_change" && form.duration === "temporary") {
    if (!form.start_date || !form.end_date) return "A change for set dates needs a start date and an end date.";
    if (form.end_date < form.start_date) return "The end date must not be before the start date.";
    if (!form.timezone) return "Choose the time zone the dates are in.";
    if (!form.afterward) return "Choose what you are asking for after the end date.";
  }
  if (form.category === "service" && form.source === "catalogue" && !form.catalog_item_id) return "Choose a service from the barn's list.";
  if (form.category === "service" && form.source === "custom" && !form.custom.trim()) return "Describe the service you are asking for.";
  if (form.category === "visibility" && (!form.what.trim() || !form.with_whom.trim())) return "Say what should be shared and with whom.";
  return null;
};
const changeBody = (form, documentIds) => {
  const body = { category: form.category, details: form.details.trim(), ...(documentIds.length ? { attachment_document_ids: documentIds } : {}) };
  if (form.category === "care_change") {
    body.duration = form.duration;
    if (form.duration === "temporary") body.temporary = { start_date: form.start_date, end_date: form.end_date, timezone: form.timezone, afterward: form.afterward };
  } else if (form.category === "service") {
    body.service = form.source === "catalogue" ? { catalog_item_id: form.catalog_item_id } : { custom: form.custom.trim() };
  } else {
    body.visibility = { what: form.what.trim(), with_whom: form.with_whom.trim() };
  }
  return body;
};

function ChangeRequestForm({ horseId, scope, asking = "owner", onRecorded, onClose }) {
  const [services, setServices] = useState({ state: "loading", items: [], text: "" });
  const [retry, setRetry] = useState(0);
  const [form, setForm] = useState(() => ({ ...NEW_CHANGE, timezone: browserZone() || "" }));
  // While an answer is unclear: the exact request sent and its request_id. It is checked through the receipt route
  // before a resend is offered, and only ever sent again by the person's own click (FF-11-R008).
  const [attempt, setAttempt] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const { capture, requestConfig } = scope;
  // The services read runs the same owner-side check as sending: a refusal here (a minor's account, say) is the
  // server's own words, and no form is offered.
  useEffect(() => {
    const current = capture();
    setServices({ state: "loading", items: [], text: "" });
    (async () => {
      try {
        const { data } = await api.get(careRequestsPath(horseId, "/services"), requestConfig);
        if (!current()) return;
        if (!Array.isArray(data?.items)) throw new Error("The barn's services could not be read.");
        setServices({ state: "ready", items: data.items, text: "" });
      } catch (e) {
        if (!current()) return;
        if (answeredOff(e)) setServices({ state: "refused", items: [], text: "Change requests can't be made for this horse now." });
        else if (refused(e)) setServices({ state: "refused", items: [], text: serverText(e, "This account can't make this request.") });
        else setServices({ state: "failed", items: [], text: "" });
      }
    })();
  }, [horseId, retry, capture, requestConfig]);
  const documents = useRequestDocuments(horseId, scope);
  const set = (change) => setForm((now) => ({ ...now, ...change }));
  const id = useId();
  // With no listed services, a service request describes one.
  const effective = { ...form, source: services.items.length ? form.source : "custom" };

  const post = async (next) => {
    const current = capture();
    gate.current = true; setBusy(true); setError("");
    setAttempt({ ...next, checked: false });
    try {
      const { data } = await api.post(careRequestsPath(horseId), { ...next.body, request_id: next.request_id }, requestConfig);
      if (!current()) return;
      if (!isRequestFor(data?.request, horseId)) throw new Error("The answer did not confirm this request.");
      onRecorded(data.request);
    } catch (e) {
      if (!current()) return;
      if (refused(e)) {
        setAttempt(null);
        if (e.response.data?.detail?.code !== DOCUMENT_REFUSED) { setError(serverText(e, "This request was not accepted. Nothing was recorded.")); return; }
        // A chosen document stopped being one to attach after the list was read: read it again before another send.
        setError("A document you chose was not accepted, so nothing was recorded. Check your documents, then send your request again.");
        await documents.load();
      } else setError("We couldn't confirm that the barn received this request. Check it before sending it again; it is never sent again on its own.");
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const send = () => {
    if (gate.current || scope.locked || attempt) return;
    const problem = changeProblem(effective);
    if (problem) { setError(problem); return; }
    post({ request_id: newRequestId(), body: changeBody(effective, documents.chosen), documents: asSent(documents) });
  };
  const check = async () => {
    if (gate.current || scope.locked || !attempt) return;
    const current = capture();
    gate.current = true; setBusy(true); setError("");
    try {
      const { data } = await api.get(careRequestsPath(horseId, `/receipts/${encodeURIComponent(attempt.request_id)}`), requestConfig);
      if (!current()) return;
      if (data?.state === "recorded" && isRequestFor(data.request, horseId)) { onRecorded(data.request); return; }
      if (data?.state !== "unknown") throw new Error("The check could not be read.");
      setAttempt((now) => ({ ...now, checked: true }));
      setError("The barn has no record of this request yet. You can send it again: it keeps the same reference, so it is never recorded twice.");
    } catch (e) {
      if (current()) setError(refused(e) ? serverText(e, "The check was refused.") : "The check could not be completed. Check again in a moment; nothing was sent again.");
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const resend = () => { if (!gate.current && !scope.locked && attempt?.checked) post(attempt); };
  const held = busy || Boolean(attempt) || scope.locked;

  if (services.state !== "ready") return <div className="space-y-2" data-testid="owner-change-request-form">
    {services.state === "loading" && <p role="status" className="text-sm">Loading the barn's services…</p>}
    {services.state === "refused" && <p role="alert" className="text-sm">{services.text}</p>}
    {services.state === "failed" && <p role="alert" className="text-sm">The barn's services could not be loaded, so the form can't open yet.</p>}
    <div className="flex flex-wrap gap-2">
      {services.state === "failed" && <button type="button" className="btn-secondary min-h-11" onClick={() => setRetry((n) => n + 1)}>Try again</button>}
      <button type="button" className="btn-secondary min-h-11" onClick={onClose}>Close</button>
    </div>
  </div>;
  return <form className="space-y-3" data-testid="owner-change-request-form" onSubmit={(event) => { event.preventDefault(); send(); }}>
    <fieldset disabled={held} className="space-y-3">
      <fieldset className="space-y-1">
        <legend className="text-sm font-medium">What are you asking for?</legend>
        {CHANGE_CATEGORIES.filter((c) => asking !== "lessee" || c.value !== "visibility").map((c) => <label key={c.value} className="flex items-center gap-2 min-h-11 text-sm">
          <input type="radio" name="change-category" value={c.value} checked={form.category === c.value} onChange={() => set({ category: c.value })} /> {c.label}
        </label>)}
      </fieldset>
      <div className="text-sm"><label htmlFor={`${id}-details`}>Details</label>
        <textarea id={`${id}-details`} value={form.details} maxLength={2000} rows={4} className={`${FIELD} mt-1 resize-y`} onChange={(e) => set({ details: e.target.value })} />
      </div>
      {form.category === "care_change" && <>
        <fieldset className="space-y-1">
          <legend className="text-sm font-medium">For how long?</legend>
          <label className="flex items-center gap-2 min-h-11 text-sm"><input type="radio" name="change-duration" checked={form.duration === "ongoing"} onChange={() => set({ duration: "ongoing" })} /> Ongoing</label>
          <label className="flex items-center gap-2 min-h-11 text-sm"><input type="radio" name="change-duration" checked={form.duration === "temporary"} onChange={() => set({ duration: "temporary" })} /> For set dates</label>
        </fieldset>
        {form.duration === "temporary" && <div className="space-y-2">
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="text-sm"><label htmlFor={`${id}-start`}>Start date</label>
              <input id={`${id}-start`} type="date" value={form.start_date} className={`${FIELD} mt-1`} onChange={(e) => set({ start_date: e.target.value })} /></div>
            <div className="text-sm"><label htmlFor={`${id}-end`}>End date</label>
              <input id={`${id}-end`} type="date" value={form.end_date} className={`${FIELD} mt-1`} onChange={(e) => set({ end_date: e.target.value })} /></div>
          </div>
          <div className="text-sm"><label htmlFor={`${id}-zone`}>Time zone the dates are in</label>
            <select id={`${id}-zone`} value={form.timezone} className={`${FIELD} mt-1`} onChange={(e) => set({ timezone: e.target.value })}>
              {!form.timezone && <option value="">Choose a time zone</option>}
              {zoneOptions(form.timezone).map((zone) => <option key={zone} value={zone}>{zone}</option>)}
            </select>
          </div>
          <fieldset className="space-y-1">
            <legend className="text-sm font-medium">After the end date, you are asking for</legend>
            {Object.entries(AFTERWARD_LABELS).map(([value, label]) => <label key={value} className="flex items-center gap-2 min-h-11 text-sm">
              <input type="radio" name="change-afterward" checked={form.afterward === value} onChange={() => set({ afterward: value })} /> {label}
            </label>)}
          </fieldset>
          <p className="text-sm text-equine-inkMuted">When the dates end, nothing changes on its own: nothing goes back and nothing is marked done. If the request is still open then, it shows Review required until the barn records what follows.</p>
        </div>}
      </>}
      {form.category === "service" && <>
        {services.items.length > 0 && <fieldset className="space-y-1">
          <legend className="text-sm font-medium">Which service?</legend>
          <label className="flex items-center gap-2 min-h-11 text-sm"><input type="radio" name="change-service" checked={form.source === "catalogue"} onChange={() => set({ source: "catalogue" })} /> One the barn lists</label>
          <label className="flex items-center gap-2 min-h-11 text-sm"><input type="radio" name="change-service" checked={form.source === "custom"} onChange={() => set({ source: "custom" })} /> Something else</label>
        </fieldset>}
        {effective.source === "catalogue" ? <>
          <div className="text-sm"><label htmlFor={`${id}-service`}>Service</label>
            <select id={`${id}-service`} value={form.catalog_item_id} className={`${FIELD} mt-1`} onChange={(e) => set({ catalog_item_id: e.target.value })}>
              <option value="">Choose a service</option>
              {services.items.map((item) => <option key={item.catalog_item_id} value={item.catalog_item_id}>{item.description}, listed price {money(item.listed_amount)}</option>)}
            </select>
          </div>
          <p className="text-sm text-equine-inkMuted">The barn's listed price, not a quote or a charge.</p>
        </> : <>
          {!services.items.length && <p className="text-sm text-equine-inkMuted">The barn lists no one-off services to choose from, so describe the one you want.</p>}
          <div className="text-sm"><label htmlFor={`${id}-custom`}>Describe the service</label>
            <input id={`${id}-custom`} value={form.custom} maxLength={300} className={`${FIELD} mt-1`} onChange={(e) => set({ custom: e.target.value })} />
          </div>
          <p className="text-sm text-equine-inkMuted">Not quoted.</p>
        </>}
      </>}
      {form.category === "visibility" && <>
        <div className="text-sm"><label htmlFor={`${id}-what`}>What should be shared, or no longer shared</label>
          <input id={`${id}-what`} value={form.what} maxLength={300} className={`${FIELD} mt-1`} onChange={(e) => set({ what: e.target.value })} />
        </div>
        <div className="text-sm"><label htmlFor={`${id}-whom`}>With whom</label>
          <input id={`${id}-whom`} value={form.with_whom} maxLength={300} className={`${FIELD} mt-1`} onChange={(e) => set({ with_whom: e.target.value })} />
        </div>
      </>}
      <RequestDocuments documents={attempt ? attempt.documents : documents} />
    </fieldset>
    <p className="text-sm text-equine-inkMuted">Sending records your request for the barn to review. It changes no care plan, books nothing and charges nothing. Notices about it are in-app only, never email or text.</p>
    {error && <p role="alert" className="text-sm text-equine-clay" data-testid="owner-change-request-error">{error}</p>}
    <div className="flex flex-wrap gap-2">
      {!attempt && <button type="submit" className="btn-primary min-h-11" disabled={busy || scope.locked}>Send request</button>}
      {attempt && <button type="button" className="btn-primary min-h-11" disabled={busy || scope.locked} onClick={check}>{busy ? "Working…" : "Check this request"}</button>}
      {attempt?.checked && <button type="button" className="btn-secondary min-h-11" disabled={busy || scope.locked} onClick={resend}>Send it again</button>}
      {(!attempt || attempt.checked) && <button type="button" className="btn-secondary min-h-11" disabled={busy && Boolean(attempt)} onClick={onClose}>Close</button>}
    </div>
  </form>;
}

function OwnerChangeRequestRow({ item, horseId, scope, askRefused = false, onReplaced }) {
  // Only the person who asked (or the barn) reads a request's messages or withdraws it (core _visible); an owner a
  // lessee's request was relayed to reads the request itself only. A withdrawal also needs it still submitted.
  const mine = Boolean(scope.user?.id) && item.requested_by?.user_id === scope.user.id;
  // The server holds every message draft and send about a lessee's request (409), so it never has messages.
  const asLessee = item.requested_as === "lessee";
  // A withdrawal runs the same check as sending (core _close calls _owner_side), so where the services read refused
  // (a minor, or someone no longer on the owner side, such as staff whose own request predates a change of owner)
  // none is offered, and a confirmation opened before that answer closes.
  const mayWithdraw = item.status === "submitted" && mine && !askRefused;
  const [confirming, setConfirming] = useState(false);
  // That refusal also ends the question: a later read that allows withdrawing offers Withdraw again, not the
  // confirmation the reader was shown before.
  useEffect(() => { if (!mayWithdraw) setConfirming(false); }, [mayWithdraw]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const { messages, show, hide } = useRequestMessages(horseId, item.id, scope);
  const withdraw = async () => {
    if (gate.current || scope.locked) return;
    const current = scope.capture();
    gate.current = true; setBusy(true); setError("");
    try {
      const { data } = await api.post(requestPath(horseId, item.id, "/withdraw"), null, scope.requestConfig);
      if (!current()) return;
      if (!isRequestFor(data?.request, horseId, item.id)) throw new Error("The answer did not confirm the withdrawal.");
      setConfirming(false); onReplaced(data.request);
    } catch (e) {
      if (current()) setError(refused(e) ? serverText(e, "The request was not withdrawn.")
        : "The withdrawal could not be confirmed. Refresh the requests to see where it stands; nothing is sent again on its own.");
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  return <li data-testid={`owner-change-request-${item.id}`} className="space-y-2 border-b border-equine-hairline pb-3 last:border-b-0">
    <CareOwnerRequestDetails item={item} audience="owner" mine={mine} />
    {error && <p role="alert" className="text-sm text-equine-clay">{error}</p>}
    <div className="flex flex-wrap gap-2">
      {mayWithdraw && !confirming && <button type="button" className="btn-secondary min-h-11" onClick={() => { setError(""); setConfirming(true); }}>Withdraw Request</button>}
      {mine && !asLessee && <button type="button" className="btn-secondary min-h-11" onClick={messages ? hide : show}>{messages ? "Hide Messages" : "Messages About This Request"}</button>}
    </div>
    {mine && asLessee && <p className="text-sm text-equine-inkMuted" data-testid="owner-change-request-messages-held">Messages about a lessee's request are not available yet. The owner is told of the request and of each change.</p>}
    {mayWithdraw && confirming && <div role="group" aria-label="Withdraw this request" className="space-y-2">
      <p className="text-sm">Withdrawing closes this request for good. The barn sees it as withdrawn.</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn-primary min-h-11" disabled={busy || scope.locked} onClick={withdraw}>{busy ? "Withdrawing…" : "Yes, Withdraw It"}</button>
        <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => setConfirming(false)}>Keep It</button>
      </div>
    </div>}
    {messages && <div className="space-y-2">
      <RequestMessages state={messages} viewerId={scope.user?.id} />
      <p className="text-sm text-equine-inkMuted">Starting a message from the owner side is not available yet. The barn can write to you about this request.</p>
    </div>}
  </li>;
}
