// FF-29-R004 / FF-29-R011 (B30): barn management sees what each channel did with its barn's recent task notices.
// GET /notifications/deliveries (core/delivery_ledger_view.barn_ledger): 404 while COMMS_FEATURES omits
// dispatch_ledger and 403 without barn:manage, so the card shows nothing until it has answered once. Counts only: no
// one is named, and an event reads in the generic words (its category and horses), never the task's own title.
// "Accepted" is the email service taking the email (notifications._email_outcome reads the mailer's answer); nothing
// records that it reached an inbox, so nothing says delivered. The next steps are the ones barn management can take
// today; there is no resend.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Send } from "lucide-react";
import { api, activeBarn, fmtDateTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card, StatusPill } from "./Primitives";

const ROUTE = "/notifications/deliveries";
const PAGE = 25;
const MOST = 100;   // core/delivery_ledger_view.LIMIT_MAX

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

// task_engine's task events, in words.
export const EVENT_WORDS = {
  "task.created": "Added", "task.completed": "Done", "task.skipped": "Skipped", "task.partial_recorded": "Partly done",
  "task.voided": "Completion voided", "task.outcome_corrected": "Outcome corrected", "task.reassigned": "Reassigned",
  "task.reassignment_carried": "Reassignment carried over", "task.duplicate_recorded": "Duplicate completion recorded",
};

const ANOTHER_WAY = "If it matters, tell them another way.";
const NOT_AGAIN = `Not tried again automatically. ${ANOTHER_WAY}`;

// notifications.dispatch_claimed / _dispatch_event: where the dispatch stands. Done or stopped is final.
const FINISHED = new Set(["done", "stopped"]);
const DISPATCH = {
  done: () => null,
  stopped: (d) => ["critical", "Stopped",
    `${plural(d.attempts || 0, "try", "tries")} ended in an error. Nothing more is tried automatically. ${ANOTHER_WAY}`],
  retrying: (d) => ["warning", "Trying again", `${d.attempts || 0} of ${d.max_attempts} tries ended in an error. The next pass tries again.`],
  waiting_quiet_hours: (d) => ["info", "Waiting for quiet hours", `Email waits for quiet hours to end, at ${fmtDateTime(d.until)}.`],
  waiting: () => ["info", "Not sent yet", "Waiting for the next pass."],
};

// notifications.EMAIL_* states, in the order they are listed, each with its next step, which can depend on whether the
// event is finished. A failed or not-set-up email is claimed again by a later pass of the event
// (notifications._ledgered_email): the next one, unless that pass defers it for quiet hours, the barn's quiet hours
// hold the whole pass, or a pass stops on an error first. Once the event is finished there is none.
const untilFinished = (finished) => (finished ? NOT_AGAIN : "Tried again by a later pass of the event, if they still get this email.");
const EMAIL_STATES = [
  ["accepted", "success", "Accepted by the email service"],
  ["outcome_unknown", "warning", "Outcome not known", () => "Not sent again automatically. Check with the person before sending it again."],
  ["failed", "critical", "Not sent: the email service refused it or an error stopped it", untilFinished],
  // No key set up (the mailer only logs it), or a pass run without a mailer (the platform's manual drain where
  // DISABLE_NOTIFICATIONS is set).
  ["not_configured", "neutral", "Not sent: email sending wasn't available when this was handled", untilFinished],
  ["sending", "info", "Being sent"],
  ["deferred", "info", "Waiting for quiet hours"],
];
// "held" and "not_sent" are listed by why, below.
const BY_WHY = new Set(["held", "not_sent"]);

// core/minor_communication HELD_* reasons. The guardian step names who can take it (routes/student_guardians).
const guardianStep = (manager) => (manager ? "Add or verify the minor's guardian." : "A barn manager can add or verify the minor's guardian.");
const HELD = {
  held_guardian_undeliverable: (manager) => ["critical", "Held: no verified guardian can receive this", guardianStep(manager)],
  // Only set when guardians were copied (minor_communication: HELD_MINOR_RULE if copied, else undeliverable); what
  // happened to each copy is the guardian's own outcome, counted with the others.
  held_minor_rule: () => ["neutral", "Not sent to the minor (under 13 or age not known)",
    "Copies for their guardians are counted with the other outcomes here."],
  held_no_address: () => ["warning", "Not sent: no email address on the account"],
  held_duplicate_address: () => ["neutral", "Not sent twice: someone else gets email at the same address"],
  held_switched_off: () => ["neutral", "Not sent: they turned this email off"],
  guardian_contact_restriction: () => ["warning", "Not sent: a guardian contact restriction applies"],
};
const OTHER_HELD = () => ["neutral", "Not sent: held"];

// notifications: a not-sent row's closed_reason.
const NOT_SENT = {
  dispatch_failed: ["warning", "Not sent: it was waiting for quiet hours when the tries stopped", NOT_AGAIN],
  // notifications._close_stale_deferrals: email turned off, account ended, or guardian changed meanwhile.
  no_longer_a_recipient: ["neutral", "Not sent: by a later pass of the event, they no longer got this email"],
};
const OTHER_NOT_SENT = ["neutral", "Not sent"];

