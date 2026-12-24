import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { api } from "../lib/api";
import { CATEGORY_LABEL, OUTCOME_LABEL, dayLabel, newOperationId, refusal, timingLabel } from "../lib/providerVisits";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { visitBy } from "../lib/visitAttribution";
import { AskForCorrection } from "./ClinicalCorrectionRequests";
import useDisputes from "../features/disputes/useDisputes";
import VisitComplaints from "../features/disputes/VisitComplaints";
import VisitClosure from "../features/serviceClosure/VisitClosure";
import { closurePath } from "../lib/serviceClosure";

// FF-46-R008-F1: a horse's provider visits, and the owner side's choice to share what a provider wrote with the barn.
// The server decides who may do what (word_share on each visit) and what each reader sees; this panel only shows it.
// A notice about a correction links here (#provider-visits). Every route is 404 while PROVIDER_FEATURES omits
// `provider_visits`, so the panel shows only after a good answer.
// FF-46-R010: the server marks each visit this reader can complain about (`can_complain`, only while PROVIDER_FEATURES
// names `disputes`). Until one is marked, nothing about complaints is read or shown.
// FF-46-R008: each row opens its Service & Payment view (features/serviceClosure), which only the horse's deciders can
// read and only while PROVIDER_FEATURES names `service_closure`. One read, of the first visit's view, says whether this
// reader has it for this horse; until it answers, nothing about it is shown.
const STATE = {
  planned: ["info", "Planned"], missed: ["warning", "Missed"], completed: ["success", "Completed"],
  unresolved: ["warning", "Work remaining"], cancelled: ["neutral", "Cancelled"],
};


