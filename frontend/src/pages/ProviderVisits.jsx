import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDateTime } from "../lib/api";
import { CATEGORY_LABEL, timingHasPassed, timingLabel } from "../lib/providerVisits";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-26-R002, R003: a provider's visits and the requests clients have sent them. The two notice paths
// (/service-provider/visits and /service-provider/visit-requests) both open this page. Each list has its
// own switch, and the visit list is a Premium capability while the request list is not, so one can answer
// when the other doesn't: a provider on the free plan can still decline a request.
const VISITS = "/service-provider/visits";
const REQUESTS = "/service-provider/visit-requests";
const CENTER = "/service-provider/operating-center";

const VISIT_STATE = {
  planned: ["info", "Planned"],
  missed: ["warning", "Missed"],
  in_progress: ["info", "In progress"],
  recorded_with_unresolved: ["warning", "Work remaining"],
  completed: ["success", "Completed"],
  cancelled: ["neutral", "Cancelled"],
};
const REQUEST_STATUS = {
  open: ["warning", "Needs your answer"],
  accepted: ["success", "Accepted"],
  declined: ["neutral", "Declined"],
  withdrawn: ["neutral", "Withdrawn by the client"],
  expired: ["neutral", "Expired"],
};
const PLAN_ONLY = "Planning visits is part of the Provider plan.";
const NOT_YET = "Planning visits isn't available yet.";
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";

// The server's own words when it gave any (a Premium refusal carries them in `message`); never a transport message.
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return typeof detail?.message === "string" ? detail.message : fallback;
};
const isPremiumRefusal = (error) => error?.response?.status === 403 && error?.response?.data?.detail?.code === "premium_required";
const isOff = (error) => error?.response?.status === 404;

// Names come from the provider's current grants, not from the request's stored ones: a horse they no longer
// hold is counted, never named or guessed.
const horsesLabel = (ids, names) => {
  const known = (ids || []).map((id) => names[id]).filter(Boolean);
  const others = (ids || []).length - known.length;
  if (!known.length) return `${others} ${others === 1 ? "horse" : "horses"}`;
  return others ? `${known.join(", ")} and ${others} more` : known.join(", ");
};

const progress = (visit) => {
  const { horses = 0, completed = [], unresolved = [] } = visit.summary || {};
  if (!completed.length && !unresolved.length) return null;
  const done = `${completed.length} of ${horses} done`;
  return unresolved.length ? `${done}, ${unresolved.length} with work remaining` : done;
};

// Accepting plans the visit at the client's time, on every horse, so it can't work once either has gone.
const whyNoAccept = (row, names, namesKnown) => {
  if (namesKnown && (row.horse_ids || []).some((id) => !names[id])) return "You no longer have access to every horse on this request, so you can only decline it.";
  if (timingHasPassed(row.preferred_timing)) return "The preferred time has passed, so you can only decline this request for now.";
  return null;
};

