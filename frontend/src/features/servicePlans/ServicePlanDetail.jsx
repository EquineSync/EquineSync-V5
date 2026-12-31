import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, activeBarn } from "../../lib/api";
import { Card, PageHeader, StatusPill } from "../../components/Primitives";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { readFailure } from "../../lib/readFailure";
import { refusal } from "../../lib/providerVisits";
import ReadProblem from "../../components/ReadProblem";
import SignInAgain from "../../components/SignInAgain";
import PlanTermsFields, { termsBody, termsForm, termsProblem } from "./PlanTermsFields";
import PlanPauseForm, { EMPTY_PAUSE, pauseBody, pauseProblem } from "./PlanPauseForm";
import {
  CHANGE_LABEL, CHARGES_LABEL, STATE, VISITS_LABEL, accepted, categoryLabel, changeValue, cents, continuationWords, day,
  daysBetween, governing, latestAccepted, pagePath, pendingPause, pendingVersion, planRoute, plusDays, priceLine,
  shownVersion, standingEnd, stateKey, uncertain,
} from "../../lib/servicePlans";

// FF-46-R006: one recurring provider service plan, for either side (founder A25 with QR-103, QR-104 and QR-106;
// routes/provider_service_plans.py, core/agreement_lifecycle.py). The provider is the offering side and the horse's
// adult owners the deciding side, but after the offer either side may propose a change, a renewal or a pause, and the
// other side decides it against the exact terms it was shown (terms_hash from the comparison, effects_hash from the
// pause). A pending or declined proposal never changes the agreed terms, which stay on screen as they are. "Ending soon"
// shows inside the last 30 days of a fixed term with Renew Unchanged, Renew With Changes and End as Agreed (on the agreed end date); an
// agreed month-to-month continuation shows as scheduled and then runs without a new signature. A pause has no effect
// of its own, and nothing resumes until a return is recorded. The server decides who may act, checked live on every
// read and write; this page offers only what the plan's state allows and shows the server's own words for a refusal.
// The server's day (UTC) is status.on; every date limit here uses it.

export default function ServicePlanDetail({ side }) {
  const { user } = useAuth();
  const { planId } = useParams();
  return <PlanWorkspace side={side} planId={planId} key={JSON.stringify([user?.id, activeBarn.get(), user?.barn_id, user?.role, side, planId])} />;
}

const VERSION_STATUS = { proposed: "Waiting for a decision", accepted: "Agreed", declined: "Declined", withdrawn: "Withdrawn" };
const PAUSE_STATUS = { proposed: "Waiting for a decision", accepted: "Agreed", declined: "Declined", withdrawn: "Withdrawn", returned: "Returned" };

const sideWords = (side) => (actor) => (actor === side ? "you" : actor === "provider" ? "the provider" : "the owner");
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

function TermsList({ version, testid }) {
  if (!version) return null;
  const t = version.terms || {};
  return (
    <dl className="grid sm:grid-cols-2 gap-x-6 gap-y-2 text-sm" data-testid={testid}>
      <div><dt className="text-equine-inkMuted">Service</dt><dd className="text-equine-ink">{t.service}</dd></div>
      <div><dt className="text-equine-inkMuted">Category</dt><dd className="text-equine-ink">{categoryLabel(t.category)}</dd></div>
      <div><dt className="text-equine-inkMuted">Price</dt><dd className="text-equine-ink">{priceLine(t)}</dd></div>
      <div><dt className="text-equine-inkMuted">Starts</dt><dd className="text-equine-ink">{day(version.effective_from)}</dd></div>
      <div><dt className="text-equine-inkMuted">Term ends</dt><dd className="text-equine-ink">{version.ends_on ? day(version.ends_on) : "No end date"}</dd></div>
      <div><dt className="text-equine-inkMuted">After the term</dt><dd className="text-equine-ink">
        {version.continuation === "month_to_month" ? `Continues month to month: ${continuationWords(version.continuation_terms)}` : version.ends_on ? "Ends" : "—"}
      </dd></div>
      {t.description && <div className="sm:col-span-2"><dt className="text-equine-inkMuted">Description</dt><dd className="text-equine-ink whitespace-pre-line">{t.description}</dd></div>}
    </dl>
  );
}

