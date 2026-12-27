// WS-D4: the unsent, sending, not-saved and held-for-review items of one kind
// (or one horse), so a field write is never invisible while it waits. A sent
// item reads "Saved to EquineSync" for as long as the queue keeps it
// (SYNCED_TTL_MS), then leaves the list (FF-39-R008).
import React, { useEffect, useState } from "react";
import { subscribe, retryItem, isRetryEligible, confirmAgedCompletion, dismiss, stateLabel, reconcileTurnout, SYNCED_TTL_MS } from "../lib/writeQueue";
import { barnQueueKind } from "../lib/taskCompletionProtection";

const savedUntil = (x) => new Date(x.syncedAt || "").getTime() + SYNCED_TTL_MS;

const recordedAt = (x) => {
  const at = new Date(x.body?.queued_at || x.enqueuedAt || "");
  return Number.isNaN(at.getTime()) ? null : at.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};

// A stored task outcome or daily check is encrypted (FF-39-R003 for checks), and
// this device needs its key from the server again after a reload or a sign-in. Until then its details (also whether
// it is a turnout outcome) cannot be read here.
const locked = (x) => Boolean(x.protectedBody && !x.body);
// A daily check's or incident report's label is inside its ciphertext (FF-39-R003): until its key is back the row
// names its kind, an incident report as its form does.
const LOCKED_LABEL = { daily_check: "Daily check", daily_check_amend: "Daily check amendment", incident: "Incident report" };
// Whose key it was (FF-39-R003): a daily check's horse, an incident report's or bulk completion's barn, or the task.
const keyOwner = (kind) => (kind?.startsWith("daily_check") ? "the horse" : barnQueueKind(kind) ? "the barn" : "the task");
const isTurnout = (x) => Boolean(x.body?.turnout_source_version || x.meta?.turnout);

// Why a locked outcome has not gone, in what is known: nothing is sent while it
// is locked, but an earlier attempt whose reply was lost may have been saved. So a
// waiting row says only that it cannot go for now, never that it was not sent.
const keyText = (x) => {
  if (x.keyWait) return `its key could not be fetched yet, so it cannot be sent for now. It will be tried again${
    x.keyOverdue ? ". If you dismiss it, it will not be sent" : ""}`;
  const why = x.keyStatus === 403 ? "your current access no longer lets this device open it"
    : x.keyStatus === 404 ? `${keyOwner(x.kind)} or its saved key no longer exists, so this device cannot open it`
    : x.keyStatus ? `the server would not release its key (HTTP ${x.keyStatus}), so this device cannot open it`
    : "the copy saved on this device could not be read";
  return x.unconfirmedAttempt
    ? `${why}. An earlier attempt may already have been saved. Check the record before entering it again`
    : `${why}. It was not sent`;
};

const heldText = (x) => {
  if (locked(x)) return x.keyRefused || x.keyWait ? keyText(x) : "its details cannot be opened until this device has its key again";
  return isTurnout(x) ? "original outcome needs confirmation" : "a matching record exists; staff will review";
};

// A refusal is described by what is known: current access refused it, and an
// earlier attempt whose reply was lost may already have been saved.
const failedText = (x) => {
  if (x.keyRefused || x.keyWait) return keyText(x);
  if (x.authorityDenied) return x.outcomeUnknown
    ? "your current access refused it, and an earlier attempt may already have been saved. Check the record before entering it again"
    : "your current access refused it, so it was not saved";
  if (x.errorStatus === 401) return "your session ended. Sign in again, then retry";
  return x.error;
};

