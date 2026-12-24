import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDateTime } from "../lib/api";
import { CATEGORY_LABEL, OUTCOME_LABEL, dayLabel, timingHasPassed, timingLabel } from "../lib/providerVisits";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { ProviderCheckoutScope, ProviderPlanLink } from "../components/ProviderPlanOffer";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { CancelVisitForm, FIELD, FormNotice, PlanVisitForm, RescheduleForm, ResultForm } from "./ProviderVisitForms";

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
  withdrawn: ["neutral", "No longer open"],   // any request that ended without an answer
  expired: ["neutral", "Expired"],
};
const PLAN_ONLY = "Planning visits is part of the Provider plan.";
const NOT_YET = "Planning visits isn't available yet.";
const OWN_CATEGORY = { veterinarian: "vet", farrier: "farrier" };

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

function RequestRow({ row, names, namesKnown, canPlan, explained, busy, saving, notice, onClear, onAccept, onDecline }) {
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
          <div className="text-sm text-equine-inkMuted mt-1 break-words">
            {[CATEGORY_LABEL[row.category] || row.category, horsesLabel(row.horse_ids, names)].filter(Boolean).join(" · ")}
          </div>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      <div className="text-sm text-equine-ink mt-2">Preferred: {timingLabel(row.preferred_timing)}</div>
      {open && <div className="text-sm text-equine-inkMuted mt-1">Answer by {fmtDateTime(row.respond_by)}</div>}
      {row.requested_by_name && <div className="text-sm text-equine-inkMuted mt-1 break-words">From {row.requested_by_name}{row.source?.kind === "care_group_visit" ? ", for a barn group visit" : ""}</div>}
      {row.note && <p className="text-sm text-equine-ink mt-2 whitespace-pre-wrap break-words">{row.note}</p>}
      {row.decision_reason && <p className="text-sm text-equine-inkMuted mt-2 break-words">Your reason: {row.decision_reason}</p>}
      {open && blocked && <p className="text-sm text-equine-inkMuted mt-2" data-testid={`visit-request-blocked-${row.id}`}>{blocked}</p>}
      {notice && <div className="mt-2"><FormNotice>{notice}</FormNotice></div>}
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
          <label className="text-sm text-equine-inkMuted">Reason (the person who asked sees this)
            <textarea className={FIELD} rows={3} maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="flex gap-2 flex-wrap mt-2">
            <button type="submit" className="btn-secondary" disabled={busy || !reason.trim()} data-testid={`visit-request-decline-send-${row.id}`}>
              {saving ? "Saving..." : "Send and decline"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setDeciding(false); onClear(); }}>Keep the request</button>
          </div>
        </form>
      )}
    </li>
  );
}

// FF-10-R010 (G-064): the results answer's care_ledger, where the result was saved and its care-history entry wasn't
// written (core/provider_service_closure.ledger_outcome). "failed": sending the same result again can write it, so the
// row offers Try Again; "refused": it can't. Shown while the page is open only: after a reload nothing reads it again.
const LEDGER_NOTICE = {
  failed: "Result saved. It isn't in the horse's care history yet.",
  refused: "Result saved. It couldn't be added to the horse's care history.",
};

function HorseResult({ visit, horseId, name, namesKnown, canRecord, showAction, busy, onOpen, ledger, onRetryLedger }) {
  const latest = (visit.results || []).find((row) => row.horse_id === horseId);
  return (
    <li className="text-sm text-equine-ink" data-testid={`visit-result-${visit.id}-${horseId}`}>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <span className="min-w-0 break-words">{name || (namesKnown ? "A horse no longer shared with you" : "A horse")}: {latest ? OUTCOME_LABEL[latest.outcome] || latest.outcome : "No result yet"}{latest?.version > 1 ? " (corrected)" : ""}</span>
        {canRecord && showAction && <button type="button" className="underline text-sm text-equine-inkMuted" disabled={busy} onClick={() => onOpen(horseId)} data-testid={`visit-result-open-${visit.id}-${horseId}`}>{latest ? "Correct" : "Record the result"}</button>}
      </div>
      {latest?.performed_on && <div className="text-sm text-equine-inkMuted mt-0.5">Done {dayLabel(latest.performed_on)}</div>}
      {latest?.service_performed && <div className="text-sm text-equine-inkMuted mt-0.5 break-words">{latest.service_performed}</div>}
      {latest?.remaining_work && <div className="text-sm text-equine-inkMuted mt-0.5 break-words">Still to do: {latest.remaining_work}</div>}
      {latest?.notes && <div className="text-sm text-equine-inkMuted mt-0.5 whitespace-pre-wrap break-words">{latest.notes}</div>}
      {latest?.follow_up_due && <div className="text-sm text-equine-inkMuted mt-0.5">Follow up by {dayLabel(latest.follow_up_due)}</div>}
      {ledger && (
        <p className="text-sm text-equine-clay mt-1 break-words" role="status" data-testid={`visit-ledger-${visit.id}-${horseId}`}>
          {LEDGER_NOTICE[ledger.kind]}
          {ledger.kind === "failed" && (
            <> <button type="button" className="underline" disabled={busy} onClick={() => onRetryLedger(visit, horseId)}>Try Again</button></>
          )}
        </p>
      )}
    </li>
  );
}

