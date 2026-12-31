import React, { useEffect, useState } from "react";
import { api, fmtDate, fmtTime, money } from "../lib/api";
import { withMergedHorses } from "../lib/ownerNeeded";
import { readFailure } from "../lib/readFailure";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Stethoscope, Hammer, Calendar, Activity } from "lucide-react";
import { CorrectionActions, CorrectionHistory, CorrectionLabel, INJURY_FIELDS, REMOVED_LINE, VET_FIELDS, isRemoved } from "../components/ClinicalCorrection";
import { RowCorrectionRequests, StaffCorrectionRequestsProvider } from "../components/ClinicalCorrectionRequests";
import SignInAgain from "../components/SignInAgain";

const UpcomingRow = ({ task, horseLookup, icon: Icon }) => {
  const horseNames = (task.linked_horse_ids || [])
    .map((id) => horseLookup[id]?.name)
    .filter(Boolean);
  const p = task.payload || {};
  return (
    <div data-testid={`upcoming-${task.id}`} className="flex items-center gap-3 py-3 hairline">
      <div className="w-9 h-9 rounded-lg bg-equine-soft flex items-center justify-center flex-shrink-0">
        <Icon strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
      </div>
      <div className="flex-1 min-w-0">
        <div className="text-[15px] text-equine-ink break-words">{task.title}</div>
        <div className="text-sm text-equine-inkMuted break-words">
          {horseNames.join(", ") || "All horses"}
          {p.vet_name && ` · ${p.vet_name}`}
          {p.farrier_name && ` · ${p.farrier_name}`}
        </div>
      </div>
      <div className="text-right flex-shrink-0">
        <div className="text-sm text-equine-ink">{fmtDate(task.scheduled_at)}</div>
        <div className="text-sm text-equine-inkMuted">{fmtTime(task.scheduled_at)}</div>
      </div>
    </div>
  );
};

// FF-10-R009: loading, a failed read and an empty list each say so; only a read that succeeded and found nothing says
// there is nothing. A failed read is never shown as "No vet records yet."
const Listed = ({ items, failed, what, empty, onRetry, children }) => {
  if (failed === "refused") return (
    <div role="status" className="text-equine-inkMuted text-sm py-4" data-testid={`health-refused-${what.replace(/ /g, "-")}`}>
      These {what} aren't available to you.
    </div>
  );
  // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 means the sign-in has ended. The section says to sign in
  // again, with no "could not be loaded" and no Try again.
  if (failed === "signedOut") return <SignInAgain testid={`health-${what.replace(/ /g, "-")}`} />;
  if (failed) return (
    <div role="alert" className="text-equine-clay text-sm py-4 flex items-center gap-3 flex-wrap" data-testid={`health-failed-${what.replace(/ /g, "-")}`}>
      These {what} could not be loaded. Check your connection before assuming there are none.
      <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry}>Try again</button>
    </div>
  );
  if (items === undefined) return <div role="status" className="text-equine-inkMuted text-sm py-6 text-center">Loading…</div>;
  if (items.length === 0) return empty;
  return children;
};