export function usePendingWriteItems() {
  const [q, setQ] = useState([]);
  const [tick, rerender] = useState(0);
  useEffect(() => subscribe(setQ), []);
  const now = Date.now();
  const items = q.filter((x) => x.state !== "synced" || savedUntil(x) > now);
  // The queue purges an expired saved item only on its next pass, so the list
  // drops it on time by itself. A timer that fires before the clock reaches
  // the expiry (early timer, clock moved back) schedules again via the tick.
  const nextExpiry = Math.min(...items.filter((x) => x.state === "synced").map(savedUntil));
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return undefined;
    const timer = setTimeout(() => rerender((n) => n + 1), Math.max(0, nextExpiry - Date.now()));
    return () => clearTimeout(timer);
  }, [nextExpiry, tick]);
  return items;
}

export default function PendingWrites({ kinds = [], horseId = null, testid = "pending-writes" }) {
  const items = usePendingWriteItems().filter((x) => (kinds.length === 0 || kinds.includes(x.kind))
    && (!horseId || x.meta?.horse_id === horseId));
  return <PendingWriteList items={items} testid={testid} />;
}

export function PendingWriteList({ items, testid }) {
  if (items.length === 0) return null;
  return (
    <div data-testid={testid} className="mb-3 space-y-1.5">
      {items.map((x) => (
        <div key={x.id} data-testid={`${testid}-${x.state}`}
             className={`flex items-center justify-between gap-3 text-sm px-3 py-2 rounded border ${
               x.state === "failed" ? "border-equine-clay/40 bg-equine-clay/5 text-equine-clay"
               : x.state === "held" ? "border-equine-amber/40 bg-equine-amber/5 text-equine-clay"
               : x.state === "synced" ? "border-equine-sage/40 bg-equine-sage/5 text-equine-inkMuted"
               : "border-equine-lilac/30 bg-equine-lilac/5 text-equine-inkMuted"}`}>
          <span>
            <span className="uppercase tracking-[0.06em] text-sm mr-2">{x.tooOld ? "Needs attention: too old to send" : stateLabel(x.state)}</span>
            {x.meta?.label || LOCKED_LABEL[x.kind] || x.kind.replace(/_/g, " ")}{x.tooOld && x.meta?.task_id ? ` · ${x.meta.task_id}` : ""}
            {recordedAt(x) && <span>{` · recorded ${recordedAt(x)}`}</span>}
            {x.state === "failed" && failedText(x) ? ` — ${failedText(x)}` : ""}
            {x.state === "held" ? ` — ${heldText(x)}` : ""}
            {x.keyWait && x.state !== "failed" && x.state !== "held" && x.state !== "synced" ? ` — ${keyText(x)}` : ""}
          </span>
          {x.state === "failed" && (
            <span className="flex gap-2 shrink-0">
              {x.tooOld && !x.keyRefused && <button type="button" onClick={() => confirmAgedCompletion(x.id)} className="underline underline-offset-2">Confirm and send</button>}
              {isRetryEligible(x) && <button type="button" onClick={() => retryItem(x.id)} className="underline underline-offset-2">Retry</button>}
              <button type="button" onClick={() => dismiss(x.id)} className="underline underline-offset-2">Dismiss</button>
            </span>
          )}
          {x.state === "held" && !locked(x) && isTurnout(x) && <button type="button" onClick={() => reconcileTurnout(x.id)} className="underline underline-offset-2 shrink-0">Check saved outcome</button>}
          {x.state === "held" && !locked(x) && !isTurnout(x) && (
            <button type="button" onClick={() => dismiss(x.id)} className="underline underline-offset-2 shrink-0">OK</button>
          )}
          {x.keyWait && x.keyOverdue && x.state !== "failed" && x.state !== "synced" && (
            <button type="button" onClick={() => dismiss(x.id)} className="underline underline-offset-2 shrink-0">Dismiss</button>
          )}
          {x.state === "held" && locked(x) && x.keyRefused && (
            <span className="flex gap-2 shrink-0">
              {isRetryEligible(x) && <button type="button" onClick={() => retryItem(x.id)} className="underline underline-offset-2">Retry</button>}
              <button type="button" onClick={() => dismiss(x.id)} className="underline underline-offset-2">Dismiss</button>
            </span>
          )}
        </div>
      ))}
    </div>
  );
}
