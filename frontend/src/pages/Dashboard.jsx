import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { activeBarn, api, sessionIdentity } from "../lib/api";
import { facilityBillingDisplay } from "../lib/facilityBillingSummary";
import { facilityWellnessDisplay } from "../lib/facilityWellnessSummary";
import { PageHeader, Stat, SectionEyebrow } from "../components/Primitives";
import {
  Pill, GraduationCap, Heart, UtensilsCrossed,
  Stethoscope, Receipt, BedDouble, Sunrise, ArrowRight, Compass,
} from "lucide-react";
import HorseshoeIcon from "../components/icons/HorseshoeIcon";
import { useAuth } from "../context/AuthContext";

import SetupConciergeCard from "../components/dashboard/SetupConciergeCard";
import FacilityReadinessPanel from "../components/FacilityReadinessPanel";
import ActionTile from "../components/dashboard/ActionTile";
import AlertsCard from "../components/dashboard/AlertsCard";
import { OperationsCard, UpcomingCareCard } from "../components/dashboard/SmallCards";
import TodayForYou from "../components/dashboard/TodayForYou";
import OperationalProofPanel from "../components/OperationalProofPanel";
import FounderWalkthrough, { walkthroughSeen } from "../components/FounderWalkthrough";
import LastSyncedBadge from "../components/today/LastSyncedBadge";
import { BrandLoader } from "../components/BrandLoader";
import EmptyBarnCard from "../components/dashboard/EmptyBarnCard";
import { canManageBilling } from "../lib/permissions";
import { RESUMABLE_STATUSES, STATUS_LABEL } from "../lib/subscriptionBilling";
import { isNativeShell } from "../lib/nativeShell";
import { UsageMeter } from "../components/UsageMeter";
import { useSubscriptionUsage } from "../lib/useSubscriptionUsage";
import FindProviderLink from "../features/directory/FindProviderLink";
import EmergencyCareClausePrompt from "../components/EmergencyCareClausePrompt";
import EmergencyCareClauseApprovals from "../components/EmergencyCareClauseApprovals";

/**
 * Stable Command — operational glance, not an analytics board.
 * State + composition lives here; widget rendering lives under
 * components/dashboard/*. Greeting + onboarding gating only.
 */
export default function Dashboard() {
  const { user } = useAuth();
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  return <DashboardWorkspace key={JSON.stringify([user?.id, barnId, user?.role, user?.platform_role])}
    actorId={user?.id} barnId={barnId} />;
}

// Only structured transient read failures may expose independently authorized care.
// API context barriers are plain Errors, so check them before transport evidence.
function isTransientOverviewFailure(error) {
  if (!error || error.sessionChanged
    || /signed-in session|earlier (?:confirmed )?session|another session|another active barn/.test(error.message || "")) return false;
  if (error.response != null) return [408, 429, 500, 502, 503, 504].includes(error.response.status);
  return error.isAxiosError === true && Boolean(error.request)
    && ["ERR_NETWORK", "ECONNABORTED", "ETIMEDOUT"].includes(error.code);
}

