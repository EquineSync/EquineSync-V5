import React, { useEffect, useState } from "react";
import { api, fmtTime } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Pill, Check, CheckCircle2, AlertTriangle, Clock } from "lucide-react";
import { useEngineTasksToday, horseLabel } from "../lib/engineTasks";
import HeldInstructionsCheck from "../components/HeldInstructionsCheck";
import { InstructionReviewNotices } from "../components/InstructionReviewNotice";
import { amountMatcher, localNow, plannedAmount, useDoseOutcomes, withZone } from "../lib/doseOutcomes";
import { readFailure } from "../lib/readFailure";
import SignInAgain from "../components/SignInAgain";

const capitalised = (word) => word.charAt(0).toUpperCase() + word.slice(1);
// The queue's states in words, as Today's badges say them (components/today/SyncBadges.jsx). Held and failed records
// are not on the server.
const SYNC_WORDS = { queued: "Queued", syncing: "Syncing", failed: "Sync failed", held: "Held for review" };
const NOT_APPLIED = ["failed", "held"];
const earlierDay = (iso) => {
  const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  return new Date(iso) < midnight;
};

// FF-10-R003 / C58, where the server says CARE_DOSE_OUTCOMES_ENABLED is on: what happened, the amount actually given
// (offered from the plan for the person to confirm), when, and why where the word needs it. Checked here by the
// server's own rule before it is queued, because a queued dose reaches the server later.
const DoseRecordForm = ({ task, rules, onComplete, onSkip, onClose }) => {
  const payload = task.payload || {};
  const [outcome, setOutcome] = useState("done");
  const [amount, setAmount] = useState(plannedAmount(payload));
  const [given, setGiven] = useState(localNow());
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [unsaved, setUnsaved] = useState(false);
  const rule = rules.outcomes.find((r) => r.outcome === outcome) || {};
  const matcher = amountMatcher(rules.amount_pattern);
  const when = withZone(given);
  const ahead = when && new Date(when).getTime() > Date.now() + (rules.clock_skew_seconds || 0) * 1000;
  const problem = !when ? "Enter the time it was given."
    : ahead ? "The time given can't be in the future."
    : rule.amount && !matcher.test(amount || "") ? "Enter the amount actually given, as a number with a unit (for example 2 g)."
    : rule.reason && !reason.trim() ? "Say why."
    : null;
  const save = async (event) => {
    event.preventDefault();
    if (busy || problem) return;
    setBusy(true);
    try {
      const why = rule.reason ? reason.trim() : "";   // a reason typed for another word is not sent
      const saved = ["skipped", "refused"].includes(outcome)
        ? await onSkip(task, { refused: outcome === "refused", reason: why, completed_at: when })
        : await onComplete(task, { outcome, completed_at: when, notes: why || undefined,
            payload_actual: { amount: amount.trim(), ...(why ? { reason: why } : {}) } });
      if (saved) onClose({ word: rule.word, outcome });
      else setUnsaved(true);
    } finally { setBusy(false); }
  };
  return (
    <form onSubmit={save} className="mt-2 space-y-2" data-testid={`med-record-form-${task.id}`}>
      <fieldset className="flex flex-wrap gap-1.5">
        <legend className="sr-only">What happened</legend>
        {rules.outcomes.map((r) => (
          <label key={r.outcome} className={`px-2.5 py-1 rounded-lg border text-[12px] cursor-pointer min-h-11 inline-flex items-center focus-within:ring-2 focus-within:ring-equine-lilac ${
            outcome === r.outcome ? "border-equine-navy bg-equine-navy text-white" : "border-equine-hairline text-equine-ink"}`}>
            <input type="radio" name={`outcome-${task.id}`} value={r.outcome} className="sr-only"
              checked={outcome === r.outcome} onChange={() => setOutcome(r.outcome)} />
            {capitalised(r.word)}
          </label>
        ))}
      </fieldset>
      {rule.amount && (
        <label className="block text-[12px] text-equine-ink">Amount actually given
          <input value={amount} maxLength={40} disabled={busy} onChange={(e) => setAmount(e.target.value)}
            className="mt-1 w-full bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
        </label>
      )}
      <label className="block text-[12px] text-equine-ink">Time given
        <input type="datetime-local" value={given} disabled={busy} onChange={(e) => setGiven(e.target.value)}
          className="mt-1 w-full bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
      </label>
      {rule.reason && (
        <label className="block text-[12px] text-equine-ink">Why
          <input value={reason} maxLength={500} disabled={busy} onChange={(e) => setReason(e.target.value)}
            className="mt-1 w-full bg-white border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink" />
        </label>
      )}
      {outcome === "issue" && (
        <p className="text-[12px] text-equine-inkMuted">Barn management, the owner and a vet with access to this horse are told in the app.</p>
      )}
      {problem && <p role="status" className="text-[12px] text-equine-clay">{problem}</p>}
      {unsaved && !problem && (
        <p role="alert" className="text-[12px] text-equine-clay">
          This dose was not saved. Check any message shown and the status beside the dose before trying again.
        </p>
      )}
      <div className="flex gap-2">
        <button className="btn-primary text-[12px] !py-1.5 !px-3 min-h-11 disabled:opacity-50" disabled={busy || Boolean(problem)}>Save dose</button>
        <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3 min-h-11" disabled={busy} onClick={() => onClose()}>Cancel</button>
      </div>
    </form>
  );
};

