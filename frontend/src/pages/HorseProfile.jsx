import { HorseProfileUpdatePreviews } from "../components/TrainingProgramUpdatePreviews";
import TrainingProgramOwnerUpdates from "../components/TrainingProgramOwnerUpdates";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { TackSetupsCard } from "../components/TackSetupsCard";
import EquipmentComparisonCard from "../components/EquipmentComparisonCard";
import { TrainerTackCard } from "../components/TackRecommendationsCard";
import { StaffSuppliesCard } from "../components/RecurringSuppliesCard";
import FeatureHomeTitle from "../components/FeatureHomeTitle";
import { ArrivalEntryLink } from "./HorseStays";
import { offersProfileEdit } from "./HorseProfileEdit";
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useParams, useSearchParams, Link } from "react-router-dom";
import useHashLanding from "../hooks/useHashLanding";
import { staffRecordLink } from "../lib/historyRecordLinks";
import { api, fmtDate, money, activeBarn } from "../lib/api";
import { Card, StatusPill } from "../components/Primitives";
import BackLink from "../components/BackLink";
import UnavailableState from "../components/UnavailableState";
import CuratedTimeline from "../components/CuratedTimeline";
import HorseOwnerUpdates from "../components/HorseOwnerUpdates";
import LeaseeGrantsPanel from "../components/LeaseeGrantsPanel";
import PlannedRidesPanel from "../components/PlannedRidesPanel";
import ShowApprovalsPanel from "../components/ShowApprovalsPanel";
import HorseLedgerAccessPanel from "../components/HorseLedgerAccessPanel";
import HorseRelationshipsPanel from "../components/HorseRelationshipsPanel";
import StallRestPanel from "../components/StallRestPanel";
import HorseFeedPanel from "../components/HorseFeedPanel";
import CarePreparationsPanel from "../components/CarePreparationsPanel";
import HorseIdentityPanel from "../components/HorseIdentityPanel";
import HorseIdentityEdit from "../components/HorseIdentityEdit";
import HorsePhotoControl from "../components/HorsePhotoControl";
import CareLedgerTab from "./CareLedgerTab";
import { useAuth } from "../context/AuthContext";
import { OWNER_FIELDS, ownerNeeded, seesOwnerNeeded } from "../lib/ownerNeeded";
import { isBarnLead } from "../lib/barnLeads";
import { ROLE_GROUPS, can } from "../lib/permissions";
import ContextualAssistantAvailability from "../components/ContextualAssistantAvailability";
import LifeEventsPanel from "../components/LifeEventsPanel";
import IdentityCapabilitiesCard from "../components/IdentityCapabilitiesCard";
import HorseHelp from "../components/HorseHelp";
import TurnoutRequestsPanel from "../components/TurnoutRequestsPanel";
import ProviderRecommendationsPanel from "../components/ProviderRecommendationsPanel";
import HorseVisitPrepPanel, { mayAnswerVisitPrep } from "../components/HorseVisitPrepPanel";
import TrainingEnrollmentsPanel from "../components/TrainingEnrollmentsPanel";
import TrainingWeekPanel from "../components/TrainingWeekPanel";
import RiderRideEntriesPanel from "../components/RiderRideEntriesPanel";
import MedicationOrderEntry, { withOrder } from "../components/MedicationOrderEntry";
import { CorrectionActions, CorrectionHistory, CorrectionLabel, INJURY_FIELDS, REMOVED_LINE, VET_FIELDS, isRemoved } from "../components/ClinicalCorrection";
import { RowCorrectionRequests, StaffCorrectionRequestsProvider } from "../components/ClinicalCorrectionRequests";

const TAB_SLUGS = { "Care Ledger": "care", "Leasee Access": "leasee", "Ledger Access": "ledger" };
const tabSlug = (t) => TAB_SLUGS[t] || t.toLowerCase();
const BASE_TABS = ["Overview", "Care Ledger", "Timeline", "Feed", "Training", "Health", "Injuries", "Medications", "Wellness", "Billing", "Owner"];