function DashboardWorkspace({ actorId, barnId }) {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [summary, setSummary] = useState(null);
  const [summaryFailed, setSummaryFailed] = useState(false);
  const [overviewFallback, setOverviewFallback] = useState(null);
  const overviewBarrier = useRef(null);
  const [progress, setProgress] = useState(null);
  const [steps, setSteps] = useState([]);
  const [care, setCare] = useState({ items: [], checkedAt: null, sessionVersion: null, loading: true, failed: false });
  const [walkthroughOpen, setWalkthroughOpen] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const live = useRef(false);
  const generation = useRef(0);
  const careGeneration = useRef(0);
  const requestConfig = useMemo(() => ({ _expectedUser: actorId, _expectedBarn: barnId }), [actorId, barnId]);

  // A facility preference is not authority. A confirmed individual workspace
  // may legitimately have no barn, but a missing confirmed identity never qualifies.
  const confirmedOverviewVersion = useCallback(() => {
    if (typeof sessionIdentity?.get !== "function" || typeof sessionIdentity?.version !== "function"
      || typeof sessionIdentity?.credentialsCurrent !== "function") return null;
    const identity = sessionIdentity.get();
    const version = sessionIdentity.version();
    return actorId && identity?.userId === actorId && Number.isInteger(version)
      && sessionIdentity.credentialsCurrent()
      && (activeBarn?.get?.() || identity.barnId || null) === barnId ? version : null;
  }, [actorId, barnId]);
  const overviewAuthorityCurrent = useCallback((version) => version != null
    && confirmedOverviewVersion() === version, [confirmedOverviewVersion]);

  // A care-only retry must not refetch the overview or replay any command.
  // Its own generation also fences an older retry when a full refresh follows it.
  const loadCare = useCallback(async () => {
    if (!live.current) return;
    const attempt = ++careGeneration.current;
    const current = () => live.current && attempt === careGeneration.current;
    const sessionVersion = sessionIdentity?.version();
    const authorityCurrent = () => (!sessionIdentity || (
      sessionIdentity.version() === sessionVersion && sessionIdentity.credentialsCurrent()
        && sessionIdentity.get()?.userId === actorId
    )) && (activeBarn?.get?.() || sessionIdentity?.get()?.barnId || barnId) === barnId;
    setCare((previous) => ({
      ...previous,
      ...(previous.sessionVersion !== sessionVersion || !authorityCurrent() ? { items: [], matching: null, checkedAt: null } : {}),
      loading: true,
    }));
    try {
      // FF-01-R003 (AC003): every open care visit up to a week ahead, however old. A missed visit is still open work,
      // overdue by its own rule (the task engine's derived status). The server filters the categories and open work
      // before its limit, so a barn's routine tasks can't crowd the visits out.
      const in7 = new Date(Date.now() + 7 * 24 * 3600 * 1000);
      const response = await api.get("/tasks", {
        ...requestConfig,
        // R003-2a: the server ranks open work by urgency before its limit, and counts every open visit of this read.
        params: { categories: "vet,farrier,rehab", open_only: true, order: "urgency", end: in7.toISOString(), limit: 200 },
      });
      if (!current()) return;
      if (!authorityCurrent()) throw new Error("Care request authority changed");
      // A missing/malformed collection is not evidence of an empty care schedule.
      if (!Array.isArray(response.data?.items) || response.data.items.some(
        (task) => !task || typeof task.category !== "string" || !task.category
          || typeof task.status !== "string" || !task.status,
      )) throw new Error("Care collection unavailable");
      // Action needed first (overdue, then due now or in hand), then upcoming, each in time order.
      const rank = (task) => (task.status === "overdue" ? 0 : task.status === "scheduled" ? 2 : 1);
      const items = response.data.items.filter(
        (task) => ["vet", "farrier", "rehab"].includes(task.category)
          && !["completed", "skipped", "cancelled"].includes(task.status),
      ).sort((a, b) => rank(a) - rank(b) || String(a.scheduled_at || "").localeCompare(String(b.scheduled_at || "")));
      // The server's count of every open visit of this read; none given means none is claimed.
      const matching = Number.isInteger(response.data?.matching) && response.data.matching >= 0 ? response.data.matching : null;
      setCare({ items: items.slice(0, 8), matching, checkedAt: new Date(), sessionVersion, loading: false, failed: false });
    } catch (error) {
      if (!current()) return;
      // api.js also rejects context barriers as plain Errors, and a failed
      // auth refresh can clear identity before returning a generic error.
      const denied = [401, 403, 404].includes(error?.response?.status) || error?.sessionChanged
        || /signed-in session|earlier (?:confirmed )?session|another session|another active barn/.test(error?.message || "");
      setCare((previous) => ({
        ...previous,
        ...(denied || !authorityCurrent() || previous.sessionVersion !== sessionVersion
          ? { items: [], matching: null, checkedAt: null, sessionVersion: null } : {}),
        loading: false,
        failed: true,
      }));
    }
  }, [requestConfig, actorId, barnId]);

  const loadAll = useCallback(async () => {
    if (!live.current) return;
    const attempt = ++generation.current;
    const current = () => live.current && attempt === generation.current;
    const overviewVersion = confirmedOverviewVersion();
    // A care-only success cannot lift an overview barrier. A newly confirmed
    // session needs its own full attempt, which also discards old care in loadCare.
    // An unknown prior authority version cannot prove a new confirmation.
    if (overviewVersion != null && overviewBarrier.current?.version != null
      && overviewBarrier.current.version !== overviewVersion) {
      overviewBarrier.current = null;
    }
    setOverviewFallback(null);
    setRefreshing(true);
    try {
      const [summaryRes, progressRes, stepsRes] = await Promise.allSettled([
        api.get("/dashboard/summary", requestConfig).then((response) => ({
          data: response.data, checkedAt: new Date(),
        })),
        api.get("/onboarding/progress", requestConfig),
        api.get("/onboarding/steps", requestConfig),
        loadCare(),
      ]);
      if (!current()) return;
      if (summaryRes.status === "fulfilled") {
        if (overviewAuthorityCurrent(overviewVersion)) overviewBarrier.current = null;
        setSummary(summaryRes.value.data);
        setSummaryFailed(false);
        setLastSyncedAt(summaryRes.value.checkedAt);
      }
      else {
        setSummaryFailed(true);
        const transient = isTransientOverviewFailure(summaryRes.reason);
        const authorized = overviewAuthorityCurrent(overviewVersion);
        if (!transient || !authorized) overviewBarrier.current = { version: overviewVersion };
        setOverviewFallback(transient && authorized && !overviewBarrier.current
          ? { attempt, version: overviewVersion } : null);
      }
      if (progressRes.status === "fulfilled") setProgress(progressRes.value.data);
      if (stepsRes.status === "fulfilled") setSteps(stepsRes.value.data.steps);
      else setSteps([]);
    } finally {
      if (current()) {
        setRefreshing(false);
      }
    }
  }, [requestConfig, loadCare, confirmedOverviewVersion, overviewAuthorityCurrent]);

  useEffect(() => {
    live.current = true;
    loadAll();
    return () => { live.current = false; generation.current += 1; careGeneration.current += 1; };
  }, [loadAll]);

  // Calm one-time founder walkthrough auto-open: only for setup roles who
  // finished onboarding and haven't seen it yet. Never auto-shown again.
  useEffect(() => {
    if (!user) return;
    if (!["admin", "barn_manager"].includes(user.role)) return;
    if (walkthroughSeen()) return;
    if (!progress?.completed) return;
    setWalkthroughOpen(true);
  }, [user, progress]);

  const billing = facilityBillingDisplay(summary, summaryFailed);
  const wellness = facilityWellnessDisplay(summary, summaryFailed);
  const firstName = user?.full_name?.split(" ")[0] || "there";
  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";

  if (!summary) {
    // Recheck at render too: care may settle before credentials change while
    // the overview is pending, or a care-only retry may belong to a newer session.
    const showCare = summaryFailed && overviewFallback?.attempt === generation.current
      && overviewAuthorityCurrent(overviewFallback?.version)
      && (!care.checkedAt || care.sessionVersion === overviewFallback.version);
    return (
      <div data-testid="dashboard-page" className="pb-20 lg:pb-8">
        {summaryFailed ? (
          <div role="alert" data-testid="dashboard-summary-error" className="card p-6 space-y-3">
            <h1 className="text-xl font-semibold">Overview unavailable</h1>
            <p>We couldn't load this facility's overview. Please try again.</p>
            <button type="button" onClick={loadAll} disabled={refreshing}
              data-testid="dashboard-summary-retry" className="btn-secondary tap-44">
              {refreshing ? "Retrying…" : "Retry"}
            </button>
          </div>
        ) : <BrandLoader label="Loading your barn…" />}
        {showCare && <UpcomingCareCard upcoming={care.items} matching={care.matching} loading={care.loading} failed={care.failed}
          checkedAt={care.checkedAt} onRetry={loadCare} />}
      </div>
    );
  }

  return (
    <div data-testid="dashboard-page" className="pb-20 lg:pb-8">
      <PageHeader
        eyebrow={`${greeting}, ${firstName}`}
        title="Stable Command"
        subtitle="A live overview of horses, daily care, alerts and operations across your facility."
        action={
          <div className="flex items-center gap-2 flex-wrap justify-end">
            <LastSyncedBadge
              at={lastSyncedAt}
              onRefresh={loadAll}
              refreshing={refreshing}
              verb="Overview · Updated"
              tone="secondary"
              // FF-01-R006 (R006-1c-3): the zone the summary was counted on, from the same answer as the badge's time.
              timezone={summary?.timezone}
            />
            <button
              data-testid="walkthrough-launch"
              onClick={() => setWalkthroughOpen(true)}
              className="inline-flex items-center gap-1.5 text-sm uppercase tracking-[0.06em] text-equine-inkMuted hover:text-equine-ink transition-colors px-3 py-1.5 rounded-full border border-equine-graphite/40 hover:border-equine-lilac/50"
            >
              <Compass className="w-3.5 h-3.5" /> Founder tour
            </button>
          </div>
        }
      />

      {summaryFailed && (
        <p role="status" className="text-sm mb-4">
          Overview refresh failed. Showing the last successful overview; it may be out of date.
        </p>
      )}

      <FounderWalkthrough
        open={walkthroughOpen}
        onClose={() => setWalkthroughOpen(false)}
      />

      <SubscriptionResumeBanner user={user} />

      <EmptyBarnCard summary={summary} summaryFailed={summaryFailed} refreshing={refreshing} />

      <SubscriptionUsageSnapshot />

      {/* FF-01-R003: Today first. The day's work (sections 1 to 3) comes before setup and readiness. */}
      {/* SECTION 1 · Today: four counts, each named in the heading (FF-01-R003: the heading says what the tiles count) */}
      {/* The lead (28 Nov 2026): "Let the heading wrap". The shared eyebrow holds its text on one line (whitespace-nowrap), */}
      {/* so this heading's own words carry whitespace-normal; the link keeps its width (shrink-0), so the words wrap, not it. */}
      <SectionEyebrow
        action={
          <Link
            to="/today"
            className="shrink-0 text-sm uppercase tracking-[0.06em] text-equine-inkMuted hover:text-equine-ink inline-flex items-center gap-1.5"
          >
            Open Today <ArrowRight className="w-3 h-3" />
          </Link>
        }
      >
        <span className="whitespace-normal">Today · Feed, Medications, Lessons, Stall Rest</span>
      </SectionEyebrow>

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-5 mb-12 animate-fade-in">
        <ActionTile
          icon={UtensilsCrossed}
          label="Feed pending"
          value={summary?.feed_pending ?? "—"}
          caption={`of ${summary?.feed_today_total ?? 0} meals today`}
          tone="lilac"
          to="/feed"
          testid="tile-feed"
        />
        <ActionTile
          icon={Pill}
          label="Medications due"
          value={summary?.meds_due ?? "—"}
          caption={summary?.meds_missed ? `${summary.meds_missed} missed earlier` : "All on schedule"}
          tone={summary?.meds_missed > 0 ? "warning" : "sage"}
          to="/medications"
          testid="tile-meds"
        />
        <ActionTile
          icon={GraduationCap}
          label="Lessons today"
          value={summary?.lessons_today ?? "—"}
          caption="Scheduled rides & lessons"
          tone="info"
          to="/lessons"
          testid="tile-lessons"
        />
        <ActionTile
          icon={BedDouble}
          label="Stall rest"
          value={summary?.stall_rest ?? "—"}
          caption={`${summary?.active_injuries ?? 0} active injuries`}
          tone={summary?.stall_rest > 0 ? "critical" : "sage"}
          to="/stall-rest"
          testid="tile-stall"
        />
      </div>

      {/* FF-01-R003 (R003-3): the viewer's own day, each read from its own source with its due state. */}
      <TodayForYou />

      {/* SECTION 2 · Daily care workflows */}
      <SectionEyebrow>Daily Care · Workflows</SectionEyebrow>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-12 animate-fade-in-delay-1">
        <OperationsCard summary={summary} />
        <UpcomingCareCard upcoming={care.items} matching={care.matching} loading={care.loading} failed={care.failed}
          checkedAt={care.checkedAt} onRetry={loadCare} />
      </div>

      {/* SECTION 3 · Attention */}
      <SectionEyebrow>Attention · Alerts</SectionEyebrow>
      <AlertsCard summary={summary} summaryFailed={summaryFailed} />
      {progress?.owner_needed?.length > 0 && (
        /* Founder C66 (b): a to-do for management until each horse has an owner (sent only to setup roles). */
        <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-soft/55 p-4 text-sm" data-testid="dashboard-owner-needed">
          <div className="label-eyebrow mb-1">Owner needed</div>
          <p className="text-equine-inkMuted mb-1">
            {progress.owner_needed.length} {progress.owner_needed.length === 1 ? "horse has" : "horses have"} no owner yet. Choose each owner on the horse's page.
          </p>
          <ul className="space-y-0.5">
            {progress.owner_needed.slice(0, 6).map((item) => (
              <li key={item.horse_id}><Link className="underline" to={`/horses/${item.horse_id}`}>{item.name || "A horse"}</Link></li>
            ))}
          </ul>
        </div>
      )}

      {/* #1597: the barn's emergency care clause, for its owner or manager to fill in (nothing for anyone else). */}
      <EmergencyCareClausePrompt className="mt-3" />
      {/* #1597: clauses waiting for this person's approval, if they own a horse somewhere (nothing otherwise). */}
      <EmergencyCareClauseApprovals className="mt-3" />

      {/* FF-27-R004: the provider directory, shown only once GET /directory/providers answers. */}
      <FindProviderLink className="mt-8" />

      {/* Setup and readiness, after the day's work. */}
      <div className="mt-12">
        <SetupConciergeCard progress={progress} steps={steps} />

        <OperationalProofPanel
          proofKey="facility"
          title="About your dashboard"
          testid="facility-proof-snapshot"
        />

        <FacilityReadinessPanel progress={progress} steps={steps} />
      </div>

      {/* SECTION 4 · Operational analytics (secondary) */}
      <SectionEyebrow>Operations · Analytics</SectionEyebrow>
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-5 animate-fade-in-delay-3">
        <Stat testid="stat-horses"   label="Horses in Barn"   value={summary?.total_horses ?? "—"}    caption="Active in operations" icon={HorseshoeIcon} />
        <Stat testid="stat-wellness" label="Avg Wellness"     value={wellness.value}    accent="sage"   caption={wellness.caption} icon={Heart} />
        <Stat testid="stat-meds-due" label="Meds Due"         value={summary?.meds_due ?? 0}          accent={(summary?.meds_due ?? 0) > 0 ? "clay" : "ivory"} caption={`${summary?.meds_missed ?? 0} missed today`} icon={Pill} />
        <Stat testid="stat-injuries" label="Active Injuries"  value={summary?.active_injuries ?? 0}   accent={(summary?.active_injuries ?? 0) > 0 ? "clay" : "ivory"} caption={`${summary?.stall_rest ?? 0} on stall rest`} icon={Stethoscope} />
        {billing.visible && <Stat testid="stat-revenue" label="Outstanding service balance" value={billing.value} accent="lilac" caption={billing.caption} icon={Receipt} />}
      </div>

      {/* Mobile FAB → Today */}
      <button
        onClick={() => navigate("/today")}
        className="fab lg:hidden"
        data-testid="dashboard-fab"
        aria-label="Open today's operational pulse"
      >
        <Sunrise strokeWidth={1.6} className="w-7 h-7" />
      </button>
    </div>
  );
}