function RequestRow({ row, names, namesKnown, canPlan, explained, busy, saving, onAccept, onDecline }) {
  const [deciding, setDeciding] = useState(false);
  const [reason, setReason] = useState("");
  const [tone, label] = REQUEST_STATUS[row.status] || ["neutral", row.status];
  const open = row.status === "open";
  const blocked = canPlan ? whyNoAccept(row, names, namesKnown) : explained ? null : "You can't accept requests right now, so you can only decline this one.";
  return (
    <li className="border-t border-equine-graphite/40 pt-4 first:border-t-0 first:pt-0" data-testid={`visit-request-${row.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="font-display text-xl text-equine-ink leading-tight break-words">{row.service}</div>
          <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
            {[CATEGORY_LABEL[row.category] || row.category, horsesLabel(row.horse_ids, names)].filter(Boolean).join(" · ")}
          </div>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      <div className="text-[13px] text-equine-ink mt-2">Preferred: {timingLabel(row.preferred_timing)}</div>
      {open && <div className="text-[12.5px] text-equine-inkMuted mt-1">Answer by {fmtDateTime(row.respond_by)}</div>}
      {row.requested_by_name && <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">From {row.requested_by_name}{row.source?.kind === "care_group_visit" ? ", for a barn group visit" : ""}</div>}
      {row.note && <p className="text-[13px] text-equine-ink mt-2 whitespace-pre-wrap break-words">{row.note}</p>}
      {row.decision_reason && <p className="text-[12.5px] text-equine-inkMuted mt-2 break-words">Your reason: {row.decision_reason}</p>}
      {open && blocked && <p className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`visit-request-blocked-${row.id}`}>{blocked}</p>}
      {open && !deciding && (
        <div className="flex gap-2 flex-wrap mt-3">
          {canPlan && !blocked && (
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => onAccept(row)} data-testid={`visit-request-accept-${row.id}`}>
              {saving ? "Saving..." : "Accept and plan the visit"}
            </button>
          )}
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => setDeciding(true)} data-testid={`visit-request-decline-${row.id}`}>Decline</button>
        </div>
      )}
      {open && deciding && (
        <form className="mt-3 max-w-xl" onSubmit={(event) => { event.preventDefault(); onDecline(row, reason.trim()); }} data-testid={`visit-request-decline-form-${row.id}`}>
          <label className="text-[12.5px] text-equine-inkMuted">Reason (the person who asked sees this)
            <textarea className={FIELD} rows={3} maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="flex gap-2 flex-wrap mt-2">
            <button type="submit" className="btn-secondary" disabled={busy || !reason.trim()} data-testid={`visit-request-decline-send-${row.id}`}>
              {saving ? "Saving..." : "Send and decline"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => setDeciding(false)}>Keep the request</button>
          </div>
        </form>
      )}
    </li>
  );
}

export default function ProviderVisits() {
  const [state, setState] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const latest = useRef(0);   // only the newest load may land
  const { key } = useLocation();
  const { capture, requestConfig, locked: sealed } = useOperationalContext(() => { setState(null); setNotice(null); });

  const load = useCallback(async () => {
    const current = capture();
    const run = latest.current + 1;
    latest.current = run;
    const live = () => current() && run === latest.current;
    if (!live()) return;
    // The center says whether this provider has the capability, so a free plan never asks for the visit list:
    // each refusal writes a denied audit row. If the center can't say, ask, and let the server answer.
    const center = await api.get(CENTER, requestConfig).catch(() => null);
    if (!live()) return;
    const capability = center?.data?.entitlements?.capabilities?.client_notes;
    const planning = !capability || capability === "granted";
    const [visits, requests] = await Promise.allSettled([
      planning ? api.get(VISITS, requestConfig) : null, api.get(REQUESTS, requestConfig),
    ]);
    if (!live()) return;
    // A good answer replaces the list and a switch that is off removes it, but a failed read says nothing about
    // it, so what was last shown stays.
    const list = (one, earlier) => {
      if (one.status === "fulfilled") return one.value?.data?.items || [];
      return isOff(one.reason) || isPremiumRefusal(one.reason) ? null : earlier ?? null;
    };
    const refused = visits.status === "rejected" && isPremiumRefusal(visits.reason);
    setState((before) => ({
      visits: planning ? list(visits, before?.visits) : null,
      requests: list(requests, before?.requests),
      locked: refused ? `Planning visits: ${refusal(visits.reason, PLAN_ONLY)}` : !planning ? (capability === "locked" ? PLAN_ONLY : NOT_YET) : null,
      failed: [visits, requests].some((one) => one.status === "rejected" && !isOff(one.reason) && !isPremiumRefusal(one.reason)),
      names: center ? Object.fromEntries((center.data?.shared_horses || []).map((horse) => [horse.id, horse.name])) : before?.names || {},
      namesKnown: Boolean(center) || Boolean(before?.namesKnown),
    }));
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load, key]);   // a notice tapped while already here is a new location

  const answer = async (row, send, done) => {
    if (acting) return;
    const current = capture();
    setActing(row.id); setNotice(null);
    try {
      await send();
      if (!current()) return;
      toast.success(done);
      await load();
    } catch (error) {
      if (!current()) return;
      setNotice(refusal(error, "That could not be saved. Try again."));
      // The server refused what the page offered, so what the page knows is out of date.
      if ([403, 404, 409].includes(error?.response?.status)) await load();
    } finally {
      if (current()) setActing(null);
    }
  };
  const accept = (row) => answer(row, () => api.post(`${REQUESTS}/${row.id}/accept`, {}, requestConfig), "Accepted. The visit is planned.");
  const decline = (row, reason) => answer(row, () => api.post(`${REQUESTS}/${row.id}/decline`, { reason }, requestConfig), "Declined.");

  const back = (
    <Link to="/dashboard/service-provider" className="inline-flex items-center gap-1.5 text-[13px] text-equine-inkMuted mb-4" data-testid="provider-visits-back">
      <ArrowLeft className="w-3.5 h-3.5" /> Service Provider Center
    </Link>
  );
  const header = <PageHeader eyebrow="Service Provider" title="Visits and requests" subtitle="Answer requests from your clients and follow the visits you've planned." />;
  if (sealed) return <div data-testid="provider-visits-page">{back}{header}<p className="text-sm text-equine-ink" role="status" data-testid="provider-visits-sealed">Sign in again to see your visits and requests.</p></div>;
  if (!state) return <div data-testid="provider-visits-page">{back}{header}<div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading visits...</div></div>;

  const { visits, requests, locked, failed, names, namesKnown } = state;
  const offOrEmpty = visits === null && requests === null && !locked;
  const ordered = [...(requests || [])].sort((a, b) => Number(b.status === "open") - Number(a.status === "open"));
  return (
    <div data-testid="provider-visits-page">
      {back}
      {header}
      {failed && (
        <Card hover={false} className="mb-6" data-testid="provider-visits-failed">
          <p className="text-sm text-equine-ink">Some of this page could not be loaded.</p>
          <button type="button" className="btn-secondary mt-3" onClick={() => load()}>Try again</button>
        </Card>
      )}
      {offOrEmpty && !failed && <Card hover={false} data-testid="provider-visits-off"><p className="text-sm text-equine-ink">Visits and requests aren't available on your account yet.</p></Card>}
      {notice && <p className="mb-4 text-sm text-equine-clay break-words" role="status" data-testid="provider-visits-notice">{notice}</p>}
      {requests !== null && (
        <Card hover={false} className="mb-6" data-testid="provider-visit-requests">
          <h2 className="font-display text-2xl text-equine-ink mb-3">Requests</h2>
          {ordered.length === 0 && <p className="text-sm text-equine-inkMuted">No requests from clients yet.</p>}
          <ul className="space-y-4">
            {ordered.map((row) => (
              <RequestRow key={row.id} row={row} names={names} namesKnown={namesKnown} canPlan={visits !== null} explained={Boolean(locked)} busy={acting !== null} saving={acting === row.id} onAccept={accept} onDecline={decline} />
            ))}
          </ul>
        </Card>
      )}
      {locked && <Card hover={false} className="mb-6" data-testid="provider-visits-locked"><p className="text-sm text-equine-ink break-words">{locked}{requests !== null ? " You can still decline a request." : ""}</p></Card>}
      {visits !== null && (
        <Card hover={false} className="mb-6" data-testid="provider-visits">
          <h2 className="font-display text-2xl text-equine-ink mb-3">Your visits</h2>
          {visits.length === 0 && <p className="text-sm text-equine-inkMuted">No visits yet. A request you accept appears here.</p>}
          <ul className="space-y-4">
            {visits.map((visit) => {
              const [tone, label] = VISIT_STATE[visit.state] || ["neutral", visit.state];
              return (
                <li key={visit.id} className="border-t border-equine-graphite/40 pt-4 first:border-t-0 first:pt-0" data-testid={`provider-visit-${visit.id}`}>
                  <div className="flex items-start justify-between gap-3 flex-wrap">
                    <div className="min-w-0">
                      <div className="font-display text-xl text-equine-ink leading-tight break-words">{visit.service}</div>
                      <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
                        {[CATEGORY_LABEL[visit.category] || visit.category, horsesLabel(visit.horse_ids, names)].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    <StatusPill tone={tone}>{label}</StatusPill>
                  </div>
                  <div className="text-[13px] text-equine-ink mt-2">{timingLabel(visit.timing)}</div>
                  {progress(visit) && <div className="text-[12.5px] text-equine-inkMuted mt-1">{progress(visit)}</div>}
                </li>
              );
            })}
          </ul>
        </Card>
      )}
    </div>
  );
}