function VisitRow({ horseId, visit, busy, saving, notice, disputes, closure, onShare, onStop, onClear }) {
  const [asking, setAsking] = useState(false);
  const [closureShown, setClosureShown] = useState(false);
  const showClosure = closure && closureShown;
  const result = visit.result;
  const choice = visit.word_share;
  useEffect(() => { if (!choice?.can_share) setAsking(false); }, [choice?.can_share]);   // no longer on offer
  const [tone, label] = STATE[visit.state] || ["neutral", visit.state];
  return (
    <li className="border-t border-equine-silver/10 pt-3 first:border-t-0 first:pt-0" data-testid={`owner-visit-${visit.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="text-equine-ivory break-words">{visit.service}</div>
          <div className="text-sm text-equine-inkMuted break-words">
            {[visitBy(visit), CATEGORY_LABEL[visit.category] || visit.category, visit.visit_mode === "virtual" ? "Virtual" : null,
              timingLabel(visit.timing)].filter(Boolean).join(" · ")}
          </div>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      {result && (
        <div className="mt-2 space-y-0.5 text-sm text-equine-ivory">
          {result.outcome !== "completed" && <div>{OUTCOME_LABEL[result.outcome] || result.outcome}</div>}
          {result.performed_on && <div className="text-sm text-equine-inkMuted">Done {dayLabel(result.performed_on)}</div>}
          {result.service_performed && <div className="break-words">{result.service_performed}</div>}
          {result.remaining_work && <div className="break-words">Still to do: {result.remaining_work}</div>}
          {result.notes && <div className="whitespace-pre-wrap break-words">{result.notes}</div>}
          {result.follow_up_due && <div className="text-sm text-equine-inkMuted">Follow up by {dayLabel(result.follow_up_due)}</div>}
        </div>
      )}
      {/* FF-06-R008-B: the owner side asks the provider to correct this result (drawn only where the server allows). */}
      {result && <AskForCorrection row={visit} collection="provider_visits" resultVersion={result.version} />}
      {choice?.shared && <div className="mt-2 text-sm text-equine-inkMuted" data-testid={`owner-visit-shared-${visit.id}`}>Shared with the barn.</div>}
      {choice?.earlier_shown && <div className="mt-2 text-sm text-equine-inkMuted" data-testid={`owner-visit-earlier-${visit.id}`}>The barn's Care Ledger still shows the earlier version of these notes.</div>}
      {choice?.on_hold && choice?.can_withdraw && <div className="mt-2 text-sm text-equine-inkMuted" data-testid={`owner-visit-on-hold-${visit.id}`}>Sharing was approved on this visit, but it isn't on the barn's Care Ledger right now.</div>}
      {notice && <p className="mt-2 text-sm text-equine-clay break-words" role="status" data-testid="owner-visits-notice">{notice}</p>}
      {choice?.can_share && !asking && (
        <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => setAsking(true)} data-testid={`owner-visit-share-${visit.id}`}>Share with the barn</button>
      )}
      {choice?.can_share && asking && (
        <div className="mt-2 space-y-2" data-testid={`owner-visit-confirm-${visit.id}`}>
          <p className="text-sm text-equine-ivory">The barn's Care Ledger for this horse will show what was done, what's still to do and the notes above. The provider is told, and you can stop sharing at any time.</p>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={busy} onClick={async () => { if (await onShare(horseId, visit)) setAsking(false); }} data-testid={`owner-visit-share-yes-${visit.id}`}>{saving ? "Saving..." : "Yes, share it"}</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setAsking(false); onClear(); }}>Not now</button>
          </div>
        </div>
      )}
      {choice?.can_withdraw && (
        <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => onStop(horseId, visit)} data-testid={`owner-visit-stop-${visit.id}`}>{saving && !asking ? "Saving..." : "Stop sharing"}</button>
      )}
      {closure && (
        <button type="button" className="btn-secondary mt-2" aria-expanded={closureShown} onClick={() => setClosureShown((was) => !was)}
          data-testid={`owner-visit-closure-toggle-${visit.id}`}>Service & Payment</button>
      )}
      {showClosure && <VisitClosure horseId={horseId} visit={visit} />}
      {/* Kept in this one place, open or closed, so a complaint being written is not lost when the view opens. */}
      <VisitComplaints visit={visit} disputes={disputes} wording={showClosure ? "concern" : "complaint"} />
    </li>
  );
}

// The providers on these visits, once each, for the service menus (FF-46-R002); never shown as an id.
const providersOf = (items) => [...new Map(items.filter((visit) => visit.provider_user_id)
  .map((visit) => [visit.provider_user_id, { id: visit.provider_user_id, name: visit.provider_name || visit.attribution?.name || null }])).values()];

// ``onProviders``: told the providers on this horse's visits (none until the read answers, or while it is off), so the
// owner side's service requests (FF-46-R002, their own section beside this one) can offer each one's menu.
export default function OwnerProviderVisitsPanel({ horseId, onProviders }) {
  const [items, setItems] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [failed, setFailed] = useState(false);
  const attempts = useRef({});
  const panel = useRef(null);
  const title = useRef(null);
  // Each Try again sits in the line that says what could not be read, which goes once its read answers that it can be
  // read (or that it is not shown), and the browser then drops focus to the page. Focus goes to the panel's title
  // instead, unless it has gone somewhere else. A press is followed until the first render after its read answers: a
  // button still there then means the read failed again, and a later read that clears the line is not this press's.
  const retried = useRef(null);
  const retry = (read) => async (event) => {
    const press = { button: event.currentTarget, answered: false };
    retried.current = press;
    try { await read(); } finally { press.answered = true; }
  };
  useLayoutEffect(() => {
    const press = retried.current;
    if (!press) return;
    if (press.button.isConnected) {
      if (press.answered) retried.current = null;
      return;
    }
    retried.current = null;
    const active = document.activeElement;
    if (!active || active === document.body) title.current?.focus();
  });
  const { hash, key } = useLocation();
  const landing = hash === "#provider-visits" ? key : null;   // each arrival, even from this same page, as the bell's is
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setNotice(null); });
  const disputes = useDisputes(Boolean(items?.some((visit) => visit.can_complain)));
  const [closure, setClosure] = useState(false);
  const firstVisit = items?.[0]?.id || null;
  useEffect(() => {
    setClosure(false);
    if (!firstVisit) return;
    const current = capture();
    (async () => {
      try {
        const answer = await api.get(closurePath(horseId, firstVisit), requestConfig);
        if (current()) setClosure(Boolean(answer?.data));   // an answer with a body: the view is there for this reader
      } catch {
        if (current()) setClosure(false);   // off, not a decider for this horse, or not known: nothing is offered
      }
    })();
  }, [horseId, firstVisit, capture, requestConfig]);

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/provider-visits`, requestConfig);
      if (current()) { setItems(data?.items || []); setFailed(false); }
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { setItems(null); setFailed(false); }   // off, or not for this reader
      else setFailed(true);
    }
  }, [horseId, capture, requestConfig]);
  useEffect(() => { load(); }, [load, landing]);

  const ready = Boolean(items?.length);
  const report = useRef(onProviders);
  report.current = onProviders;
  useEffect(() => { report.current?.(providersOf(items || [])); }, [items]);
  useEffect(() => { if (ready && landing !== null) panel.current?.scrollIntoView?.({ block: "start", behavior: "auto" }); }, [ready, landing]);

  const act = async (visit, send, done) => {
    if (acting) return false;
    const current = capture();
    setActing(visit.id); setNotice(null);
    try {
      await send();
      if (!current()) return false;
      toast.success(typeof done === "function" ? done() : done);
      await load();
      return true;
    } catch (error) {
      if (!current()) return false;
      setNotice({ id: visit.id, text: refusal(error, "That could not be saved. Try again.") });
      if ([403, 404, 409].includes(error?.response?.status)) await load();   // what the page offered is out of date
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };
  const base = (id, visit) => `/horses/${encodeURIComponent(id)}/provider-visits/${encodeURIComponent(visit.id)}/share-words`;
  const share = (id, visit) => {
    // One id per intended approval, until the server has answered it: sending it again after a lost response is the
    // same approval. Once answered, a later approval is a new one: the server refuses an id whose share was withdrawn.
    const version = visit.result.version;
    const attempt = `${visit.id}:${version}`;
    attempts.current[attempt] = attempts.current[attempt] || newOperationId();
    const answered = () => { delete attempts.current[attempt]; };
    let ledger = null;
    return act(visit, async () => {
      try {
        const { data } = await api.post(base(id, visit), { result_version: version, operation_id: attempts.current[attempt] }, requestConfig);
        ledger = data?.ledger;
        answered();
      } catch (error) {
        if (error?.response?.status < 500) answered();
        throw error;
      }
    }, () => (["shared", "replayed"].includes(ledger) ? "Shared with the barn." : "Approved, but it isn't on the barn's Care Ledger yet."));
  };
  const stop = (id, visit) => act(visit, async () => {
    await api.post(`${base(id, visit)}/withdraw`, {}, requestConfig);
    Object.keys(attempts.current).filter((attempt) => attempt.startsWith(`${visit.id}:`)).forEach((attempt) => { delete attempts.current[attempt]; });
  }, "Sharing stopped.");

  // A notice's link lands here, so a failed read says so; anyone else just doesn't get the panel yet.
  if (failed && !ready && landing !== null) {
    return (
      <section id="provider-visits" data-testid="owner-provider-visits-failed" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4">
        <p className="text-sm text-equine-ivory">Provider visits could not be loaded.</p>
        <button type="button" className="btn-secondary mt-2" onClick={retry(load)}>Try again</button>
      </section>
    );
  }
  if (!ready) return null;
  return (
    <section ref={panel} id="provider-visits" data-testid="owner-provider-visits" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 scroll-mt-20">
      <div ref={title} tabIndex={-1} className="label-eyebrow mb-2">Provider Visits</div>
      {failed && (
        <p className="mb-2 text-sm text-equine-clay" data-testid="owner-visits-stale">
          This may be out of date. <button type="button" className="underline" onClick={retry(load)}>Try again</button>
        </p>
      )}
      {disputes.failed && (
        <p className="mb-2 text-sm text-equine-clay" data-testid="owner-visits-complaints-failed">
          Your complaints about these visits could not be loaded{disputes.available ? " again" : ""}. <button type="button" className="underline" onClick={retry(disputes.load)}>Try again</button>
        </p>
      )}
      <ul className="space-y-3">
        {items.map((visit) => (
          <VisitRow key={visit.id} horseId={horseId} visit={visit} busy={acting !== null} saving={acting === visit.id}
            notice={notice?.id === visit.id ? notice.text : null} disputes={disputes} closure={closure} onShare={share} onStop={stop} onClear={() => setNotice(null)} />
        ))}
      </ul>
    </section>
  );
}