// Phone notifications PR 1 (core/phone_notifications): a task notice's phone pushes, one per notice and person, each
// state in words. "Accepted" is the phone notification service taking it; nothing records that it reached a phone or
// was read. A push is tried once, so a refused one is not tried again. Only shown when the event has pushes.
const PUSH_STATES = [
  ["accepted", "success", "Accepted by the phone notification service"],
  ["outcome_unknown", "warning", "Outcome not known", "Not sent again automatically. Check with the person if it matters."],
  ["failed", "critical", "Not sent: the phone notification service refused it or an error stopped it", NOT_AGAIN],
  ["not_configured", "neutral", "Not sent: phone notifications weren't set up when this was handled"],
  ["no_device", "neutral", "Not sent: no phone is signed in to get notifications"],
  ["turned_off", "neutral", "Not sent: they turned this off for their phone"],
  ["sending", "info", "Being sent"],
  ["deferred", "info", "Waiting for their quiet hours to end"],
];
// core/phone_notifications: a not-sent push's reason.
const PUSH_NOT_SENT = {
  account_not_active: ["neutral", "Not sent: the account isn't active"],
  notice_gone: ["neutral", "Not sent: the notice was removed before it went"],
};

function PushOutcomes({ event }) {
  const states = event.push?.states || {};
  const notSent = event.push?.not_sent || {};
  const known = new Set([...PUSH_STATES.map(([state]) => state), "not_sent"]);
  const other = Object.entries(states).filter(([state, count]) => !known.has(state) && count > 0);
  return (
    <>
      <div className="mt-2 text-sm text-equine-ivory">Phone:</div>
      <ul className="mt-1 space-y-1.5" data-testid={`delivery-phone-${event.id}`}>
        {PUSH_STATES.filter(([state]) => states[state] > 0).map(([state, tone, label, step]) => (
          <Outcome key={state} testid={`delivery-${event.id}-push-${state}`} tone={tone} label={label} count={states[state]} step={step} />
        ))}
        {Object.entries(notSent).filter(([, count]) => count > 0).map(([reason, count]) => {
          const [tone, label] = PUSH_NOT_SENT[reason] || OTHER_NOT_SENT;
          return <Outcome key={reason} testid={`delivery-${event.id}-push-not-sent-${reason}`} tone={tone} label={label} count={count} />;
        })}
        {other.map(([state, count]) => (
          <Outcome key={state} testid={`delivery-${event.id}-push-other-${state}`} tone="neutral" label="Another outcome" count={count} />
        ))}
      </ul>
    </>
  );
}

function Outcome({ testid, tone, label, count, step }) {
  return (
    <li className="flex flex-wrap items-center gap-2" data-testid={testid}>
      <StatusPill tone={tone}>{label}</StatusPill>
      <span className="text-sm text-equine-ivory">{plural(count, "person", "people")}</span>
      {step && <span className="text-sm text-equine-inkMuted basis-full" data-testid={`${testid}-step`}>{step}</span>}
    </li>
  );
}