const DoseRow = ({ task, horses, onComplete, onSkip, syncState, reviews, rules, confirmOff }) => {
  // The old buttons show only where the switch was said to be off: ask again before recording without an amount.
  const whenOff = (record) => async () => { if (await confirmOff()) record(); };
  const [recording, setRecording] = useState(false);
  // The word this person just saved, until the list's own word (dose_word, from the server) arrives.
  const [recorded, setRecorded] = useState(null);
  const done = task.status === "completed" || task.status === "skipped";
  const payload = task.payload || {};
  const detail = [payload.med_name, payload.dose && `${payload.dose} ${payload.unit || ""}`, payload.route]
    .filter(Boolean).join(" · ");
  const refusedBefore = task.status === "skipped";

  return (
    <div data-testid={`med-dose-row-${task.id}`} className={`flex ${recording ? "items-start" : "items-center"} gap-3 py-3 hairline`}>
      <div className="font-display text-xl text-equine-navy w-20 flex-shrink-0">
        <span className="inline-flex items-center gap-1.5">
          <Clock className="w-3 h-3 text-equine-inkMuted" /> {fmtTime(task.scheduled_at)}
        </span>
        {earlierDay(task.scheduled_at) && (
          <span className="block text-[11px] text-equine-clay" data-testid={`med-earlier-${task.id}`}>
            {new Date(task.scheduled_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
          </span>
        )}
      </div>
      <div className="flex-1 min-w-0">
        <div className="text-[14px] text-equine-ink truncate">{horseLabel(task, horses)} — {payload.med_name || task.title}</div>
        <div className="text-[12px] text-equine-inkMuted truncate">{detail}</div>
        {!done && ((recorded?.outcome === "partial" && !NOT_APPLIED.includes(syncState)) || task.status === "in_progress") && (
          <div className="text-[11px] text-equine-clay mt-0.5" data-testid={`med-partly-${task.id}`}>
            Part of this dose has been recorded. Check what was given before recording the rest.
          </div>
        )}
        {!done && <InstructionReviewNotices task={task} horses={horses} reviews={reviews} />}
        {!done && rules && recording && (
          <DoseRecordForm task={task} rules={rules} onComplete={onComplete} onSkip={onSkip}
            onClose={(saved) => { setRecording(false); if (saved) setRecorded(saved); }} />
        )}
        {task.priority === "critical" && (
          <div className="text-[11px] text-equine-clay inline-flex items-center gap-1 mt-0.5">
            <AlertTriangle className="w-3 h-3" /> Critical
          </div>
        )}
      </div>
      {syncState && (
        <span className="inline-flex items-center gap-1 text-[11px] text-equine-inkMuted" data-testid={`med-sync-${task.id}`}>
          <span aria-hidden="true" className={`w-1.5 h-1.5 rounded-full ${
            NOT_APPLIED.includes(syncState) ? "bg-equine-clay" : "bg-equine-lavender animate-pulse"
          }`} />
          {SYNC_WORDS[syncState] || "Not yet saved"}
        </span>
      )}
      {done ? (
        <StatusPill tone={task.dose_word ? (task.dose_word === "administered" ? "success" : "warning")
          : recorded ? (recorded.outcome === "done" ? "success" : "warning")
          : refusedBefore ? "warning" : "success"} dot>
          {task.dose_word || recorded?.word || (refusedBefore ? "skipped" : "given")}
        </StatusPill>
      ) : rules ? (
        !recording && (
          <button
            data-testid={`med-record-${task.id}`}
            onClick={() => setRecording(true)}
            className="inline-flex items-center gap-1 px-3 py-1.5 min-h-11 rounded-lg bg-equine-navy text-white text-[12px] hover:bg-equine-navyLift active:scale-95 transition-all"
          >
            Record
          </button>
        )
      ) : (
        <div className="flex items-center gap-1.5">
          <button
            onClick={whenOff(() => onSkip(task, { refused: true, reason: "Horse refused" }))}
            data-testid={`med-refuse-${task.id}`}
            className="hidden sm:inline-flex items-center justify-center px-2.5 py-1 rounded-lg text-equine-clay text-[11px] hover:bg-equine-clay/10 transition-colors"
            title="Horse refused"
          >
            Refused
          </button>
          <button
            data-testid={`med-give-${task.id}`}
            onClick={whenOff(() => onComplete(task))}
            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-equine-navy text-white text-[12px] hover:bg-equine-navyLift active:scale-95 transition-all"
          >
            <Check className="w-3.5 h-3.5" strokeWidth={2.5} /> Given
          </button>
        </div>
      )}
    </div>
  );
};

export default function Medications() {
  const { tasks, horses, loading, complete, skip, syncStateForTask, instructionReviews, instructionReviewCheck, earlierError, readError } =
    useEngineTasksToday(["medication"], { withEarlierOpen: true });
  const { rules, confirmOff } = useDoseOutcomes();
  const [activeTemplates, setActiveTemplates] = useState(undefined);
  const [templatesFailed, setTemplatesFailed] = useState(false);
  const [templatesAttempt, setTemplatesAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    setTemplatesFailed(false);
    api
      .get("/task-templates?category=medication&active=true")
      .then((r) => { if (live) setActiveTemplates(r.data.items || []); })
      // FF-10-R009: a failed read says so; it is never "No active medication templates."
      // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 is "signedOut", the sign-in has ended. The card then says
      // to sign in again in place of its rows, with no "could not be loaded" and no Try again.
      .catch((err) => { if (live) setTemplatesFailed(readFailure(err)); });
    return () => { live = false; };
  }, [templatesAttempt]);

  const due = tasks.filter((t) => t.status !== "completed" && t.status !== "skipped").length;

  return (
    <div data-testid="medications-page">
      <PageHeader
        eyebrow="Treatment"
        title="Medications"
        subtitle="Today's doses and active prescriptions, all flowing through the unified care engine."
        action={
          <StatusPill tone={due || (readError && tasks.length === 0) ? "warning" : "success"}>
            {due ? `${due} due` : readError && tasks.length === 0 ? "Not loaded" : "All clear"}
          </StatusPill>
        }
      />
      <HeldInstructionsCheck reviews={instructionReviewCheck} />

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card data-testid="med-today-card">
          <h2 className="font-display text-2xl mb-4 text-equine-ink">Today's doses</h2>
          {earlierError && (
            <div role="status" className="text-[12px] text-equine-clay mb-2" data-testid="med-earlier-error">
              Doses still open from earlier days could not be loaded. Check Today before assuming none are due.
            </div>
          )}
          {loading && tasks.length === 0 ? (
            <div className="text-equine-inkMuted text-[13px] py-6 text-center">Loading…</div>
          ) : readError && tasks.length === 0 ? (
            <div role="alert" className="text-equine-clay text-[13px] py-6 text-center" data-testid="med-read-error">
              Today's doses could not be loaded. Check your connection before assuming none are due.
            </div>
          ) : tasks.length === 0 ? (
            <div className="text-equine-inkMuted text-[13px] py-6 text-center">No doses scheduled today.</div>
          ) : (
            tasks.map((t) => (
              <DoseRow
                key={t.id}
                task={t}
                horses={horses}
                onComplete={complete}
                onSkip={skip}
                syncState={syncStateForTask(t.id)}
                reviews={instructionReviews}
                rules={rules}
                confirmOff={confirmOff}
              />
            ))
          )}
        </Card>

        <Card data-testid="med-prescriptions-card">
          <h2 className="font-display text-2xl mb-4 text-equine-ink">Active prescriptions</h2>
          {templatesFailed === "refused" ? (
            <div role="status" className="text-equine-inkMuted text-[13px] py-4" data-testid="med-prescriptions-refused">
              Active prescriptions aren't available to you.
            </div>
          ) : templatesFailed === "signedOut" ? (
            <SignInAgain testid="med-prescriptions" />
          ) : templatesFailed ? (
            <div role="alert" className="text-equine-clay text-[13px] py-4 flex items-center gap-3 flex-wrap" data-testid="med-prescriptions-failed">
              Active prescriptions could not be loaded. Check your connection before assuming there are none.
              <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setTemplatesAttempt((n) => n + 1)}>Try again</button>
            </div>
          ) : activeTemplates === undefined ? (
            <div role="status" className="text-equine-inkMuted text-[13px] py-6 text-center">Loading…</div>
          ) : activeTemplates.length === 0 ? (
            <div className="text-equine-inkMuted text-[13px] py-6 text-center">No active medication templates.</div>
          ) : (
            activeTemplates.map((m) => {
              const p = m.payload_defaults || {};
              const horseNames = (m.linked_horse_ids || [])
                .map((id) => horses[id]?.name)
                .filter(Boolean);
              return (
                <div key={m.id} className="py-3 hairline">
                  <div className="flex justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-equine-ink truncate">
                        {horseNames.join(", ") || "All horses"} · {p.med_name || m.title}
                      </div>
                      <div className="text-[12.5px] text-equine-inkMuted truncate">
                        {[p.dose && `${p.dose} ${p.unit || ""}`, p.route].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    <div className="text-[12px] text-equine-inkMuted whitespace-nowrap">
                      {m.rrule ? m.rrule.replace(/^.*?FREQ=([A-Z]+).*$/, "$1").toLowerCase() : "one-off"}
                    </div>
                  </div>
                  {m.description && (
                    <div className="text-[12px] text-equine-clay mt-1 flex items-center gap-1.5">
                      <AlertTriangle className="w-3 h-3" /> {m.description}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </Card>
      </div>
    </div>
  );
}