// Phase 15.F — secondary "Resume membership" CTA. Renders only for users
// with the `barn:manage` capability whose subscription is in a resumable
// state (canceled / past_due / unpaid / incomplete_expired). The primary
// action lives at /billing/subscription; this is the lightweight Dashboard
// pointer.
export function SubscriptionResumeBanner({ user }) {
  const [sub, setSub] = useState(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!canManageBilling(user)) {
      setReady(true);
      return;
    }
    let cancelled = false;
    api.get("/subscriptions/me")
      .then((r) => { if (!cancelled) setSub(r.data?.subscription || null); })
      .catch(() => { /* silent — banner just doesn't render */ })
      .finally(() => { if (!cancelled) setReady(true); });
    return () => { cancelled = true; };
  }, [user]);

  if (!ready) return null;
  if (!sub || !RESUMABLE_STATUSES.has(sub.status)) return null;
  // A checkout that expired unpaid never became a membership: nothing of it is there to resume or to keep.
  const expiredCheckout = sub.status === "incomplete_expired";
  // Inside the app the My Membership page starts no Checkout: the banner says what happened and opens the page.
  const inApp = isNativeShell();

  return (
    <div
      className="mb-6 rounded-xl border border-equine-clay/30 bg-equine-clay/10 p-4 flex flex-wrap items-center gap-4"
      data-testid="dashboard-resume-banner"
    >
      <div className="inline-flex w-8 h-8 rounded-full bg-equine-clay/15 border border-equine-clay/30 items-center justify-center">
        <Receipt strokeWidth={1.5} className="w-4 h-4 text-equine-clay" />
      </div>
      <div className="flex-1 min-w-[200px]">
        <div className="text-equine-ink text-[15px] font-medium leading-snug">
          {/* No plan is named: this read carries the plan's code, not its name, and a code is not for a customer
              to read (R-1c). The My Membership page it points to names the plan. A checkout that expired never
              became a membership, so it is not called one. */}
          {expiredCheckout
            ? "Your checkout expired."
            : <>Your membership is {STATUS_LABEL[sub.status] || sub.status}.</>}
        </div>
        <div className="text-equine-inkMuted text-sm mt-0.5">
          {expiredCheckout
            ? (inApp ? "No plan started." : "No plan started. Start a new checkout on the My Membership page.")
            : "Resume from the My Membership page to keep your facility features."}
        </div>
      </div>
      <Link
        to="/billing/subscription"
        data-testid="dashboard-resume-cta"
        className="inline-flex items-center gap-1.5 text-sm tracking-wide font-medium px-4 py-2 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover transition-colors"
      >
        {expiredCheckout ? (inApp ? "Open My Membership" : "Choose a plan") : "Resume membership"} <ArrowRight className="w-3.5 h-3.5" />
      </Link>
    </div>
  );
}


