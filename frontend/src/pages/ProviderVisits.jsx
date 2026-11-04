import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDateTime } from "../lib/api";
import { CATEGORY_LABEL, timingLabel } from "../lib/providerVisits";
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
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";

// The server's own words when it gave any (a Premium refusal carries them in `message`); never a transport message.
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return typeof detail?.message === "string" ? detail.message : fallback;
};
const isPremiumRefusal = (error) => error?.response?.status === 403 && error?.response?.data?.detail?.code === "premium_required";

// A horse the provider no longer holds a grant on has no name here, so it is counted, not guessed.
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

function RequestRow({ row, canAccept, acting, onAccept, onDecline }) {
  const [deciding, setDeciding] = useState(false);
  const [reason, setReason] = useState("");
  const [tone, label] = REQUEST_STATUS[row.status] || ["neutral", row.status];
  const open = row.status === "open";
  return (
    <li className="border-t border-equine-graphite/40 pt-4 first:border-t-0 first:pt-0" data-testid={`visit-request-${row.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="font-display text-xl text-equine-ink leading-tight break-words">{row.service}</div>
          <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
            {[CATEGORY_LABEL[row.category] || row.category, (row.horse_names || []).join(", ")].filter(Boolean).join(" · ")}
          </div>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      <div className="text-[13px] text-equine-ink mt-2">Preferred: {timingLabel(row.preferred_timing)}</div>
      {open && <div className="text-[12.5px] text-equine-inkMuted mt-1">Answer by {fmtDateTime(row.respond_by)}</div>}
      {row.requested_by_name && <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">From {row.requested_by_name}{row.source?.kind === "care_group_visit" ? ", for a barn group visit" : ""}</div>}
      {row.note && <p className="text-[13px] text-equine-ink mt-2 whitespace-pre-wrap break-words">{row.note}</p>}
      {row.decision_reason && <p className="text-[12.5px] text-equine-inkMuted mt-2 break-words">Your reason: {row.decision_reason}</p>}
      {open && !deciding && (
        <div className="flex gap-2 flex-wrap mt-3">
          {canAccept && (
            <button type="button" className="btn-secondary" disabled={acting} onClick={() => onAccept(row)} data-testid={`visit-request-accept-${row.id}`}>
              {acting ? "Saving..." : "Accept and plan the visit"}
            </button>
          )}
          <button type="button" className="btn-secondary" disabled={acting} onClick={() => setDeciding(true)} data-testid={`visit-request-decline-${row.id}`}>Decline</button>
        </div>
      )}
      {open && deciding && (
        <form className="mt-3 max-w-xl" onSubmit={(event) => { event.preventDefault(); onDecline(row, reason.trim()); }} data-testid={`visit-request-decline-form-${row.id}`}>
          <label className="text-[12.5px] text-equine-inkMuted">Reason (the client sees this)
            <textarea className={FIELD} rows={3} maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="flex gap-2 flex-wrap mt-2">
            <button type="submit" className="btn-secondary" disabled={acting || !reason.trim()} data-testid={`visit-request-decline-send-${row.id}`}>
              {acting ? "Saving..." : "Send and decline"}
            </button>
            <button type="button" className="btn-secondary" disabled={acting} onClick={() => setDeciding(false)}>Keep the request</button>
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
  const { capture, requestConfig } = useOperationalContext(() => { setState(null); setNotice(null); });

  const load = useCallback(async () => {
    const current = capture();
    const [visits, requests, center] = await Promise.allSettled([
      api.get(VISITS, requestConfig), api.get(REQUESTS, requestConfig), api.get(CENTER, requestConfig),
    ]);
    if (!current()) return;
    const names = Object.fromEntries((center.value?.data?.shared_horses || []).map((horse) => [horse.id, horse.name]));
    setState({
      visits: visits.status === "fulfilled" ? visits.value.data?.items || [] : null,
      requests: requests.status === "fulfilled" ? requests.value.data?.items || [] : null,
      locked: visits.status === "rejected" && isPremiumRefusal(visits.reason) ? refusal(visits.reason, "") : null,
      // A 404 is a switch that is off. Anything else on a list that should answer says nothing about the list.
      failed: [visits, requests].some((one) => one.status === "rejected" && one.reason?.response?.status !== 404 && !isPremiumRefusal(one.reason)),
      names,
    });
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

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
      if (error?.response?.status === 409) await load();   // it changed: show what is true now
    } finally {
      if (current()) setActing(null);
    }
  };
  const accept = (row) => answer(row, () => api.post(`${REQUESTS}/${row.id}/accept`, {}, requestConfig), "Accepted. The visit is planned.");
  const decline = (row, reason) => answer(row, () => api.post(`${REQUESTS}/${row.id}/decline`, { reason }, requestConfig), "Declined. The client has been told.");

  const back = (
    <Link to="/dashboard/service-provider" className="inline-flex items-center gap-1.5 text-[13px] text-equine-inkMuted mb-4" data-testid="provider-visits-back">
      <ArrowLeft className="w-3.5 h-3.5" /> Service Provider Center
    </Link>
  );
  const header = <PageHeader eyebrow="Service Provider" title="Visits and requests" subtitle="Answer requests from your clients and follow the visits you've planned." />;
  if (!state) return <div data-testid="provider-visits-page">{back}{header}<div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading visits...</div></div>;

  const { visits, requests, locked, failed, names } = state;
  const offOrEmpty = visits === null && requests === null && !locked;
  const ordered = [...(requests || [])].sort((a, b) => Number(b.status === "open") - Number(a.status === "open"));
  return (
    <div data-testid="provider-visits-page">
      {back}
      {header}
      {failed && (
        <Card hover={false} className="mb-6" data-testid="provider-visits-failed">
          <p className="text-sm text-equine-ink">Some of this page could not be loaded.</p>
          <button type="button" className="btn-secondary mt-3" onClick={load}>Try again</button>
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
              <RequestRow key={row.id} row={row} canAccept={visits !== null} acting={acting === row.id} onAccept={accept} onDecline={decline} />
            ))}
          </ul>
        </Card>
      )}
      {locked && <Card hover={false} className="mb-6" data-testid="provider-visits-locked"><p className="text-sm text-equine-ink break-words">Planning visits: {locked}</p></Card>}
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
