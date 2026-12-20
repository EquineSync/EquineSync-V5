import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, CalendarDays, CircleDot, ClipboardList, Dumbbell, GraduationCap, RefreshCw, Users } from "lucide-react";
import { api, fmtDate, fmtTime } from "../../lib/api";
import { readFailure } from "../../lib/readFailure";
import { Card, PageHeader, SectionEyebrow, Stat, StatusPill } from "../../components/Primitives";
import LastSyncedBadge from "../../components/today/LastSyncedBadge";
import SignInAgain from "../../components/SignInAgain";
import WidgetReadNote from "../../components/WidgetReadNote";
import TrustWorkflowPanel from "../../components/TrustWorkflowPanel";
import TrainerWorkflowPanel from "../../components/TrainerWorkflowPanel";
import ConnectStatusPanel from "../../components/ConnectStatusPanel";
import StaffReviewsCard from "../../components/StaffReviewsCard";
import TrainerConnectionsCard from "../../components/TrainerConnectionsCard";
import EmergencyCareClausePrompt from "../../components/EmergencyCareClausePrompt";
import EmergencyCareClauseApprovals from "../../components/EmergencyCareClauseApprovals";
import TurnoutDesigneesCard from "../../components/TurnoutDesigneesCard";
import FindProviderLink from "../directory/FindProviderLink";

const labelFor = (value) => String(value || "").replace(/_/g, " ");

// FF-01-R006 (R006-1c-5). The lead's ruling B (28 Nov 2026): "keep the page and its cards, marked "Not refreshed since
// <time>", as ruling B says for a card's rows. "Trainer center unavailable" only when there is nothing yet to show (a
// first load that fails). A 401 still clears everything, as always." The mark is the cards' own note, under the header.
// The lead's ruling 2 on 1c-5 (29 Nov 2026): "A 403 or 404 on a refresh is the server's answer, not a failed read. Clear
// the page and cards and show "Trainer center unavailable" with the server's detail. The refusal wins in both orders"
// ... "If a refusal has no detail or only a bare "Not Found", use the page's own line." The cards' rule (the lead, 24
// Nov 2026): a failed read never replaces an ended sign-in or a refusal.
const PAGE_LINE = "We couldn't load your Home page. Refresh the page, or try again in a moment.";
// The server's words, when it sent words: never none, a bare "Not Found", or something that is not text.
const saidBy = (err) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" && detail.trim() && detail.trim() !== "Not Found" ? detail : PAGE_LINE;
};