function VisitRow({ visit, names, namesKnown, busy, saving, notice, onClear, onReschedule, onCancel, onResult, ledger = {}, onRetryLedger }) {
  const [opened, setOpened] = useState(null);
  const [tone, label] = VISIT_STATE[visit.state] || ["neutral", visit.state];
  const earlier = (visit.timing_history || []).slice(-1)[0];
  // As the server decides: results lock a visit. Moving it needs every horse's grant; cancelling it needs none.
  const open = visit.status === "planned" && !(visit.results || []).length;
  const canMove = open && !(namesKnown && (visit.horse_ids || []).some((id) => !names[id]));
  // One form at a time: a saved result locks the time and the visit, so the others could be out of date at once.
  const recording = opened?.horse;
  // The server needs a grant on the horse, for a correction too. Without names, a visit with several horses can't say
  // which row is which, and a result on the wrong horse can reach its care history, so only a single horse is offered.
  const unnamed = !namesKnown && (visit.horse_ids || []).length > 1;
  const mayRecord = (id) => Boolean(names[id]) || (!namesKnown && !unnamed);
  const gone = (opened === "time" && !canMove) || (opened === "cancel" && !open) || (recording && !mayRecord(recording));
  const changing = gone ? null : opened;
  useEffect(() => { if (gone) setOpened(null); }, [gone]);   // access went: the form goes for good
  const close = () => { setOpened(null); onClear(); };
  const latestFor = (id) => (visit.results || []).find((row) => row.horse_id === id);
  return (
    <li className="border-t border-equine-graphite/40 pt-4 first:border-t-0 first:pt-0" data-testid={`provider-visit-${visit.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="font-display text-xl text-equine-ink leading-tight break-words">{visit.service}</div>
          <div className="text-sm text-equine-inkMuted mt-1 break-words">
            {[CATEGORY_LABEL[visit.category] || visit.category, visit.visit_mode === "virtual" ? "Virtual" : null,
              horsesLabel(visit.horse_ids, names)].filter(Boolean).join(" · ")}
          </div>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      <div className="text-sm text-equine-ink mt-2">{timingLabel(visit.timing)}</div>
      {earlier && <div className="text-sm text-equine-inkMuted mt-1 break-words">Was {timingLabel(earlier.timing)}{earlier.reason ? `: ${earlier.reason}` : ""}</div>}
      {visit.cancel_reason && <div className="text-sm text-equine-inkMuted mt-1 break-words">Your reason: {visit.cancel_reason}</div>}
      {progress(visit) && <div className="text-sm text-equine-inkMuted mt-1">{progress(visit)}</div>}
      {visit.status !== "cancelled" && (
        <ul className="mt-3 space-y-2">
          {(visit.horse_ids || []).map((id) => (
            <HorseResult key={id} visit={visit} horseId={id} name={names[id]} namesKnown={namesKnown} canRecord={mayRecord(id)} showAction={!changing} busy={busy} onOpen={(horse) => setOpened({ horse })} ledger={ledger[id]} onRetryLedger={onRetryLedger} />
          ))}
        </ul>
      )}
      {unnamed && visit.status !== "cancelled" && <p className="text-sm text-equine-inkMuted mt-2" data-testid={`visit-unnamed-${visit.id}`}>Horse names couldn't be loaded, so results can't be recorded here right now. Reload the page to try again.</p>}
      {notice && <div className="mt-2"><FormNotice>{notice}</FormNotice></div>}
      {open && !changing && (
        <div className="flex gap-2 flex-wrap mt-3">
          {canMove && <button type="button" className="btn-secondary" disabled={busy} onClick={() => setOpened("time")} data-testid={`visit-reschedule-${visit.id}`}>Change the time</button>}
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => setOpened("cancel")} data-testid={`visit-cancel-${visit.id}`}>Cancel the visit</button>
        </div>
      )}
      {/* Keyed by revision: if the visit changes under an open form, the form starts again from what is true now,
          so a change only ever applies to the visit it was opened on. A result is keyed by that horse's own version:
          another horse's result moves the revision too, and that is no reason to lose what was typed here. */}
      {open && changing === "time" && <RescheduleForm key={visit.revision} visit={visit} busy={busy} saving={saving} onSave={(body) => onReschedule(visit, body)} onClose={close} />}
      {open && changing === "cancel" && <CancelVisitForm key={visit.revision} visit={visit} busy={busy} saving={saving} onCancel={(body) => onCancel(visit, body)} onClose={close} />}
      {changing?.horse && visit.status !== "cancelled" && (
        <ResultForm key={latestFor(changing.horse)?.version || 0} visit={visit} horseId={changing.horse} horseName={names[changing.horse] || "this horse"}
          latest={latestFor(changing.horse)} busy={busy} saving={saving} onSave={(body) => onResult(visit, body)} onClose={close} />
      )}
    </li>
  );
}

export default function ProviderVisits() {
  const [state, setState] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [ledger, setLedger] = useState({});   // visit id -> horse id -> { kind, body }: a result saved without its entry
  const resending = useRef(false);            // one Try Again at a time: a double click sends once
  const [planning, setPlanning] = useState(false);
  const latest = useRef(0);   // only the newest load may land
  const { key } = useLocation();
  const { user, capture, requestConfig, locked: sealed } = useOperationalContext(() => { setState(null); setNotice(null); setPlanning(false); });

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
    const mayPlan = !capability || capability === "granted";
    const [visits, requests] = await Promise.allSettled([
      mayPlan ? api.get(VISITS, requestConfig) : null, api.get(REQUESTS, requestConfig),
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
      visits: mayPlan ? list(visits, before?.visits) : null,
      // visit_modes: the server says so only with the switch on; a failed read keeps what was known
      modes: visits.status === "fulfilled" ? Boolean(visits.value?.data?.visit_modes) : Boolean(before?.modes),
      requests: list(requests, before?.requests),
      locked: refused ? `Planning visits: ${refusal(visits.reason, PLAN_ONLY)}` : !mayPlan ? (capability === "locked" ? PLAN_ONLY : NOT_YET) : null,
      // #1618: the plan is the reason (the center says locked, or the server refused for want of it, not because the
      // capability is not yet available to any plan): link to where it is chosen.
      planLink: refused ? visits.reason?.response?.data?.detail?.state === "locked" : !mayPlan && capability === "locked",
      failed: [visits, requests].some((one) => one.status === "rejected" && !isOff(one.reason) && !isPremiumRefusal(one.reason)),
      horses: center ? center.data?.shared_horses || [] : before?.horses || [],
      names: center ? Object.fromEntries((center.data?.shared_horses || []).map((horse) => [horse.id, horse.name])) : before?.names || {},
      namesKnown: Boolean(center),
    }));
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load, key]);   // a notice tapped while already here is a new location

  const answer = async (row, send, done) => {
    if (acting) return false;
    const current = capture();
    setActing(row.id); setNotice(null);
    try {
      await send();
      if (!current()) return false;
      if (done) toast.success(done);
      await load();
      return true;
    } catch (error) {
      if (!current()) return false;
      setNotice({ id: row.id, text: refusal(error, "That could not be saved. Try again.") });
      // The server refused what the page offered, so what the page knows is out of date.
      if ([403, 404, 409].includes(error?.response?.status)) await load();
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };
  const accept = (row) => answer(row, () => api.post(`${REQUESTS}/${row.id}/accept`, {}, requestConfig), "Accepted. The visit is planned.");
  const decline = (row, reason) => answer(row, () => api.post(`${REQUESTS}/${row.id}/decline`, { reason }, requestConfig), "Declined.");
  const planVisit = (body) => answer({ id: "new-visit" }, () => api.post(VISITS, body, requestConfig), "Visit planned.");
  const reschedule = (visit, body) => answer(visit, () => api.post(`${VISITS}/${visit.id}/reschedule`, body, requestConfig), "New time saved.");
  const cancelVisit = (visit, body) => answer(visit, () => api.post(`${VISITS}/${visit.id}/cancel`, body, requestConfig), "Visit cancelled.");
  // Each answer says whether this horse's care-history entry was written; the notice follows the latest answer.
  const sendResult = async (visit, body, done) => {
    let answered = null;
    const ok = await answer(visit, async () => { answered = await api.post(`${VISITS}/${visit.id}/results`, body, requestConfig); }, done);
    if (ok) {
      const kind = LEDGER_NOTICE[answered?.data?.care_ledger] ? answered.data.care_ledger : null;
      setLedger((before) => {
        const horses = { ...(before[visit.id] || {}) };
        if (kind) horses[body.horse_id] = { kind, body }; else delete horses[body.horse_id];
        return { ...before, [visit.id]: horses };
      });
      if (!kind && done === null) toast.success("Added to the horse's care history.");
    }
    return ok;
  };
  const recordResult = (visit, body) => sendResult(visit, body, "Result saved.");
  // Try Again sends the identical request, the same operation id included: the server replays the saved result and
  // writes the entry once.
  const retryLedger = async (visit, horseId) => {
    const held = ledger[visit.id]?.[horseId];
    if (!held || held.kind !== "failed" || resending.current) return;
    resending.current = true;
    try { await sendResult(visit, held.body, null); } finally { resending.current = false; }
  };

  // FF-07-R009: a way back, not a new visit, so Home offers no Back to this page.
  const back = (
    <Link to="/dashboard/service-provider" state={{ appBack: true }} className="inline-flex items-center gap-1.5 text-sm text-equine-inkMuted mb-4" data-testid="provider-visits-back">
      <ArrowLeft className="w-3.5 h-3.5" /> Home
    </Link>
  );
  const header = <PageHeader eyebrow="Service Provider" title="Visits and Requests" subtitle="Answer requests from your clients and follow the visits you've planned." />;
  if (sealed) return <div data-testid="provider-visits-page">{back}{header}<p className="text-sm text-equine-ink" role="status" data-testid="provider-visits-sealed">Sign in again to see your visits and requests.</p></div>;
  if (!state) return <div data-testid="provider-visits-page">{back}{header}<div className="py-10 text-center text-equine-inkMuted text-sm">Loading visits...</div></div>;

  const { visits, requests, locked, planLink, failed, horses, names, namesKnown } = state;
  const clearNotice = () => setNotice(null);
  // A refusal shows beside what was refused, unless the reload took that away too.
  const beside = notice && (notice.id === "new-visit" ? planning && visits !== null : [...(requests || []), ...(visits || [])].some((row) => row.id === notice.id));
  const offOrEmpty = visits === null && requests === null && !locked;
  const ordered = [...(requests || [])].sort((a, b) => Number(b.status === "open") - Number(a.status === "open"));
  return (
    <ProviderCheckoutScope>
    <div data-testid="provider-visits-page">
      {back}
      {header}
      {failed && (
        <Card hover={false} className="mb-6" data-testid="provider-visits-failed">
          <p className="text-sm text-equine-ink">Some of this page could not be loaded.</p>
          <button type="button" className="btn-secondary mt-3" onClick={() => load()}>Try again</button>
        </Card>
      )}
      {notice && !beside && <div className="mb-4"><FormNotice>{notice.text}</FormNotice></div>}
      {offOrEmpty && !failed && <Card hover={false} data-testid="provider-visits-off"><p className="text-sm text-equine-ink">Visits and Requests aren't available on your account yet.</p></Card>}
      {requests !== null && (
        <Card hover={false} className="mb-6" data-testid="provider-visit-requests">
          <h2 className="font-display text-2xl text-equine-ink mb-3">Requests</h2>
          {ordered.length === 0 && <p className="text-sm text-equine-inkMuted">No requests from clients yet.</p>}
          <ul className="space-y-4">
            {ordered.map((row) => (
              <RequestRow key={row.id} row={row} names={names} namesKnown={namesKnown} canPlan={visits !== null} explained={Boolean(locked)} busy={acting !== null} saving={acting === row.id} notice={notice?.id === row.id ? notice.text : null} onClear={clearNotice} onAccept={accept} onDecline={decline} />
            ))}
          </ul>
        </Card>
      )}
      {locked && <Card hover={false} className="mb-6" data-testid="provider-visits-locked"><p className="text-sm text-equine-ink break-words">{locked}{requests !== null ? " You can still decline a request." : ""}</p>{planLink && <ProviderPlanLink testid="provider-visits-plan-link" />}</Card>}
      {visits !== null && (
        <Card hover={false} className="mb-6" data-testid="provider-visits">
          <div className="flex items-center justify-between gap-3 flex-wrap mb-3">
            <h2 className="font-display text-2xl text-equine-ink">Your Visits</h2>
            {!planning && horses.length > 0 && <button type="button" className="btn-secondary" onClick={() => setPlanning(true)} data-testid="plan-visit-open">Plan a visit</button>}
          </div>
          {planning && <PlanVisitForm horses={horses} category={OWN_CATEGORY[user?.role] || "other"} modes={Boolean(state?.modes)} busy={acting !== null} saving={acting === "new-visit"} notice={notice?.id === "new-visit" ? notice.text : null} onPlan={planVisit} onClose={() => { setPlanning(false); clearNotice(); }} />}
          {visits.length === 0 && <p className="text-sm text-equine-inkMuted">No visits yet. Plan one, or accept a request.</p>}
          <ul className="space-y-4">
            {visits.map((visit) => (
              <VisitRow key={visit.id} visit={visit} names={names} namesKnown={namesKnown} busy={acting !== null} saving={acting === visit.id} notice={notice?.id === visit.id ? notice.text : null} onClear={clearNotice} onReschedule={reschedule} onCancel={cancelVisit} onResult={recordResult} ledger={ledger[visit.id]} onRetryLedger={retryLedger} />
            ))}
          </ul>
        </Card>
      )}
    </div>
    </ProviderCheckoutScope>
  );
}