// Phase 15.F — Dashboard usage snapshot. Two-meter tile (horses + staff)
// for `barn:manage` users only. Always read-only. Hidden by the hook when
// the user is non-eligible or on an unlimited plan.
function SubscriptionUsageSnapshot() {
  const { usage } = useSubscriptionUsage();
  if (!usage) return null;
  // Skip entirely on unlimited plans (no meaningful meter to show).
  const hLimit = usage.usage?.horses?.limit;
  const uLimit = usage.usage?.users?.limit;
  const anyLimited = (hLimit && Number.isFinite(hLimit) && hLimit > 0)
                  || (uLimit && Number.isFinite(uLimit) && uLimit > 0);
  if (!anyLimited) return null;
  return (
    <div className="mb-6" data-testid="dashboard-usage-snapshot">
      <div className="flex items-center justify-between mb-2">
        <div className="label-eyebrow">Plan usage</div>
        <Link
          to="/billing/subscription"
          className="text-sm tracking-wide text-equine-inkMuted hover:text-equine-ink inline-flex items-center gap-1"
          data-testid="dashboard-usage-snapshot-link"
        >
          Manage plan <ArrowRight className="w-3 h-3" />
        </Link>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <UsageMeter usage={usage} kind="horses" variant="card" />
        <UsageMeter usage={usage} kind="users" variant="card" />
      </div>
    </div>
  );
}