// What the state of the plan means today, in a sentence.
function stateSentence(plan, side) {
  const s = plan.status || {};
  const key = stateKey(plan);
  const who = sideWords(side);
  const end = standingEnd(plan);
  const version = governing(plan);
  const underlying = s.state === "paused" ? s.underlying_state : s.state;
  if (key === "offered") return side === "owner" ? "This plan is offered to you. Nothing starts until you accept it." : "Offered. The owner hasn't decided yet.";
  if (key === "not_agreed") {
    const last = (plan.versions || []).slice(-1)[0] || {};
    return last.status === "withdrawn" ? `Not agreed: ${who(last.decided_side || last.proposed_side)} withdrew the offer.`
      : `Not agreed: ${who(last.decided_side || "owner")} declined the offer.`;
  }
  if (key === "ended") return s.ended_reason === "horse_sold" ? "This plan ended when the horse was sold." : `This plan ended on ${day(s.ends_on)}.`;
  if (key === "not_started") return `Agreed. It starts on ${day(latestAccepted(plan)?.effective_from)}.`;
  const lines = [];
  if (key === "paused") lines.push(`Paused since ${day(s.pause?.starts_on)}; expected back on ${day(s.pause?.expected_return_on)}.`);
  if (underlying === "ending_soon") lines.push(end ? `Ending soon: this plan ends on ${day(s.ends_on)}, as ${who(end.side)} chose.` : `Ending soon: the term ends on ${day(s.ends_on)}.`);
  else if (underlying === "continuation_scheduled") lines.push(`The term ends on ${day(s.ends_on)}. It then continues month to month at ${continuationWords(version?.continuation_terms)}, as agreed.`);
  else if (underlying === "continuing") lines.push(`Continuing month to month at ${continuationWords(s.continuation_terms)}. This month runs ${day(s.period?.starts_on)} to ${day(s.period?.ends_on)}.`);
  else if (underlying === "active") lines.push(s.ends_on ? `Active. The term ends on ${day(s.ends_on)}.` : "Active, with no end date.");
  return lines.join(" ");
}

function Comparison({ comparison, version }) {
  if (!comparison) return <div role="status" className="text-sm text-equine-inkMuted py-2">Loading what changes…</div>;
  if (comparison.failed) return null;   // said by the card, with Try again
  const data = comparison.data;
  if (data.current_number === null || data.current_number === undefined) {
    return <TermsList version={version} testid="service-plan-offer-terms" />;
  }
  const keys = Object.keys(data.changed || {});
  return (
    <div className="space-y-2" data-testid="service-plan-compare">
      <p className="text-sm text-equine-inkMuted">Compared with agreed version {data.current_number}. Anything not listed stays as agreed.</p>
      {keys.length === 0 ? <p className="text-sm text-equine-ink">The same terms, from a new date.</p> : (
        <ul className="space-y-1 text-sm">
          {keys.map((key) => {
            const change = data.changed[key];
            const from = key === "ends_on" && change.from_effective ? change.from_effective : change.from;
            return (
              <li key={key} data-testid={`service-plan-change-${key}`}>
                <span className="text-equine-inkMuted">{CHANGE_LABEL[key] || key.replace(/_/g, " ")}: </span>
                <span className="text-equine-ink">{changeValue(key, from)} → {changeValue(key, change.to)}</span>
                {key === "ends_on" && change.from_effective && <span className="text-equine-inkMuted"> (agreed pauses moved it from {day(change.from)})</span>}
              </li>
            );
          })}
        </ul>
      )}
      {(data.supersedes || []).length > 0 && (
        <p className="text-sm text-equine-ink" data-testid="service-plan-compare-supersedes">
          This replaces agreed version {data.supersedes.join(", ")}, which hasn't started yet.
        </p>
      )}
    </div>
  );
}

function PauseWords({ pause }) {
  const e = pause.effects || {};
  return (
    <ul className="text-sm text-equine-ink space-y-1">
      <li>From {day(pause.starts_on)}; expected back on {day(pause.expected_return_on)}.</li>
      <li>{CHARGES_LABEL[e.charges] || e.charges}{e.charges === "reduced" ? `: ${cents(e.reduced_price_cents)} each time` : ""}.</li>
      <li>{VISITS_LABEL[e.visits] || e.visits}.</li>
      {pause.end_date_effect_days > 0 && <li>Adds {pause.end_date_effect_days} days to the end of the term.</li>}
      {e.note && <li className="whitespace-pre-line">Note: {e.note}</li>}
    </ul>
  );
}