// G-180: the Owner tab names the owner, never a raw id. Only a barn lead (lib/barnLeads.js, the roles
// require_barn_lead admits) asks for the owner list the Horses page reads; the first of the horse's owner fields
// with a label there names the owner. The horse's own owner reads "Me", and management reads "Owner needed" on a horse
// with no owner set. Anyone else, or a lead whose list failed or doesn't name this owner, reads "Not shown here." (Q66).
function OwnerName({ horse, user, requestConfig }) {
  const lead = isBarnLead(user);
  const [options, setOptions] = useState(null);
  useEffect(() => {
    if (!lead) return undefined;
    let live = true;
    api.get("/horses/owner-options", requestConfig)
      .then((r) => { if (live) setOptions(Array.isArray(r.data) ? r.data : []); })
      .catch(() => { if (live) setOptions([]); });   // a failed list shows no error: the line says "Not shown here."
    return () => { live = false; };
  }, [lead, requestConfig]);
  const owners = OWNER_FIELDS.map((field) => horse[field]).filter(Boolean);
  if (ownerNeeded(horse) && seesOwnerNeeded(user)) return "Owner needed";
  if (lead) {
    if (options === null) return null;   // the list is on its way
    return owners.map((owner) => options.find((option) => option?.id === owner)?.label).find(Boolean) || "Not shown here.";
  }
  return user?.id && owners.includes(user.id) ? "Me" : "Not shown here.";
}