export default function TrainerDashboard() {
  const [data, setData] = useState(null);
  // Why the newest load did not answer: { kind, detail, at }, kind as readFailure names it; null once one answers.
  const [error, setError] = useState(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    try {
      const response = await api.get("/trainer/operating-center");
      setData(response.data);
      setError(null);
      setLastSyncedAt(new Date());
    } catch (err) {
      const kind = readFailure(err);
      if (kind !== "failed") { setData(null); setLastSyncedAt(null); }
      const detail = saidBy(err);
      setError((previous) => (kind === "failed" && previous && previous.kind !== "failed" ? previous
        : { kind, detail, at: new Date().toISOString() }));
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  if (error && (error.kind === "signedOut" || !data)) {
    return (
      <div data-testid="dashboard-trainer">
        <PageHeader
          eyebrow="Trainer"
          title="Trainer Operating Center"
          subtitle="Assigned horses, lessons, training work, and active plan context for the trainer account."
          action={<RefreshButton onClick={load} refreshing={refreshing} />}
        />
        <Card hover={false}>
          {error.kind === "signedOut" ? (
            <div className="py-10 text-center"><SignInAgain testid="trainer-center" /></div>
          ) : (
            <div className="py-10 text-center">
              <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
              <div className="text-equine-ink mb-2">Trainer center unavailable</div>
              <div className="text-sm text-equine-inkMuted">{error.detail}</div>
            </div>
          )}
        </Card>
      </div>
    );
  }

  const counts = data?.counts || {};
  const trainerName = data?.trainer?.name || "Trainer";

  return (
    <div data-testid="dashboard-trainer" className="pb-20 lg:pb-8">
      <PageHeader
        eyebrow={`Trainer, ${trainerName}`}
        title="Trainer Operating Center"
        subtitle="Your assigned horses, upcoming lessons, training logs, active plans, and rider context in one working view."
        action={
          <div className="flex items-center gap-2 flex-wrap justify-end">
            {/* FF-01-R006 (R006-1c-3): the zone of the barn the center reads, from its answer; none, the viewer's clock. */}
            <LastSyncedBadge at={lastSyncedAt} onRefresh={load} refreshing={refreshing} verb="Updated" tone="secondary" timezone={data?.timezone} />
            <RefreshButton onClick={load} refreshing={refreshing} />
          </div>
        }
      />

      {error && data && (
        <div className="mb-6">
          <WidgetReadNote read={{ status: "failed", rows: data, since: lastSyncedAt?.toISOString(), at: error.at, retrying: refreshing }}
            timezone={data.timezone} testid="trainer-center" onRetry={load} />
        </div>
      )}

      {!data ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading trainer work...</div></Card>
      ) : (
        <>
          <TrustWorkflowPanel roleKey="trainer" testid="trainer-north-star" />

          <TrainerWorkflowPanel />

          <ConnectStatusPanel surface="trainer" testid="trainer-connect-status" />

          <StaffReviewsCard />

          <TrainerConnectionsCard quiet />
          {/* #1597: the trainer's own emergency care clause, for their clients to approve. */}
          <EmergencyCareClausePrompt className="mb-6" />
          {/* #1597: clauses waiting for this person's approval, if they own a horse somewhere (nothing otherwise). */}
          <EmergencyCareClauseApprovals className="mb-6" />
          <TurnoutDesigneesCard />
          {/* FF-27-R004: the trainer's way in to the provider directory; it shows only while search answers. */}
          <FindProviderLink className="mb-6" />

          <div className="grid grid-cols-2 lg:grid-cols-5 gap-5 mb-10">
            <Stat label="Assigned Horses" value={counts.assigned_horses || 0} caption="Ready for lesson and plan context" icon={CircleDot} testid="trainer-stat-horses" />
            <Stat label="Riders" value={counts.riders || 0} caption="From trainer-owned lessons" accent="ice" icon={Users} testid="trainer-stat-riders" />
            <Stat label="Lessons" value={counts.upcoming_lessons || 0} caption="Scheduled and not complete" accent="lilac" icon={GraduationCap} testid="trainer-stat-lessons" />
            <Stat label="Training Sessions" value={counts.recent_training || 0} caption="Recent trainer-linked work" accent="sage" icon={Dumbbell} testid="trainer-stat-training" />
            <Stat label="Active Plans" value={counts.active_plans || 0} caption="Planned or active goals" accent="amber" icon={ClipboardList} testid="trainer-stat-plans" />
          </div>

          <SectionEyebrow action={<ActionLinks />}>Trainer Work</SectionEyebrow>
          <div className="grid grid-cols-1 xl:grid-cols-3 gap-6 mb-10">
            <WorkCard
              title="Upcoming Lessons"
              icon={CalendarDays}
              empty="Lessons assigned to you will appear here with rider, horse, time, and focus notes."
              rows={data.upcoming_lessons || []}
              render={(row) => (
                <div>
                  <div className="text-equine-ink font-display text-xl leading-tight">{row.rider_name || "Rider TBD"}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">
                    {fmtDate(row.start_time)} {fmtTime(row.start_time)}
                    {row.horse_name ? ` - ${row.horse_name}` : ""}
                  </div>
                  {row.focus && <div className="text-sm text-equine-inkMuted mt-2">{row.focus}</div>}
                </div>
              )}
            />

            <WorkCard
              title="Recent Training"
              icon={Dumbbell}
              empty="Training sessions you record or inherit will appear here for quick follow-up."
              rows={data.recent_training || []}
              render={(row) => (
                <div>
                  <div className="text-equine-ink font-display text-xl leading-tight">{row.horse_name || "Horse TBD"}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">
                    {fmtDate(row.date)}{row.discipline ? ` - ${row.discipline}` : ""}{row.rating ? ` - ${row.rating}/10` : ""}
                  </div>
                  {row.exercises && <div className="text-sm text-equine-inkMuted mt-2">{row.exercises}</div>}
                </div>
              )}
            />

            <WorkCard
              title="Active Plans"
              icon={ClipboardList}
              empty="Active horse goals and progression plans will appear here once assigned."
              rows={data.active_plans || []}
              render={(row) => {
                const plan = row.data || {};
                return (
                  <div>
                    <div className="text-equine-ink font-display text-xl leading-tight">{plan.horse_name || "Horse TBD"}</div>
                    <div className="text-sm text-equine-inkMuted mt-1">{plan.goal || "Goal TBD"}</div>
                    <div className="mt-2"><StatusPill tone={plan.status === "active" ? "warning" : "info"}>{labelFor(plan.status || "planned")}</StatusPill></div>
                  </div>
                );
              }}
            />
          </div>

          <SectionEyebrow>Assigned Context</SectionEyebrow>
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
            <ContextCard
              title="Assigned Horses"
              empty="Assigned horses will appear here with status, discipline, and current training goals."
              rows={data.assigned_horses || []}
              render={(horse) => (
                <div>
                  <div className="text-equine-ink font-display text-xl">{horse.name}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">
                    {[horse.status, horse.discipline].filter(Boolean).map(labelFor).join(" - ") || "No status yet"}
                  </div>
                  {horse.training_goals && <div className="text-sm text-equine-inkMuted mt-2">{horse.training_goals}</div>}
                </div>
              )}
            />
            <ContextCard
              title="Riders"
              empty="Riders connected through your lessons will appear here with skill level and goals."
              rows={data.riders || []}
              render={(rider) => (
                <div>
                  <div className="text-equine-ink font-display text-xl">{rider.full_name}</div>
                  <div className="text-sm text-equine-inkMuted mt-1">{rider.skill_level || "Skill level TBD"}</div>
                  {rider.goals && <div className="text-sm text-equine-inkMuted mt-2">{rider.goals}</div>}
                </div>
              )}
            />
          </div>
        </>
      )}
    </div>
  );
}

const RefreshButton = ({ onClick, refreshing }) => (
  <button onClick={onClick} disabled={refreshing} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50" data-testid="trainer-dashboard-refresh">
    <RefreshCw className="w-4 h-4" /> Refresh
  </button>
);

const ActionLinks = () => (
  <div className="flex items-center gap-3 text-sm uppercase tracking-[0.06em]">
    <Link to="/lessons" className="text-equine-inkMuted hover:text-equine-ink">Lessons</Link>
    <Link to="/training" className="text-equine-inkMuted hover:text-equine-ink">Training</Link>
    <Link to="/training-plans" className="text-equine-inkMuted hover:text-equine-ink">Plans</Link>
  </div>
);

const WorkCard = ({ title, icon: Icon, rows, empty, render }) => (
  <Card hover={false} data-testid={`trainer-${title.toLowerCase().replace(/[^a-z]+/g, "-")}`}>
    <div className="flex items-center gap-2 mb-4">
      <Icon className="w-4 h-4 text-equine-lilac" />
      <h2 className="font-display text-2xl text-equine-ink">{title}</h2>
    </div>
    {rows.length === 0 ? (
      <SoftEmpty text={empty} />
    ) : (
      <div className="space-y-3">
        {rows.map((row) => (
          <div key={row.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4">{render(row)}</div>
        ))}
      </div>
    )}
  </Card>
);

const ContextCard = ({ title, rows, empty, render }) => (
  <Card hover={false} data-testid={`trainer-context-${title.toLowerCase().replace(/[^a-z]+/g, "-")}`}>
    <h2 className="font-display text-2xl text-equine-ink mb-4">{title}</h2>
    {rows.length === 0 ? (
      <SoftEmpty text={empty} />
    ) : (
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {rows.map((row) => (
          <div key={row.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4">{render(row)}</div>
        ))}
      </div>
    )}
  </Card>
);

const SoftEmpty = ({ text }) => (
  <div className="rounded-lg border border-dashed border-equine-cloud bg-equine-soft/45 py-8 px-5 text-center">
    <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-equine-lavender" />
    <div className="text-sm leading-relaxed text-equine-inkMuted">{text}</div>
  </div>
);