function PlanWorkspace({ side, planId }) {
  const [plan, setPlan] = useState(null);
  const [failed, setFailed] = useState(null);
  const [pending, setPending] = useState(false);
  const [busy, setBusy] = useState(null);
  const [notice, setNotice] = useState(null);
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(null);   // "change" | "renew" | "renew_same" | "pause" | "end" | "return"
  const [terms, setTerms] = useState(null);
  const [supersede, setSupersede] = useState(false);
  const [pause, setPause] = useState(EMPTY_PAUSE);
  const [review, setReview] = useState("");
  const [comparison, setComparison] = useState(null);   // { key, data } | { key, failed }
  const gate = useRef(false);
  const readNo = useRef(0);
  const writeNo = useRef(0);
  const compareNo = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => {
    readNo.current += 1; writeNo.current += 1; compareNo.current += 1; gate.current = false;
    setPlan(null); setFailed(null); setBusy(null); setOpen(null); setComparison(null);
  });
  const who = sideWords(side);

  const load = useCallback(async () => {
    const current = capture();
    const n = ++readNo.current;
    const mine = () => current() && n === readNo.current;
    setPending(true);
    try {
      const { data } = await api.get(planRoute(planId), requestConfig);
      if (!mine()) return;
      setPlan(data); setFailed(null);
      // Record Return sits on the Paused card. A plan read again with no current pause (a return that landed though its
      // answer did not) has no such card, so the form closes and the page's own line and its actions show.
      if (!(data?.status?.pause && data.status.state !== "ended")) setOpen((was) => (was === "return" ? null : was));
    } catch (err) {
      if (!mine()) return;
      const kind = readFailure(err);
      if (kind !== "failed") { setPlan(null); setOpen(null); }
      setFailed(kind);
    } finally {
      if (mine()) setPending(false);
    }
  }, [capture, requestConfig, planId]);
  useEffect(() => { load(); }, [load]);

  // The comparison of the open proposal: what the deciding side accepts is the terms_hash this read returns.
  const proposal = pendingVersion(plan);
  const compareKey = proposal ? `${proposal.number}:${proposal.terms_hash}` : null;
  const loadCompare = useCallback(async () => {
    if (!compareKey) return;
    const current = capture();
    const n = ++compareNo.current;
    const [number] = compareKey.split(":");
    setComparison(null);
    try {
      const { data } = await api.get(`${planRoute(planId)}/versions/${number}/compare`, requestConfig);
      if (current() && n === compareNo.current) setComparison({ key: compareKey, data });
    } catch (err) {
      if (current() && n === compareNo.current) setComparison({ key: compareKey, failed: readFailure(err) });
    }
  }, [capture, requestConfig, planId, compareKey]);
  useEffect(() => { loadCompare(); }, [loadCompare]);

  // One write at a time. Each write's answer is the plan as it now stands. A refusal says the server's own words. An
  // answer that says nothing about whether the write landed (none at all, the server's own failure, a timeout or a rate
  // limit: `uncertain`, as on the offer page) may still have been saved, so the plan is read again rather than the
  // write repeated. A lapsed sign-in is handled first: it asks to sign in again.
  const write = async (key, path, body, done) => {
    if (gate.current) return false;
    gate.current = true;
    const current = capture();
    const n = ++writeNo.current;
    setBusy(key); setError(null); setNotice(null);
    try {
      const { data } = await api.post(`${planRoute(planId)}${path}`, body || {}, requestConfig);
      if (!current()) return false;
      readNo.current += 1;   // a read still out started before this write: its answer is older than this one
      setPlan(data); setFailed(null); setOpen(null);
      setNotice(typeof done === "function" ? done(data) : done);
      return true;
    } catch (err) {
      if (!current()) return false;
      const status = err?.response?.status;
      if (status === 401) { setFailed("signedOut"); setPlan(null); return false; }
      const unsure = uncertain(err);
      setError(unsure ? "We couldn't confirm that this was saved. The plan has been read again: check it before trying again."
        : refusal(err, "This could not be saved."));
      if (unsure || status === 404 || status === 409) load();   // show what is on record now
      return false;
    } finally {
      if (n === writeNo.current) { gate.current = false; if (current()) setBusy(null); }
    }
  };

  if (locked) return <div role="status" data-testid="service-plan-locked">Sign in again to see this service plan.</div>;
  const back = <Link to={pagePath(side)} className="underline text-sm text-equine-inkMuted inline-flex items-center min-h-[44px]" data-testid="service-plan-back-list">All Service Plans</Link>;
  if (!plan) {
    return (
      <div className="max-w-4xl mx-auto pb-20 lg:pb-8" data-testid="service-plan">
        <PageHeader eyebrow="Service Plans" title="Service Plan" />
        {failed === "signedOut" ? <SignInAgain testid="service-plan" />
          : failed === "refused" ? <ReadProblem kind="refused" what="This service plan's details" testid="service-plan" />
          : failed ? <ReadProblem kind="failed" what="This service plan" testid="service-plan" onRetry={load} retrying={pending} />
          : <div role="status" className="text-equine-inkMuted text-sm py-2" data-testid="service-plan-loading">Loading…</div>}
        {back}
      </div>
    );
  }

  const s = plan.status || {};
  const today = s.on;
  const ended = s.state === "ended";
  const key = stateKey(plan);
  const [tone, label] = STATE[key];
  const version = shownVersion(plan);
  const ruling = governing(plan);
  const agreed = latestAccepted(plan);
  const end = standingEnd(plan);
  const pausing = pendingPause(plan);
  const underlying = s.state === "paused" ? s.underlying_state : s.state;
  const nextAgreed = accepted(plan).filter((v) => v.effective_from > today && v.number !== ruling?.number);
  const upcomingPauses = (plan.pauses || []).filter((p) => p.status === "accepted" && p.starts_on > today);
  const continuing = underlying === "continuing";
  const canPropose = !ended && agreed && !proposal && !end;
  const canPause = !ended && agreed && !pausing;
  const canEnd = !ended && ruling?.ends_on && !end;
  const endingSoon = !ended && ["ending_soon", "continuation_scheduled"].includes(underlying);
  const busyAny = Boolean(busy);

  const startChange = (mode) => {
    const base = agreed;
    const effectiveEnd = s.ends_on || base?.ends_on || "";
    if (mode === "change") {
      setTerms(termsForm(base, { effective_from: today, ends_on: effectiveEnd }));
    } else {
      // A renewal starts the day after the term ends (or today, if that has passed) and runs as long as this term did.
      const from = effectiveEnd && plusDays(effectiveEnd, 1) > today ? plusDays(effectiveEnd, 1) : today;
      const length = base?.effective_from && base?.ends_on ? daysBetween(base.effective_from, base.ends_on) : 365;
      setTerms(termsForm(base, { effective_from: from, ends_on: plusDays(from, length) }));
    }
    setSupersede(false); setError(null); setNotice(null); setOpen(mode);
  };
  const startPause = () => {
    // A pause applies to a plan in force on its start date: one agreed but not started yet starts no earlier than it.
    const from = agreed?.effective_from > today ? agreed.effective_from : today;
    setPause({ ...EMPTY_PAUSE, starts_on: from, expected_return_on: plusDays(from, 14) });
    setError(null); setNotice(null); setOpen("pause");
  };

  const sendChange = async (event) => {
    event.preventDefault();
    const why = termsProblem(terms) || (needsSupersede(terms.effective_from) && !supersede ? "Tick the box to replace the agreed change that hasn't started, or choose an earlier date." : null);
    if (why) { setError(why); return; }
    const body = termsBody(terms);
    await write("propose", "/versions", { ...body, terms: { ...body.terms, category: agreed.terms.category }, supersede },
      "Proposed. Nothing changes until the other side accepts it.");
  };
  const needsSupersede = (from) => nextAgreed.some((v) => v.effective_from >= from);
  const sendPause = async (event) => {
    event.preventDefault();
    const why = pauseProblem(pause, today, plan);
    if (why) { setError(why); return; }
    await write("pause", "/pauses", pauseBody(pause, Boolean(ruling?.ends_on) && !end), "Pause proposed. Nothing changes until the other side accepts it.");
  };
  const sendReturn = async (event) => {
    event.preventDefault();
    if (!review.trim()) { setError("Say what was checked before services resume."); return; }
    if (await write("return", `/pauses/${encodeURIComponent(s.pause.id)}/return`, { review: review.trim() }, "Return recorded. The plan has resumed.")) setReview("");
  };

  const proposalExpired = proposal && proposal.effective_from < today;
  const proposalMine = proposal && proposal.proposed_side === side;
  const isOffer = proposal && !agreed;
  const compared = comparison && comparison.key === compareKey && comparison.data;
  const pauseExpired = pausing && pausing.starts_on < today;
  const pauseMine = pausing && pausing.proposed_side === side;

  return (
    <div className="max-w-4xl mx-auto pb-20 lg:pb-8 space-y-6" data-testid="service-plan">
      <PageHeader
        eyebrow={[plan.horse_name || "A horse", side === "owner" ? plan.provider_name : null].filter(Boolean).join(" · ")}
        title="Service Plan"
        subtitle={version?.terms?.service}
      />
      <div className="flex items-center gap-3 flex-wrap">
        <StatusPill tone={tone} data-testid="service-plan-state">{label}</StatusPill>
        <p className="text-sm text-equine-ink" data-testid="service-plan-state-words">{stateSentence(plan, side)}</p>
      </div>
      {failed === "failed" && <ReadProblem kind="failed" stale what="This service plan" testid="service-plan" onRetry={load} retrying={pending} />}
      {notice && <p role="status" className="text-sm text-equine-ink" data-testid="service-plan-notice">{notice}</p>}
      {error && !open && <p role="alert" className="text-sm text-equine-clay" data-testid="service-plan-error">{error}</p>}

      {proposal && (
        <Card hover={false} data-testid="service-plan-proposal">
          <h2 className="font-display text-xl text-equine-ink">{isOffer ? "Offered Plan" : "Proposed Change"}</h2>
          <p className="text-sm text-equine-inkMuted mt-1">
            {capital(isOffer ? `${who(proposal.proposed_side)} offered this` : `${who(proposal.proposed_side)} proposed this`)} on {day(String(proposal.proposed_at || "").slice(0, 10))}. It takes effect on {day(proposal.effective_from)}.
          </p>
          <div className="mt-4">
            {comparison?.key === compareKey && comparison.failed
              ? (comparison.failed === "signedOut" ? <SignInAgain testid="service-plan-compare" />
                : <ReadProblem kind={comparison.failed === "refused" ? "refused" : "failed"} what="The comparison" testid="service-plan-compare" onRetry={loadCompare} />)
              : <Comparison comparison={comparison?.key === compareKey ? comparison : null} version={proposal} />}
          </div>
          {proposalExpired && (
            <p className="text-sm text-equine-clay mt-3" data-testid="service-plan-proposal-expired">
              Its start date passed before it was decided, so it can't be accepted. {proposalMine ? "Withdraw it and propose it again with a new date." : "Decline it, or ask for it again with a new date."}
            </p>
          )}
          {!ended && (
            <div className="flex gap-3 flex-wrap mt-4">
              {proposalMine ? (
                <>
                  <p className="text-sm text-equine-inkMuted w-full">Waiting for {who(side === "provider" ? "owner" : "provider")} to decide.</p>
                  <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} data-testid="service-plan-withdraw"
                    onClick={() => write("withdraw", `/versions/${proposal.number}/withdraw`, {},
                      isOffer ? "Withdrawn. This plan won't start." : "Withdrawn. The agreed terms stay as they are.")}>
                    {busy === "withdraw" ? "Withdrawing…" : "Withdraw"}
                  </button>
                </>
              ) : (
                <>
                  {!proposalExpired && (
                    <button type="button" className="btn-primary min-h-[44px]" disabled={busyAny || !compared || compared.terms_hash !== proposal.terms_hash}
                      data-testid="service-plan-accept"
                      onClick={() => write("accept", `/versions/${proposal.number}/decision`, { accept: true, terms_hash: compared.terms_hash },
                        `Accepted. These terms take effect on ${day(proposal.effective_from)}.`)}>
                      {busy === "accept" ? "Accepting…" : isOffer ? "Accept Plan" : "Accept Change"}
                    </button>
                  )}
                  <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} data-testid="service-plan-decline"
                    onClick={() => write("decline", `/versions/${proposal.number}/decision`, { accept: false },
                      isOffer ? "Declined. This plan won't start." : "Declined. The agreed terms stay as they are.")}>
                    {busy === "decline" ? "Declining…" : "Decline"}
                  </button>
                </>
              )}
            </div>
          )}
        </Card>
      )}

      {pausing && (
        <Card hover={false} data-testid="service-plan-pause-proposal">
          <h2 className="font-display text-xl text-equine-ink">Proposed Pause</h2>
          <p className="text-sm text-equine-inkMuted mt-1 mb-3">{capital(who(pausing.proposed_side))} proposed this pause. It has no effect until it is accepted.</p>
          <PauseWords pause={pausing} />
          {pauseExpired && <p className="text-sm text-equine-clay mt-3">Its start date passed before it was decided, so it can't be accepted.</p>}
          {!ended && (
            <div className="flex gap-3 flex-wrap mt-4">
              {pauseMine ? (
                <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} data-testid="service-plan-pause-withdraw"
                  onClick={() => write("pause_withdraw", `/pauses/${encodeURIComponent(pausing.id)}/withdraw`, {}, "Pause withdrawn.")}>
                  {busy === "pause_withdraw" ? "Withdrawing…" : "Withdraw Pause"}
                </button>
              ) : (
                <>
                  {!pauseExpired && (
                    <button type="button" className="btn-primary min-h-[44px]" disabled={busyAny} data-testid="service-plan-pause-accept"
                      onClick={() => write("pause_accept", `/pauses/${encodeURIComponent(pausing.id)}/decision`, { accept: true, effects_hash: pausing.effects_hash }, "Pause accepted.")}>
                      {busy === "pause_accept" ? "Accepting…" : "Accept Pause"}
                    </button>
                  )}
                  <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} data-testid="service-plan-pause-decline"
                    onClick={() => write("pause_decline", `/pauses/${encodeURIComponent(pausing.id)}/decision`, { accept: false }, "Pause declined.")}>
                    {busy === "pause_decline" ? "Declining…" : "Decline Pause"}
                  </button>
                </>
              )}
            </div>
          )}
        </Card>
      )}

      {s.pause && !ended && (
        <Card hover={false} data-testid="service-plan-current-pause">
          <h2 className="font-display text-xl text-equine-ink">Paused</h2>
          <div className="mt-3"><PauseWords pause={s.pause} /></div>
          <p className="text-sm text-equine-inkMuted mt-3">
            {s.pause.return_due ? "The expected return date has come. " : ""}Nothing resumes on its own: either side records the return on the day services resume.
          </p>
          {today > s.pause.starts_on && (open === "return" ? (
            <form onSubmit={sendReturn} className="space-y-3 mt-4" noValidate>
              <label htmlFor="plan-return-review" className="block text-sm text-equine-ink">What was checked before services resume</label>
              <textarea id="plan-return-review" className="input w-full min-h-[88px]" maxLength={2000} value={review}
                onChange={(e) => setReview(e.target.value)} data-testid="service-plan-return-review" />
              {error && <p role="alert" className="text-sm text-equine-clay" data-testid="service-plan-error">{error}</p>}
              <div className="flex gap-3 flex-wrap">
                <button type="submit" className="btn-primary min-h-[44px]" disabled={busyAny} data-testid="service-plan-return-send">{busy === "return" ? "Recording…" : "Record Return"}</button>
                <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setOpen(null)}>Cancel</button>
              </div>
            </form>
          ) : (
            <button type="button" className="btn-secondary min-h-[44px] mt-4" disabled={busyAny || Boolean(open)} data-testid="service-plan-return"
              onClick={() => { setReview(""); setError(null); setNotice(null); setOpen("return"); }}>Record Return</button>
          ))}
        </Card>
      )}

      {endingSoon && (
        <Card hover={false} data-testid="service-plan-ending-soon">
          <h2 className="font-display text-xl text-equine-ink">{underlying === "ending_soon" ? "Ending Soon" : "Continues Monthly"}</h2>
          <p className="text-sm text-equine-ink mt-2">
            {underlying === "ending_soon"
              ? (end ? `This plan ends on ${day(s.ends_on)}, as ${who(end.side)} chose.` : `The term ends on ${day(s.ends_on)}. Renew it, with or without changes, or let it end on that date.`)
              : `The term ends on ${day(s.ends_on)}, then the plan continues month to month at ${continuationWords(ruling?.continuation_terms)}, as agreed. Either side can still end it on the agreed date.`}
          </p>
          {!open && (
            <div className="flex gap-3 flex-wrap mt-4">
              {underlying === "ending_soon" && canPropose && (
                <>
                  <button type="button" className="btn-primary min-h-[44px]" disabled={busyAny} onClick={() => startChange("renew_same")} data-testid="service-plan-renew-same">Renew Unchanged</button>
                  <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} onClick={() => startChange("renew")} data-testid="service-plan-renew">Renew With Changes</button>
                </>
              )}
              {canEnd && <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} onClick={() => { setError(null); setNotice(null); setOpen("end"); }} data-testid="service-plan-end">End as Agreed</button>}
            </div>
          )}
        </Card>
      )}

      {open === "end" && (
        <Card hover={false} data-testid="service-plan-end-confirm">
          <h2 className="font-display text-xl text-equine-ink">End as Agreed</h2>
          <p className="text-sm text-equine-ink mt-2">
            {continuing
              ? `It ends at the end of a monthly period, after the ${ruling?.continuation_terms?.notice_days ?? 0} days' notice the month-to-month terms give. The date is set when you confirm.`
              : `It ends on ${day(s.ends_on)}${ruling?.continuation === "month_to_month" ? ", and the month-to-month continuation won't start" : ""}. Ending on the agreed date is not ending early.`}
          </p>
          <div className="mt-2">{error && <p role="alert" className="text-sm text-equine-clay" data-testid="service-plan-error">{error}</p>}</div>
          <div className="flex gap-3 flex-wrap mt-4">
            <button type="button" className="btn-primary min-h-[44px]" disabled={busyAny} data-testid="service-plan-end-send"
              onClick={() => write("end", "/end", {}, (data) => {
                const decision = (data.end_decisions || []).filter((d) => d.status !== "withdrawn").slice(-1)[0];
                return `This plan now ends on ${day(decision?.ends_on || data.status?.ends_on)}.`;
              })}>
              {busy === "end" ? "Ending…" : "End as Agreed"}
            </button>
            <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setOpen(null)} data-testid="service-plan-end-keep">Keep Plan</button>
          </div>
        </Card>
      )}

      {["change", "renew", "renew_same"].includes(open) && terms && (
        <Card hover={false} data-testid="service-plan-change-form">
          <h2 className="font-display text-xl text-equine-ink">{{ change: "Propose a Change", renew: "Renew With Changes", renew_same: "Renew Unchanged" }[open]}</h2>
          <p className="text-sm text-equine-inkMuted mt-1 mb-4">
            The agreed terms stay in force until the other side accepts this, and from then only from the date it starts.
          </p>
          <form onSubmit={sendChange} className="space-y-4" noValidate>
            <PlanTermsFields form={terms} setForm={setTerms} idPrefix="change" minDate={today} lockCategory lockTerms={open === "renew_same"}
              lockPrice={continuing ? "While the plan continues month to month, change the month-to-month price instead." : null} />
            {nextAgreed.length > 0 && needsSupersede(terms.effective_from) && (
              <label className="flex items-start gap-3 min-h-[44px]">
                <input type="checkbox" className="mt-1" checked={supersede} onChange={(e) => setSupersede(e.target.checked)} data-testid="service-plan-supersede" />
                <span className="text-sm text-equine-ink">Replace the agreed change starting {day(nextAgreed[0].effective_from)}, which hasn't taken effect yet.</span>
              </label>
            )}
            {error && <p role="alert" className="text-sm text-equine-clay" data-testid="service-plan-error">{error}</p>}
            <div className="flex gap-3 flex-wrap">
              <button type="submit" className="btn-primary min-h-[44px]" disabled={busyAny} data-testid="service-plan-change-send">{busy === "propose" ? "Sending…" : "Send Proposal"}</button>
              <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setOpen(null)}>Cancel</button>
            </div>
          </form>
        </Card>
      )}

      {open === "pause" && (
        <Card hover={false} data-testid="service-plan-pause-form">
          <h2 className="font-display text-xl text-equine-ink">Propose a Pause</h2>
          <p className="text-sm text-equine-inkMuted mt-1 mb-4">A pause says what happens to charges and visits. It does nothing until the other side accepts it, and nothing resumes until a return is recorded.</p>
          <form onSubmit={sendPause} className="space-y-4" noValidate>
            <PlanPauseForm form={pause} setForm={setPause} minDate={today} canMoveEnd={Boolean(ruling?.ends_on) && !end} />
            {error && <p role="alert" className="text-sm text-equine-clay" data-testid="service-plan-error">{error}</p>}
            <div className="flex gap-3 flex-wrap">
              <button type="submit" className="btn-primary min-h-[44px]" disabled={busyAny} data-testid="service-plan-pause-send">{busy === "pause" ? "Sending…" : "Send Proposal"}</button>
              <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setOpen(null)}>Cancel</button>
            </div>
          </form>
        </Card>
      )}

      {!ended && !open && (canPropose || canPause || (canEnd && !endingSoon)) && (
        <div className="flex gap-3 flex-wrap" data-testid="service-plan-actions">
          {canPropose && <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} onClick={() => startChange("change")} data-testid="service-plan-propose">Propose Change</button>}
          {canPause && <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} onClick={startPause} data-testid="service-plan-propose-pause">Propose Pause</button>}
          {canEnd && !endingSoon && <button type="button" className="btn-secondary min-h-[44px]" disabled={busyAny} onClick={() => { setError(null); setNotice(null); setOpen("end"); }} data-testid="service-plan-end">End as Agreed</button>}
        </div>
      )}

      {(ruling || agreed) && (
        <Card hover={false} data-testid="service-plan-agreed">
          <h2 className="font-display text-xl text-equine-ink mb-3">Agreed Terms</h2>
          <TermsList version={ruling || agreed} testid="service-plan-agreed-terms" />
          {nextAgreed.map((v) => (
            <div key={v.number} className="mt-4 pt-4 border-t border-equine-inkMuted/15" data-testid={`service-plan-next-${v.number}`}>
              <p className="text-sm text-equine-ink mb-2">Agreed to start on {day(v.effective_from)}:</p>
              <TermsList version={v} />
            </div>
          ))}
          {upcomingPauses.map((p) => (
            <div key={p.id} className="mt-4 pt-4 border-t border-equine-inkMuted/15" data-testid={`service-plan-upcoming-pause-${p.id}`}>
              <p className="text-sm text-equine-ink mb-2">Agreed pause:</p>
              <PauseWords pause={p} />
            </div>
          ))}
        </Card>
      )}

      <Card hover={false} data-testid="service-plan-history">
        <h2 className="font-display text-xl text-equine-ink mb-3">Plan History</h2>
        <ul className="space-y-2 text-sm">
          {[...(plan.versions || [])].reverse().map((v) => (
            <li key={`v${v.number}`} data-testid={`service-plan-history-version-${v.number}`}>
              <span className="text-equine-ink">Version {v.number}: {VERSION_STATUS[v.status] || v.status}.</span>{" "}
              <span className="text-equine-inkMuted">Proposed by {who(v.proposed_side)}{v.decided_side && v.status !== "proposed" ? `; ${v.status} by ${who(v.decided_side)}` : ""}. From {day(v.effective_from)}, {priceLine(v.terms)}.</span>
            </li>
          ))}
          {[...(plan.pauses || [])].reverse().map((p) => (
            <li key={p.id}>
              <span className="text-equine-ink">Pause from {day(p.starts_on)}: {PAUSE_STATUS[p.status] || p.status}.</span>{" "}
              <span className="text-equine-inkMuted">Proposed by {who(p.proposed_side)}.{p.return_review ? ` Return recorded on ${day(p.returned_on)} by ${who(p.return_review.side)}: ${p.return_review.note}` : ""}</span>
            </li>
          ))}
          {(plan.end_decisions || []).map((d) => (
            <li key={d.id}>
              <span className="text-equine-ink">End on {day(d.ends_on)}{d.status === "withdrawn" ? " (withdrawn)" : ""}.</span>{" "}
              <span className="text-equine-inkMuted">Chosen by {who(d.side)}.</span>
            </li>
          ))}
        </ul>
      </Card>
      {back}
    </div>
  );
}