function EventRow({ event, guardianManager }) {
  const dispatch = (DISPATCH[event.dispatch?.state] || DISPATCH.waiting)(event.dispatch || {});
  const states = event.email?.states || {};
  const held = event.email?.held || {};
  const notSent = event.email?.not_sent || {};
  const known = new Set([...EMAIL_STATES.map(([state]) => state), ...BY_WHY]);
  const other = Object.entries(states).filter(([state, count]) => !known.has(state) && count > 0);
  const emailCount = Object.values(states).reduce((sum, n) => sum + (n || 0), 0);
  const app = event.in_app || { created: 0, read: 0 };
  const finished = FINISHED.has(event.dispatch?.state);
  return (
    <li className="py-3 border-t border-equine-silver/10 first:border-t-0" data-testid={`delivery-event-${event.id}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="text-equine-ivory text-[15px]">{event.title || "Task"} · {EVENT_WORDS[event.event_type] || "Task notice"}</span>
        <span className="text-equine-inkMuted text-sm">{fmtDateTime(event.occurred_at)}</span>
      </div>
      {dispatch && (
        <div className="mt-2 flex flex-wrap items-center gap-2" data-testid={`delivery-dispatch-${event.id}`}>
          <StatusPill tone={dispatch[0]}>{dispatch[1]}</StatusPill>
          <span className="text-sm text-equine-inkMuted">{dispatch[2]}</span>
        </div>
      )}
      <p className="mt-2 text-sm text-equine-ivory" data-testid={`delivery-app-${event.id}`}>
        In the app: {app.created
          ? `${plural(app.created, "notice", "notices")} created${app.guardian_copies ? ` (${app.guardian_copies} of them guardians' copies)` : ""}, ${app.read} read`
          : "no notice created"}
      </p>
      {app.held > 0 && (
        <ul className="mt-1">
          <Outcome testid={`delivery-${event.id}-app-held`} tone="critical" label="Held in the app: no verified guardian can receive this"
            count={app.held} step={guardianStep(guardianManager)} />
        </ul>
      )}
      <div className="mt-2 text-sm text-equine-ivory">Email:</div>
      {emailCount === 0 ? (
        <p className="text-sm text-equine-inkMuted" data-testid={`delivery-email-none-${event.id}`}>No email recorded for this notice.</p>
      ) : (
        <ul className="mt-1 space-y-1.5" data-testid={`delivery-email-${event.id}`}>
          {EMAIL_STATES.filter(([state]) => states[state] > 0).map(([state, tone, label, step]) => (
            <Outcome key={state} testid={`delivery-${event.id}-${state}`} tone={tone} label={label} count={states[state]} step={step && step(finished)} />
          ))}
          {Object.entries(held).filter(([, count]) => count > 0).map(([reason, count]) => {
            const [tone, label, step] = (HELD[reason] || OTHER_HELD)(guardianManager);
            return <Outcome key={reason} testid={`delivery-${event.id}-held-${reason}`} tone={tone} label={label} count={count} step={step} />;
          })}
          {Object.entries(notSent).filter(([, count]) => count > 0).map(([reason, count]) => {
            const [tone, label, step] = NOT_SENT[reason] || OTHER_NOT_SENT;
            return <Outcome key={reason} testid={`delivery-${event.id}-not-sent-${reason}`} tone={tone} label={label} count={count} step={step} />;
          })}
          {other.map(([state, count]) => (
            <Outcome key={state} testid={`delivery-${event.id}-other-${state}`} tone="neutral" label="Another outcome" count={count} />
          ))}
        </ul>
      )}
      {event.push && <PushOutcomes event={event} />}
    </li>
  );
}

export default function NotificationDeliveriesCard(props) {
  const { user } = useAuth();
  // A new person, role or barn starts again from nothing.
  return <DeliveriesWorkspace key={JSON.stringify([user?.id, user?.role, activeBarn.get(), user?.barn_id])} {...props} />;
}

function DeliveriesWorkspace({ className = "" }) {
  const [data, setData] = useState(null);
  const [limit, setLimit] = useState(PAGE);
  const [stale, setStale] = useState(false);
  const [loading, setLoading] = useState(false);
  const loaded = useRef(false);
  const { capture, requestConfig } = useOperationalContext(() => { setData(null); setStale(false); loaded.current = false; });

  const load = useCallback(async (size) => {
    const current = capture();
    setLoading(true);
    try {
      const { data: answer } = await api.get(ROUTE, { ...requestConfig, params: { limit: size } });
      if (!current()) return;
      loaded.current = true;
      setData(answer && Array.isArray(answer.events) ? answer : { events: [] });
      setStale(false);
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { loaded.current = false; setData(null); return; }   // off, or not barn management
      if (loaded.current) setStale(true);   // a failed first read says nothing about the switch, so nothing shows
    } finally {
      if (current()) setLoading(false);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(limit); }, [load, limit]);

  if (!data) return null;
  const events = data.events;
  return (
    <Card className={className} data-testid="notification-deliveries-card">
      <div className="label-eyebrow">Notice outcomes</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2">
        <Send className="w-5 h-5 text-equine-lilac" aria-hidden="true" /> What each channel did
      </h3>
      <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">
        Your barn&apos;s recent task notices, with the app and email counted separately, so one never hides the other.
        People aren&apos;t named here. Accepted means the email service took the email; nothing records that it reached an inbox.
        Email goes only to the people this notice is for whose notification settings include it, read again on every pass,
        and to a minor&apos;s guardians where the rules for minors send it to them. Others aren&apos;t counted under email,
        unless an earlier pass of this notice already recorded their email.
      </p>
      {stale && (
        <p className="text-sm text-equine-clay mt-3" role="status" data-testid="notification-deliveries-stale">
          This couldn&apos;t be refreshed, so it may be out of date. <button type="button" className="underline" onClick={() => load(limit)}>Try again</button>
        </p>
      )}
      {events.length === 0 ? (
        <p className="text-[15px] text-equine-inkMuted mt-4" data-testid="notification-deliveries-empty">No task notices yet.</p>
      ) : (
        <ul className="mt-3" data-testid="notification-deliveries-list">
          {events.map((event) => <EventRow key={event.id} event={event} guardianManager={Boolean(data.guardian_manager)} />)}
        </ul>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className="btn-secondary" disabled={loading} onClick={() => load(limit)} data-testid="notification-deliveries-refresh">Refresh</button>
        {data.more && limit < MOST && (
          <button type="button" className="btn-secondary" disabled={loading} onClick={() => setLimit((n) => Math.min(n + PAGE, MOST))} data-testid="notification-deliveries-more">
            Show older notices
          </button>
        )}
        {data.more && limit >= MOST && <span className="text-sm text-equine-inkMuted self-center">Showing the {MOST} most recent.</span>}
      </div>
    </Card>
  );
}
