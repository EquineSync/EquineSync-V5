// FF-29-R005 PR 1 (COMMS_FEATURES=manager_pulse): barn management's pulse of the barn's current exceptions, on Today.
// Each source says when it was read. Each item keeps four things apart, in words: the reader's own notice, the
// acknowledgment (with the action taken and why, for missed care), a response, and the work itself. Reading a notice or
// acknowledging never completes the work, so it stays here until it is done. Need help is said as it is; nothing here
// turns it on. Today mounts the card only once its own read says the pulse is on (manager_pulse_enabled; the lead,
// #1701 comment 7667143793), so once that read says off nothing is read or drawn. Until the first answer the card draws
// nothing, as ScheduleConflictsCard does while it loads; a 404 (switched off since) or a 403 (not for this reader)
// hides it. A first read that fails says so, with Retry.
// Read again (the lead, #1701 comment 7667143793): when the window regains focus or the page is shown again, unless a
// read is still out, and whenever Care's list changes (careVersion, from Today), even with one out, as that read may
// predate the change; only the latest answer counts. What is shown stays until the answer comes. Once hidden or signed
// out, nothing more is read. Alerts and requests left out because their horse is no longer in this barn are counted.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { barnTime } from "../lib/barnTime";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import SignInAgain from "./SignInAgain";

const MANAGEMENT = ["admin", "barn_owner", "barn_manager"];
const STATUS = {
  missed: "Missed, not yet acknowledged",
  acknowledged: "Acknowledged",
  open: "Open, not yet acknowledged",
  new: "New",
  in_progress: "In progress",
};
const NOTICE = {
  read: "Your notice: read",
  unread: "Your notice: unread",
  none: "You weren't sent a notice about this",
  not_sent: "No notice is sent for these",
};
const SEVERITY = { urgent: "Urgent", attention: "Attention", info: "Info" };
const RESPONDED = { in_progress: "in progress", note: "staff note added" };
// A focus reads again at most this often; a change in Care's list, and Retry, read at once.
export const FOCUS_GAP_MS = 30000;
// What a source left out because its horse is no longer in this barn (moved, or its row gone), where nothing in this
// barn can open it (the lead, #1701 comment 7692089324). Said only when there is some.
const notInBarn = (source) => {
  const count = source.not_in_barn;
  if (!Number.isInteger(count) || count < 1) return null;
  return count === 1
    ? "1 for a horse no longer in this barn isn't shown here: it can't be opened from this barn."
    : `${count} for horses no longer in this barn aren't shown here: they can't be opened from this barn.`;
};
// Every time in the card, on the barn's clock like Today's other cards' notes (WidgetReadNote), with its date: a card
// left open overnight never passes a day-old read off as minutes old. Without the barn's zone yet, the viewer's, named.
const WHEN = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
const when = (value, timezone) => barnTime(value, timezone, WHEN, "");
const TASK = { open: "Task still open", completed: "Task done", skipped: "Task skipped", cancelled: "Task cancelled",
  missing: "Its task no longer exists" };
const WORK = {
  missed_care: (item) => TASK[item.work] || `Task ${item.work}`,
  care_alert: () => "Not closed yet",
  owner_request: () => "Not resolved yet",
};