export default function HorseProfile() {
  const { id } = useParams();
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <HorseProfileBody key={JSON.stringify([id, user?.id, barn, user?.role])} id={id} user={user} />;
}
function HorseProfileBody({id,user}) {
  const [query, setQuery] = useSearchParams();
  const scope = useOperationalContext(() => setHorse(null));
  const {capture,requestConfig}=scope;
  const canManage = ["admin", "barn_manager", "trainer"].includes(user?.role);
  // B12: ordinary owner updates are also a Barn Owner's within the active barn; the other manage tabs are not.
  const canUpdateOwners = ROLE_GROUPS.ownerUpdates.includes(user?.role);
  // G1 A13: identity records (passport, corrections, reconciliation) are managed by barn management (barn:manage).
  const canManageIdentity = ["admin", "barn_owner", "barn_manager"].includes(user?.role);
  // A trainer asks the owner (founder C83), and has the tab only while the server offers it (identity_authority).
  const [trainerAsks, setTrainerAsks] = useState(false);
  // Whether the server has said if a trainer may ask: "yes", "no" (it refused) or "failed" (no answer to go on).
  const [trainerAnswer, setTrainerAnswer] = useState(user?.role === "trainer" ? null : "no");
  const [trainerAttempt, setTrainerAttempt] = useState(0);
  useEffect(() => {
    if (user?.role !== "trainer") return undefined;
    let live = true;
    setTrainerAnswer(null);
    api.get(`/horses/${id}/identity/authority`, requestConfig).then(() => { if (live) { setTrainerAsks(true); setTrainerAnswer("yes"); } })
      .catch((err) => { if (live) setTrainerAnswer([403, 404].includes(err?.response?.status) ? "no" : "failed"); });
    return () => { live = false; };
  }, [id, user?.role, requestConfig, trainerAttempt]);
  const canAskIdentity = canManageIdentity || trainerAsks;
  const TABS = [...BASE_TABS, ...(canAskIdentity ? ["Identity"] : []), ...(canUpdateOwners ? ["Updates"] : []), ...(canManage ? ["Leasee Access", "Ledger Access", "Relationships"] : [])];
  const [horse, setHorse] = useState(null);
  const [unavailable, setUnavailable] = useState(false);  // the horse itself is refused (403/404): say so safely
  const [loadFailed, setLoadFailed] = useState(false);  // any other failure: say so, offer to try again
  const [attempt, setAttempt] = useState(0);
  // FF-01-R010: each record list is undefined while loading, [] only when the read found nothing,
  // and flagged in failedLists when its read failed, so a failed read never reads as "No records yet".
  const [meds, setMeds] = useState(undefined);
  const [vet, setVet] = useState(undefined);
  const [injuries, setInjuries] = useState(undefined);
  const [wellness, setWellness] = useState(undefined);
  const [training, setTraining] = useState(undefined);
  const [failedLists, setFailedLists] = useState({});
  const retry = () => setAttempt((n) => n + 1);  // reads only: a retry never repeats a write
  const [tab, setTab] = useState("Overview");
  const [lifeShown, setLifeShown] = useState(false);   // FF-06-R003: the life events panel shows, so the history may open it
  const [publicationRevision, setPublicationRevision] = useState(0);
  // FF-06-R009: the tab is part of the address, replaced in place so Back still returns to where the page was opened from.
  // The address chooses the tab (the effect below), so a navigation the draft guard holds back changes nothing.
  // FF-07-R009 (lead L1): Share Passport opens the reviewed share in Ledger access, and the page lands on it there.
  // Each following of the link is a new navigation, so the share opens again even after it was closed.
  const { hash, key: navigation } = useLocation();
  const sharing = hash === "#share-passport" ? navigation : null;
  const [shareTarget, setShareTarget] = useState(false);   // the panel says the share (or what it says instead) is there
  // Once the link has landed, the page stays landed for that navigation: the share closed and opened again with the
  // panel's own button, or a new panel, moves nothing, and a share opened isn't opened again. A failed read is no
  // landing to keep: Try again lands on what it brings, the share it opens included.
  const [shareLandedFor, setShareLandedFor] = useState(null);
  const [shareOpenedFor, setShareOpenedFor] = useState(null);
  useEffect(() => {
    if (!sharing || !shareTarget) return;
    if (shareTarget !== "failed") setShareLandedFor(sharing);
    if (shareTarget === "share") setShareOpenedFor(sharing);
  }, [sharing, shareTarget]);
  const shareLanded = Boolean(sharing) && shareLandedFor === sharing;
  const shareOpened = Boolean(sharing) && shareOpenedFor === sharing;
  useHashLanding(tab === "Ledger Access" && (Boolean(shareTarget) || shareLanded), ["share-passport"]);
  useHashLanding(lifeShown, ["life-events"]);
  // FF-06-R003 (Q8): a history entry opens where this page shows its record to this reader (lib/historyRecordLinks).
  const recordLink = useCallback((ev) => staffRecordLink(ev, { horseId: id, lifeShown, manages: canManageIdentity }),
    [id, lifeShown, canManageIdentity]);
  const chooseTab = (t) => {
    const next = new URLSearchParams(query);
    if (t === "Overview") next.delete("tab"); else next.set("tab", tabSlug(t));
    setQuery(next, { replace: true });
  };

  useEffect(() => {
    setTab(TABS.find((t) => tabSlug(t) === query.get("tab")) || "Overview");
    // Tabs are resolved from the current role and the requested editor.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, user?.role]);
  // A link to the trainer's Identity tab can arrive before the server has said it's there; a tab already chosen stays.
  useEffect(() => { if (trainerAsks && query.get("tab") === "identity") setTab("Identity"); }, [trainerAsks, query]);
  // FF-06-R009: a link to a tab this person can't open says so above the overview, instead of silently showing the
  // overview under an address that names another tab. A trainer's Identity link waits for the server's answer first,
  // and a read that failed says it couldn't be loaded, never that the tab isn't theirs.
  const askedTab = query.get("tab");
  const trainerIdentity = askedTab === "identity" && user?.role === "trainer";
  const tabMissing = Boolean(askedTab) && !TABS.some((t) => tabSlug(t) === askedTab);
  const tabFailed = tabMissing && trainerIdentity && trainerAnswer === "failed";
  const tabRefused = tabMissing && !(trainerIdentity && trainerAnswer !== "no");
  // The tab strip scrolls sideways when the tabs don't fit. Bring the chosen tab into it by moving the strip alone:
  // scrollIntoView would also pull the page down to the strip whenever a link opens a tab.
  // A layout effect, so the strip has already moved when the chosen tab is drawn.
  const tabStrip = useRef(null);
  const chosenTab = useRef(null);
  const stripShown = Boolean(horse);
  useLayoutEffect(() => {
    const strip = tabStrip.current, chosen = chosenTab.current;
    if (!strip || !chosen) return;
    const s = strip.getBoundingClientRect(), c = chosen.getBoundingClientRect();
    // 32px clears the edge fades a narrow screen draws over the ends of the strip.
    if (c.left < s.left) strip.scrollLeft -= s.left - c.left + 32;
    else if (c.right > s.right) strip.scrollLeft += c.right - s.right + 32;
  }, [tab, stripShown, TABS.length]);
  // The two identity panels hold the profile version they read: a save in one re-reads the other.
  const [identityRead, setIdentityRead] = useState(0);
  const identityChanged = () => { setIdentityRead((n) => n + 1); return reloadHorse(); };
  const reloadHorse = async () => {
    const current=capture();
    try { const r=await api.get(`/horses/${id}`,requestConfig);if(current())setHorse(r.data); }
    catch (err) {
      // FF-01-R010: a failed re-read after a change says why; it never leaves the page on "Loading…".
      if(!current())return; setHorse(null);
      if([403,404].includes(err?.response?.status))setUnavailable(true); else setLoadFailed(true);
    }
  };
  useEffect(() => {
    let mounted=true; const current=capture();
    const entries = [["horse",`/horses/${id}`,setHorse],["meds",`/medications?horse_id=${id}`,setMeds],["vet",`/vet-records?horse_id=${id}`,setVet],["injuries",`/injuries?horse_id=${id}`,setInjuries],["wellness",`/wellness?horse_id=${id}`,setWellness],["training",`/training?horse_id=${id}`,setTraining]];
    setUnavailable(false); setLoadFailed(false); setFailedLists({});
    entries.forEach(([name,url,assign]) => api.get(url,requestConfig).then(r=>{if(mounted&&current())assign(r.data);}).catch((err)=>{
      if(!mounted||!current())return;
      if(name!=="horse"){setFailedLists((f)=>({...f,[name]:true}));return;}
      if([403,404].includes(err?.response?.status))setUnavailable(true); else setLoadFailed(true);}));
    return ()=>{mounted=false;};
  }, [id,capture,requestConfig,attempt]);

  if (scope.locked) return <div role="status">Sign in again to view this horse.</div>;
  if (unavailable) return <div data-testid="horse-profile-page"><BackLink /><UnavailableState title="This horse isn't available to you" featureHome={{ to: "/horses", label: "Go to Horses" }} /></div>;
  if (!horse && loadFailed) return <div data-testid="horse-profile-page"><BackLink /><div role="status" className="mb-3">This horse could not be loaded.</div>
    <button type="button" className="btn-secondary min-h-[44px]" onClick={retry} data-testid="horse-retry">Try again</button></div>;
  if (!horse) return <div role="status" className="text-equine-inkMuted" data-testid="horse-loading">Loading…</div>;

  return (
    <div data-testid="horse-profile-page">
      {/* FF-08-R009: Back returns to where this horse was opened from (its filters kept), else the roster. */}
      <BackLink />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 mb-8">
        <Card className="lg:col-span-1 !p-0 overflow-hidden">
          {/* FU-HLC-01: the photo, and its control for someone who may edit the profile. */}
          <HorsePhotoControl horse={horse} onChanged={reloadHorse} />
          <div className="p-6">
            <div className="label-eyebrow">{horse.discipline}</div>
            <h1 className="font-display text-4xl text-equine-ivory mt-2"><FeatureHomeTitle>{horse.name}</FeatureHomeTitle></h1>
            <HorseHelp horseId={id} className="mt-2" />
            <div className="text-equine-silver/70 mt-1">{horse.breed} · {horse.age} yrs · {horse.color} · {horse.height_hands}hh</div>
            <div className="mt-4 flex gap-2 flex-wrap">
              <StatusPill tone={horse.status === "active" ? "success" : horse.status === "stall_rest" ? "critical" : "warning"}>{horse.status.replace('_', ' ')}</StatusPill>
              {horse.lifecycle_state === "merged" && <StatusPill tone="neutral" data-testid="horse-merged-pill">merged into another profile</StatusPill>}
              {/* Founder C66 (b): management sees that this horse still needs an owner. */}
              {seesOwnerNeeded(user) && ownerNeeded(horse)
                && <span data-testid="horse-owner-needed-pill"><StatusPill tone="warning">owner needed</StatusPill></span>}
              {/* FF-18-R009: where the horse is lives on the Barn Board. */}
              {ROLE_GROUPS.locationBoard.includes(user?.role)
                ? <Link to="/barn-locations" data-testid="horse-location-link" title="Open the Barn Board"><StatusPill tone="neutral">{horse.stall || "Location"}</StatusPill></Link>
                : <StatusPill tone="neutral">{horse.stall}</StatusPill>}
              {horse.behavior_flags?.map((f) => <StatusPill key={f} tone="warning">Behavior: {String(f).replace(/_/g, " ")}</StatusPill>)}
            </div>
            <div className="mt-3"><ArrivalEntryLink horseId={horse.id || id} /></div>
            {/* FF-06-R010 (a): the profile details are edited on their own page, offered by the server's own answer. */}
            {offersProfileEdit(user, horse) && <div className="mt-2">
              <Link to={`/horses/${encodeURIComponent(horse.id || id)}/edit`} data-testid="horse-profile-edit-link"
                className="text-equine-deepIce underline underline-offset-4 text-sm">Edit Profile</Link>
            </div>}
          </div>
        </Card>

        <Card className="lg:col-span-2">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-5">
            <Mini label="Wellness" value={horse.wellness_score} accent="sage" />
            <Mini label="Turnout" value={horse.turnout_group || "—"} small />
            <Mini label="Turnout schedule" value={horse.turnout_schedule === "night" ? "Night" : horse.turnout_schedule === "day" ? "Day" : "—"} small />
            <Mini label="Insurance" value={horse.insurance || "—"} small />
            <Mini label="Allergies" value={horse.allergies?.join(', ') || "None"} small />
          </div>

          <div className="mt-6">
            <div className="label-eyebrow mb-2">Training Goals</div>
            <p className="text-equine-silver/80">{horse.training_goals || "—"}</p>
          </div>
          <div className="mt-4">
            <div className="label-eyebrow mb-2">Emergency Notes</div>
            <p className="text-equine-silver/80">{horse.emergency_notes || "—"}</p>
          </div>
        </Card>
      </div>

      {horse.id === id && <ContextualAssistantAvailability lane="horse_intelligence" user={user} horseId={id} />}

      {horse.id === id && <div className="mb-6" id="life-events"><LifeEventsPanel horseId={id} onShown={setLifeShown} /></div>}

      {/* Admin and barn managers may always share a horse at their barn; a trainer only the horses assigned to them,
          which the Ledger Access tab's own Share Passport button knows (core/horse_ledger_grants.grantor_role). */}
      {["admin", "barn_manager"].includes(user?.role) && <div className="mb-3">
        <Link to={`/horses/${encodeURIComponent(id)}?tab=ledger#share-passport`} className="inline-flex items-center min-h-11 underline text-equine-deepIce"
          data-testid="horse-share-passport-link">Share Passport</Link>
      </div>}

      {/* Tabs — the strip scrolls sideways at any width where the tabs don't fit; ≥44px hit targets.
          shrink-0 keeps each tab as wide as its label: tap-44 sets a min-width, which replaces the flex default
          and would let a full strip squeeze the tabs to 44px and print their labels over each other. */}
      <div className="relative mb-6">
        <Card ref={tabStrip} hover={false} className="!p-2 overflow-x-auto scrollbar-luxe" data-testid="horse-tab-strip">
          <div className="flex gap-1 w-max">
            {TABS.map((t) => (
              <button
                key={t}
                ref={tab === t ? chosenTab : undefined}
                onClick={() => chooseTab(t)}
                data-testid={`tab-${t.toLowerCase()}`}
                className={`shrink-0 px-4 py-3 rounded-lg text-sm tracking-wide transition-all tap-44 whitespace-nowrap ${tab === t ? "bg-equine-steel/30 text-equine-ivory border border-equine-steel/40" : "text-equine-inkMuted hover:bg-equine-soft hover:text-equine-ivory"}`}
              >{t}</button>
            ))}
          </div>
        </Card>
        {/* Soft edge fades hint at horizontal scrollability on small screens. */}
        <div aria-hidden className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-equine-black to-transparent rounded-r-lg md:hidden" />
        <div aria-hidden className="pointer-events-none absolute inset-y-0 left-0 w-6 bg-gradient-to-r from-equine-black to-transparent rounded-l-lg md:hidden" />
      </div>

      {tabRefused && (
        <Card hover={false} className="mb-4 flex items-center gap-3 flex-wrap" data-testid="horse-tab-unavailable">
          <div role="status" className="text-sm text-equine-inkMuted">That part of this horse's page isn't available to you.</div>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={() => chooseTab("Overview")}
            data-testid="horse-tab-unavailable-overview">Show the overview</button>
        </Card>
      )}
      {tabFailed && (
        <Card hover={false} className="mb-4 flex items-center gap-3 flex-wrap" data-testid="horse-tab-failed">
          <div role="alert" className="text-sm text-equine-inkMuted">That part of this horse's page couldn't be loaded.</div>
          <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setTrainerAttempt((n) => n + 1)}
            data-testid="horse-tab-failed-retry">Try again</button>
        </Card>
      )}
      {/* C72: turnout change requests and the owner's standing care authority (renders nothing when switched off). */}
      {tab === "Overview" && <TurnoutRequestsPanel key={id} horseId={horse.id || id} />}
      {/* Providers 4b: management decides barn work here; a barn owner or trainer who owns the horse decides as the owner
          side here too (their role doesn't open the owner's page). Each panel hides itself for anyone not on that side. */}
      {tab === "Overview" && <ProviderRecommendationsPanel key={`${id}:management`} horseId={horse.id || id} side="management" className="mb-4" />}
      {tab === "Overview" && <ProviderRecommendationsPanel key={`${id}:owner`} horseId={horse.id || id} side="owner" className="mb-4" />}
      {/* FF-26-R004: a provider's visit prep for this horse (hidden while there is none, or the feature is off). */}
      {tab === "Overview" && <HorseVisitPrepPanel key={`${id}:visit-prep`} horseId={horse.id || id} answerable={mayAnswerVisitPrep(user, horse)} />}
      {tab === "Overview" && <TackSetupsCard horseId={horse.id || id} />}
      {tab === "Overview" && <EquipmentComparisonCard horseId={horse.id || id} />}
      {tab === "Overview" && <TrainerTackCard horseId={horse.id || id} />}
      {tab === "Overview" && <StaffSuppliesCard horseId={horse.id || id} />}
      {tab === "Overview" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          {/* G1 WS-E (ES-FEAT-CARE-007): stall rest with reason, restrictions and review date */}
          <StallRestPanel key={id} horseId={id} canManage={can(user, "stall_rest:manage")} className="md:col-span-2" />
          <Card><h3 className="font-display text-2xl mb-3">Feed Plan</h3><p className="text-equine-silver/80 text-[15px] leading-relaxed">{horse.feed_plan}</p></Card>
          <Card><h3 className="font-display text-2xl mb-3">Recent Wellness</h3>
            <ListBody items={wellness?.slice(0, 3)} failed={failedLists.wellness} onRetry={retry} render={(w) => (
              <div className="py-2 hairline flex justify-between text-[15px]"><span>{fmtDate(w.created_at)}</span><StatusPill tone={w.status === "normal" ? "success" : w.status === "watch" ? "warning" : "critical"}>{w.status}</StatusPill></div>
            )} />
          </Card>
        </div>
      )}
      {/* C54 quick entry: offered only where the server says this person may order for this horse. */}
      {tab === "Medications" && <MedicationOrderEntry key={id} horseId={horse.id || id} requestConfig={requestConfig}
        onCreated={(order) => setMeds((m) => withOrder(m, order))} />}
      {tab === "Medications" && <List items={meds} failed={failedLists.meds} onRetry={retry} render={(m) => <Row title={m.name} sub={[m.dosage, m.frequency, m.route].filter(Boolean).join(" · ")} right={m.prescribing_vet} />} />}
      {tab === "Care Ledger" && <Card><CareLedgerTab key={id} horseId={id} /></Card>}
      {tab === "Timeline" && <Card><CuratedTimeline key={id} horseId={id} limit={60} ownerView={false} recordLink={recordLink} /></Card>}
      {/* FF-06-R008-A: each entry's label and history, and Correct or Mark where the server allows it. */}
      {tab === "Health" && <StaffCorrectionRequestsProvider><List items={vet} failed={failedLists.vet} onRetry={retry} render={(v) => isRemoved(v) ? <Row title={REMOVED_LINE} /> : <Row title={<>{v.title}<CorrectionLabel row={v} /></>} sub={`${fmtDate(v.date)} · ${v.vet_name}`} right={money(v.cost)}>
        <CorrectionHistory row={v} fields={VET_FIELDS} />
        <CorrectionActions row={v} kind="vet-records" fields={VET_FIELDS} replacements={vet} onSaved={retry} horseId={id} />
        <RowCorrectionRequests row={v} kind="vet-records" fields={VET_FIELDS} replacements={vet} onSaved={retry} />
      </Row>} /></StaffCorrectionRequestsProvider>}
      {tab === "Injuries" && <StaffCorrectionRequestsProvider><List items={injuries} failed={failedLists.injuries} onRetry={retry} render={(i) => isRemoved(i) ? <Row title={REMOVED_LINE} /> : <Row title={<>{i.title}<CorrectionLabel row={i} /></>} sub={i.description} right={<StatusPill tone={i.status === "resolved" ? "success" : "warning"}>{i.status}</StatusPill>}>
        <CorrectionHistory row={i} fields={INJURY_FIELDS} />
        <CorrectionActions row={i} kind="injuries" fields={INJURY_FIELDS} replacements={injuries} onSaved={retry} />
        <RowCorrectionRequests row={i} kind="injuries" fields={INJURY_FIELDS} replacements={injuries} onSaved={retry} />
      </Row>} /></StaffCorrectionRequestsProvider>}
      {tab === "Wellness" && <List items={wellness} failed={failedLists.wellness} onRetry={retry} render={(w) => <Row title={`Wellness check · ${fmtDate(w.created_at)}`} sub={`Appetite ${w.appetite}/5 · Energy ${w.energy}/5 · Coat ${w.coat_quality}/5`} right={<StatusPill tone={w.status === "normal" ? "success" : "warning"}>{w.status}</StatusPill>} />} />}
      {tab === "Training" && <>
        {/* FF-13-R001 (D1): the horse's training programs, and End for whoever may end one; hidden while programs are off. */}
        <section className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-4 empty:hidden">
          <TrainingEnrollmentsPanel key={id} horseId={id} />
        </section>
        <TrainingWeekPanel horseId={id} user={user} scope={scope} />
        {/* FF-48-R005 PR D: rides its riders added from their own device (day and length only); hidden while off. */}
        <RiderRideEntriesPanel key={`rides-added-${id}`} horseId={id} />
      </>}
      {canManage && <HorseProfileUpdatePreviews horseId={id} active={tab === "Training"}
        onPublished={() => setPublicationRevision(value => value + 1)} />}
      {tab === "Training" && <>
        {user?.id && <TrainingProgramOwnerUpdates horseId={id} refreshVersion={publicationRevision} silentInitialRefusal />}
        <List items={training} failed={failedLists.training} onRetry={retry} render={(t) => <Row title={`${fmtDate(t.date)} · ${t.discipline}`} sub={t.exercises} right={`Rating ${t.rating}/10`} />} />
      </>}
      {tab === "Feed" && <><HorseFeedPanel key={id} horseId={id} canManage={canManage || user?.role === "barn_owner"} />
        <CarePreparationsPanel key={`prep-${id}`} horseId={id} role={user?.role} merged={horse.lifecycle_state === "merged" || Boolean(horse.merged)} /></>}
      {tab === "Billing" && <Card hover={false}><p className="text-equine-inkMuted">See <Link to="/billing" className="text-equine-deepIce underline underline-offset-2">Billing</Link> for full invoice history.</p></Card>}
      {tab === "Owner" && <><Card><div className="label-eyebrow mb-2">Owner</div><p className="text-equine-silver/80" data-testid="horse-owner-name"><OwnerName horse={horse} user={user} requestConfig={requestConfig} /></p>
        {["admin", "barn_manager"].includes(user?.role) && (
          <Link to={`/horse-transfers?horse_id=${encodeURIComponent(id)}`} className="inline-block mt-3 text-equine-deepIce underline min-h-[44px] py-2"
            data-testid="horse-transfers-link">Transfers for this horse</Link>
        )}</Card>
        {!canAskIdentity && <HorseIdentityEdit key={`edit-${id}`} horseId={id} refresh={identityRead} onChanged={identityChanged} />}</>}
      {tab === "Identity" && canAskIdentity && <><HorseIdentityEdit key={`edit-${id}`} horseId={id} refresh={identityRead} onChanged={identityChanged} />{canManageIdentity && <HorseIdentityPanel key={id} horseId={id} refresh={identityRead} onChanged={identityChanged} />}
        {/* FF-06-R011: barn management reads which identity actions exist here, who holds each and why the rest are unavailable. */}
        {canManageIdentity && <div className="mt-4"><IdentityCapabilitiesCard key={`capabilities-${id}:${identityRead}`} horseId={id} /></div>}</>}
      {tab === "Updates" && canUpdateOwners && <HorseOwnerUpdates key={id} horseId={id} />}
      {tab === "Leasee Access" && canManage && <Card hover={false}><LeaseeGrantsPanel key={id} horseId={id} />
        <PlannedRidesPanel key={`rides-${id}`} horseId={id} className="mt-4" />
        <ShowApprovalsPanel key={`shows-${id}`} horseId={id} className="mt-4" /></Card>}
      {tab === "Ledger Access" && canManage && <Card hover={false}><HorseLedgerAccessPanel key={id} horseId={id} showUnavailable startShare={sharing} shareOpened={shareOpened} onShareTarget={setShareTarget} /></Card>}
      {tab === "Relationships" && canManage && <Card hover={false}><HorseRelationshipsPanel key={id} horseId={id} showUnavailable /></Card>}
    </div>
  );
}