export default function Health() {
  const [vet, setVet] = useState(undefined);
  const [farrier, setFarrier] = useState(undefined);
  const [injuries, setInjuries] = useState(undefined);
  const [upcoming, setUpcoming] = useState(undefined);
  const [horses, setHorses] = useState({});
  const [failed, setFailed] = useState({});
  const [attempt, setAttempt] = useState(0);
  const retry = () => setAttempt((n) => n + 1);   // reads only: nothing here writes

  useEffect(() => {
    let live = true;
    setFailed({});   // a retry shows "Loading…" until each read answers again
    // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 is "signedOut", and what that read had shown is cleared, so
    // a later Try again never shows it again while it reads. A 403 or 404 and a plain failure are as before.
    const cleared = { vet: () => setVet(undefined), farrier: () => setFarrier(undefined), injuries: () => setInjuries(undefined),
      upcoming: () => setUpcoming(undefined), horses: () => setHorses({}) };
    const fail = (name) => (err) => {
      if (!live) return;
      const kind = readFailure(err);
      if (kind === "signedOut") cleared[name]();
      setFailed((f) => ({ ...f, [name]: kind }));
    };
    const got = (name, assign) => (r) => { if (!live) return; assign(Array.isArray(r?.data) ? r.data : []); setFailed((f) => ({ ...f, [name]: false })); };
    api.get("/vet-records").then(got("vet", setVet)).catch(fail("vet"));
    api.get("/farrier-history").then(got("farrier", setFarrier)).catch(fail("farrier"));
    api.get("/injuries").then(got("injuries", setInjuries)).catch(fail("injuries"));
    api.get("/horses", withMergedHorses()).then((r) => {
      if (!live) return;
      const map = {};
      (r.data || []).forEach((h) => { map[h.id] = h; });
      setHorses(map);
      setFailed((f) => ({ ...f, horses: false }));
    }).catch(fail("horses"));
    // Pull upcoming vet + farrier from the unified engine (next 30 days)
    const start = new Date().toISOString();
    const end = new Date(Date.now() + 30 * 86400000).toISOString();
    Promise.all([
      api.get(`/tasks?category=vet&start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`),
      api.get(`/tasks?category=farrier&start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`),
    ]).then(([v, f]) => {
      if (!live) return;
      const merged = [...(v.data.items || []), ...(f.data.items || [])]
        .filter((t) => t.status !== "completed" && t.status !== "skipped" && t.status !== "cancelled")
        .sort((a, b) => a.scheduled_at.localeCompare(b.scheduled_at));
      setUpcoming(merged);
      setFailed((x) => ({ ...x, upcoming: false }));
    }).catch(fail("upcoming"));
    return () => { live = false; };
  }, [attempt]);

  return (
    <StaffCorrectionRequestsProvider>
    <div data-testid="health-page">
      <PageHeader
        eyebrow="Veterinary"
        title="Health Overview"
        subtitle="Upcoming appointments via the unified care engine; historical records and injury timelines below."
      />

      {/* Upcoming engine-sourced visits */}
      <Card className="mb-6" data-testid="upcoming-visits-card">
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-3">
            <Calendar strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
            <h2 className="font-display text-2xl text-equine-ink">Upcoming Visits</h2>
          </div>
          {/* FF-01-R006 (R006-1c-2): a 401 on the visits read clears its count too, so no pill is drawn. */}
          {failed.upcoming !== "signedOut" && (
          <StatusPill tone={failed.upcoming === "failed" ? "warning" : "info"}>
            {failed.upcoming === "refused" ? "Not available" : failed.upcoming ? "Not loaded"
              : upcoming === undefined ? "Loading" : `${upcoming.length} scheduled`}
          </StatusPill>
          )}
        </div>
        {/* FF-01-R006 (R006-1c-2): a 401 on the horse names read says to sign in again where its failure line shows.
            The lead (27 Nov 2026): when the visits read's sign-in line is shown below, this card does not say it twice.
            Only the drawing: the two reads' states stay their own. */}
        {failed.horses === "signedOut" && failed.upcoming !== "signedOut" && <SignInAgain testid="health-horses" />}
        {failed.horses === "refused" && (
          <p role="status" className="text-sm text-equine-inkMuted mb-2" data-testid="health-refused-horses">
            Horse names aren't available to you, so records below may say "Horse".
          </p>
        )}
        {failed.horses === "failed" && (
          <p role="status" className="text-sm text-equine-clay mb-2" data-testid="health-failed-horses">
            Horse names could not be loaded, so records below may say "Horse".
            <button type="button" className="btn-secondary min-h-[44px] ml-3" onClick={retry}>Try again</button>
          </p>
        )}
        <Listed items={upcoming} failed={failed.upcoming} what="visits" onRetry={retry} empty={
          <div className="text-equine-inkMuted text-sm py-6 text-center italic">
            No vet or farrier visits scheduled in the next 30 days.
          </div>
        }>
          {(upcoming || []).map((t) => (
            <UpcomingRow
              key={t.id}
              task={t}
              horseLookup={horses}
              icon={t.category === "vet" ? Stethoscope : Hammer}
            />
          ))}
        </Listed>
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card>
          <h2 className="font-display text-2xl mb-4 text-equine-ink">Recent Vet Records</h2>
          <Listed items={vet} failed={failed.vet} what="vet records" onRetry={retry}
            empty={<div className="text-equine-inkMuted text-sm py-6 text-center">No vet records yet.</div>}>
          {(vet || []).slice(0, 12).map((v) => isRemoved(v) ? (
            <div key={v.id} className="py-3 hairline text-sm text-equine-inkMuted">{REMOVED_LINE}</div>
          ) : (
            <div key={v.id} className="py-3 hairline">
              <div className="flex items-center justify-between">
                <div>
                  <div className="text-equine-ink">
                    {(horses[v.horse_id]?.name) || v.horse_name || "Horse"} — {v.title}
                    <CorrectionLabel row={v} />
                  </div>
                  <div className="text-sm text-equine-inkMuted">
                    {fmtDate(v.date)}{v.vet_name ? ` · ${v.vet_name}` : ""}
                    {v.source === "task_engine" && <span className="ml-2 text-equine-inkMuted text-sm uppercase tracking-[0.06em]">via engine</span>}
                  </div>
                </div>
                <div className="text-right">
                  {/* G-071: a cost the server holds (null) is no cost line, never "$0.00". */}
                  {v.cost != null && <div className="text-equine-inkMuted text-sm" data-testid={`vet-cost-${v.id}`}>{money(v.cost)}</div>}
                  {v.type && <StatusPill tone="neutral">{v.type}</StatusPill>}
                </div>
              </div>
              {v.follow_up_due && (
                <div className="text-sm text-equine-navy mt-1.5">
                  Follow-up scheduled · {fmtDate(v.follow_up_due)}
                </div>
              )}
              {/* FF-06-R008-A: the corrected entry's history, and Correct or Mark where the server allows it. */}
              <CorrectionHistory row={v} fields={VET_FIELDS} />
              <CorrectionActions row={v} kind="vet-records" fields={VET_FIELDS} replacements={vet} onSaved={retry} />
              <RowCorrectionRequests row={v} kind="vet-records" fields={VET_FIELDS} replacements={vet} onSaved={retry} />
            </div>
          ))}
          </Listed>
        </Card>

        <Card data-testid="farrier-history-card">
          <h2 className="font-display text-2xl mb-4 text-equine-ink flex items-center gap-2">
            <Hammer className="w-4 h-4 text-equine-navy" /> Farrier History
          </h2>
          <Listed items={farrier} failed={failed.farrier} what="farrier visits" onRetry={retry} empty={
            <div className="text-equine-inkMuted text-sm py-6 text-center italic">
              Farrier visits will appear here automatically when completed.
            </div>
          }>
            {(farrier || []).slice(0, 12).map((f) => (
              <div key={f.id} className="py-3 hairline">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-equine-ink">
                      {(horses[f.horse_id]?.name) || "Horse"}
                      {f.farrier_name && ` · ${f.farrier_name}`}
                    </div>
                    <div className="text-sm text-equine-inkMuted">
                      {fmtDate(f.date)}
                      {f.shoes_on?.length > 0 && ` · ${f.shoes_on.join("/")}`}
                    </div>
                  </div>
                  <div className="text-right">
                    {f.cost > 0 && <div className="text-equine-inkMuted text-sm">{money(f.cost)}</div>}
                    {f.next_visit_due && (
                      <div className="text-sm text-equine-navy">next {fmtDate(f.next_visit_due)}</div>
                    )}
                  </div>
                </div>
                {f.trim_notes && <div className="text-sm text-equine-inkMuted mt-1 italic">{f.trim_notes}</div>}
              </div>
            ))}
          </Listed>
        </Card>

        <Card className="lg:col-span-2">
          <h2 className="font-display text-2xl mb-4 text-equine-ink flex items-center gap-2">
            <Activity className="w-4 h-4 text-equine-navy" /> Injuries & Rehab
          </h2>
          <Listed items={injuries} failed={failed.injuries} what="injuries" onRetry={retry}
            empty={<div className="text-equine-inkMuted text-sm py-6 text-center">No active injuries.</div>}>
          {(injuries || []).map((i) => isRemoved(i) ? (
            <div key={i.id} className="py-3 hairline text-sm text-equine-inkMuted">{REMOVED_LINE}</div>
          ) : (
            <div key={i.id} className="py-3 hairline">
              <div className="flex items-center justify-between mb-1">
                <div className="text-equine-ink">{i.horse_name || horses[i.horse_id]?.name} — {i.title}<CorrectionLabel row={i} /></div>
                <StatusPill tone={i.status === "resolved" ? "success" : i.status === "improving" ? "warning" : "critical"}>
                  {i.status}
                </StatusPill>
              </div>
              <div className="text-sm text-equine-inkMuted">{i.description}</div>
              {i.rehab_plan && (
                <div className="text-sm text-equine-inkMuted mt-1.5">Plan: {i.rehab_plan}</div>
              )}
              <CorrectionHistory row={i} fields={INJURY_FIELDS} />
              <CorrectionActions row={i} kind="injuries" fields={INJURY_FIELDS} replacements={injuries} onSaved={retry} />
              <RowCorrectionRequests row={i} kind="injuries" fields={INJURY_FIELDS} replacements={injuries} onSaved={retry} />
            </div>
          ))}
          </Listed>
        </Card>
      </div>
    </div>
    </StaffCorrectionRequestsProvider>
  );
}