function Item({ item, timezone }) {
  const ack = item.acknowledged;
  return (
    <li className="py-2 border-t border-equine-silver/15 text-[13px] text-equine-ink" data-testid={`manager-pulse-item-${item.id}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-medium">
          {item.title}
          {item.horses?.length > 0 && ` · ${item.horses.join(", ")}`}
          {item.severity && ` · ${SEVERITY[item.severity] || item.severity}`}
        </span>
        {item.link && (
          <Link to={item.link} className="underline min-h-[44px] inline-flex items-center"
            aria-label={`Open ${item.title}${item.horses?.length ? ` for ${item.horses.join(", ")}` : ""}, since ${when(item.since, timezone)}`}>Open</Link>
        )}
      </div>
      <div className="text-equine-inkMuted">Since <time dateTime={item.since}>{when(item.since, timezone)}</time></div>
      <div>{STATUS[item.status] || item.status}</div>
      {ack && (
        <div>
          {`Acknowledged by ${ack.by} ${when(ack.at, timezone)}`}
          {ack.action_taken && <div>{`Action taken: ${ack.action_taken}`}</div>}
          {ack.reason && <div>{`Why: ${ack.reason}`}</div>}
        </div>
      )}
      {item.responded && <div>{`Responded: ${RESPONDED[item.responded.how] || item.responded.how} ${when(item.responded.at, timezone)}`}</div>}
      {item.kind === "owner_request" && !item.responded && <div>No response yet</div>}
      <div>{NOTICE[item.notice] || item.notice}</div>
      <div>{(WORK[item.kind] || (() => ""))(item)}</div>
    </li>
  );
}

function Source({ source, timezone }) {
  const help = source.key === "need_help";
  return (
    <section className="mt-4" data-testid={`manager-pulse-source-${source.key}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-[14px] font-semibold text-equine-ink">{source.label}</h3>
        <span className="text-[12px] text-equine-inkMuted">As of <time dateTime={source.as_of}>{when(source.as_of, timezone)}</time></span>
      </div>
      {source.link && (
        <Link to={source.link} className="text-[12px] underline text-equine-ink min-h-[44px] inline-flex items-center">Open {source.label}</Link>
      )}
      {help ? (
        <p className="text-[13px] text-equine-ink">
          {source.state !== "on" ? "Need help is off. Nothing here turns it on."
            : source.reaches_nobody ? "Need help is on, but it reaches nobody: none of its recipients can take a request now."
            : "Need help is on."}
        </p>
      ) : source.items.length === 0 ? (
        // With some left out, the line below says what isn't shown; "Nothing open." would contradict it.
        notInBarn(source) ? null : <p className="text-[13px] text-equine-inkMuted">Nothing open.</p>
      ) : (
        <ul>{source.items.map((item) => <Item key={item.id} item={item} timezone={timezone} />)}</ul>
      )}
      {/* Said plainly: Today's missed-care list holds unacknowledged misses only, and alerts and requests have no one
          page, so nowhere shows every item past the first 200. */}
      {source.more && <p className="text-[12px] text-equine-inkMuted">More than are shown here.</p>}
      {notInBarn(source) && <p className="text-[12px] text-equine-inkMuted">{notInBarn(source)}</p>}
    </section>
  );
}

export default function ManagerPulse({ className = "", timezone, careVersion = 0 }) {
  const { user } = useAuth();
  const allowed = MANAGEMENT.includes(user?.role);
  // "first": the first read is out, and nothing is drawn. "loading": a Retry is out, in the card that said it failed.
  const [state, setState] = useState({ phase: "first", view: null });
  const latest = useRef(0);
  const out = useRef(false);     // a read is out, and no later one has answered
  const sentAt = useRef(0);      // when the last read was sent (Date.now), so a focus reads at most every FOCUS_GAP_MS
  const ended = useRef(false);   // hidden or signed out: nothing more is read
  // A change of account, barn or role without a reload seals the card, as it seals Today: what was read is cleared, an
  // answer still out is dropped, and this card reads nothing more. (If a 401 had hidden Today's read-once cards, Today's
  // own lock shows them again, but Today forgets whether the pulse is on, both when a sign-in ends and at its seal, so no
  // new pulse card mounts or reads for the new account; Today reads nothing more until the page is opened again.)
  const { capture, locked, requestConfig } = useOperationalContext(() => setState({ phase: "hidden", view: null }));
  const load = useCallback(() => {
    const scoped = capture();
    if (!allowed || !scoped()) return;
    const seq = ++latest.current;
    out.current = true;
    sentAt.current = Date.now();
    setState((s) => ({ ...s, phase: s.view ? "refreshing" : s.phase === "first" ? "first" : "loading" }));
    api.get("/manager-pulse", { ...requestConfig, timeout: 15000 })
      .then((r) => {
        if (seq !== latest.current || !scoped()) return;
        out.current = false;
        if (!Array.isArray(r.data?.sources)) throw new Error("/manager-pulse did not answer with its sources");
        setState({ phase: "loaded", view: r.data });
      })
      .catch((err) => {
        if (seq !== latest.current || !scoped()) return;
        out.current = false;
        const status = err?.response?.status;
        // A 401 means the sign-in has ended: what was read is cleared, and it says so, as Today's other cards do.
        if (status === 401) { ended.current = true; setState({ phase: "signedOut", view: null }); }
        else if (status === 404 || status === 403) { ended.current = true; setState({ phase: "hidden", view: null }); }
        else setState((s) => ({ phase: "failed", view: s.view }));
      });
  }, [allowed, capture, requestConfig]);
  useEffect(() => { load(); return () => { latest.current += 1; }; }, [load]);
  // Read again when the window regains focus or the page is shown again, unless a read is still out or the last one
  // was sent under FOCUS_GAP_MS ago (the lead, #1985 comment 7694478560: every return to the tab built the whole pulse).
  useEffect(() => {
    const again = () => {
      if (ended.current || out.current || document.visibilityState === "hidden") return;
      if (Date.now() - sentAt.current < FOCUS_GAP_MS) return;
      load();
    };
    window.addEventListener("focus", again);
    document.addEventListener("visibilitychange", again);
    return () => { window.removeEventListener("focus", again); document.removeEventListener("visibilitychange", again); };
  }, [load]);
  // Read again when Care's list changes, even with a read out: that read may have left before the change.
  const seen = useRef(careVersion);
  useEffect(() => {
    if (seen.current === careVersion) return;
    seen.current = careVersion;
    if (!ended.current) load();
  }, [careVersion, load]);

  if (!allowed || locked || state.phase === "hidden" || state.phase === "first") return null;
  return (
    <div className={`rounded-xl border border-equine-silver/20 bg-white p-4 ${className}`} data-testid="manager-pulse">
      <h2 className="text-[16px] font-semibold text-equine-ink">Manager pulse</h2>
      {state.phase === "loading" && <p className="text-[13px] text-equine-inkMuted" role="status">Checking…</p>}
      {state.phase === "signedOut" && <SignInAgain testid="manager-pulse" />}
      {state.phase === "failed" && (
        <div role="alert" className="text-[13px] text-equine-ink mt-2">
          The manager pulse couldn't be loaded.
          <button type="button" className="ml-2 underline min-h-[44px]" onClick={load}>Retry</button>
        </div>
      )}
      {state.view?.sources?.map((source) => <Source key={source.key} source={source} timezone={timezone} />)}
    </div>
  );
}