const Mini = ({ label, value, accent, small }) => (
  <div>
    <div className="label-eyebrow">{label}</div>
    <div className={`mt-2 ${small ? "text-[15px] text-equine-silver" : "font-display text-3xl text-equine-ivory"} ${accent === "sage" ? "text-equine-ink" : ""}`}>{value}</div>
  </div>
);

const Row = ({ title, sub, right, children }) => (
  <div className="py-4 hairline">
    <div className="flex items-center justify-between gap-4">
      <div className="flex-1 min-w-0">
        <div className="text-equine-ivory text-[15px]">{title}</div>
        <div className="text-equine-inkMuted text-sm mt-0.5 truncate">{sub}</div>
      </div>
      <div className="text-equine-silver/80 text-sm">{right}</div>
    </div>
    {children}
  </div>
);

// FF-01-R010: loading, a failed read and an empty list each say so; only a successful empty read says "No records yet".
const ListBody = ({ items, failed, onRetry, render }) => {
  if (failed) return (
    <div role="alert" className="text-equine-inkMuted text-sm flex items-center gap-3 flex-wrap" data-testid="horse-list-failed">
      These records could not be loaded.
      <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry} data-testid="horse-list-retry">Try again</button>
    </div>
  );
  if (items === undefined) return <div role="status" className="text-equine-inkMuted text-sm" data-testid="horse-list-loading">Loading…</div>;
  if (items.length === 0) return <div className="text-equine-inkMuted text-sm">No records yet.</div>;
  return items.map((it) => <div key={it.id}>{render(it)}</div>);
};

const List = (props) => <Card><ListBody {...props} /></Card>;
