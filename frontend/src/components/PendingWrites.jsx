// WS-D4: the unsent, sending, not-saved and held-for-review items of one kind
// (or one horse), so a field write is never invisible while it waits. A sent
// item reads "Saved to EquineSync" for as long as the queue keeps it
// (SYNCED_TTL_MS), then leaves the list (FF-39-R008).
import React, { useEffect, useState } from "react";
import { subscribe, retryItem, isRetryEligible, confirmAgedCompletion, dismiss, stateLabel, reconcileTurnout, SYNCED_TTL_MS } from "../lib/writeQueue";

const savedUntil = (x) => new Date(x.syncedAt || "").getTime() + SYNCED_TTL_MS;

const recordedAt = (x) => {
  const at = new Date(x.body?.queued_at || x.enqueuedAt || "");
  return Number.isNaN(at.getTime()) ? null : at.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};

// A refusal is described by what is known: current access refused it, and an
// earlier attempt whose reply was lost may already have been saved.
const failedText = (x) => {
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
             className={`flex items-center justify-between gap-3 text-[12px] px-3 py-2 rounded border ${
               x.state === "failed" ? "border-equine-clay/40 bg-equine-clay/5 text-equine-clay"
               : x.state === "held" ? "border-equine-amber/40 bg-equine-amber/5 text-equine-clay"
               : x.state === "synced" ? "border-equine-sage/40 bg-equine-sage/5 text-equine-inkMuted"
               : "border-equine-lilac/30 bg-equine-lilac/5 text-equine-inkMuted"}`}>
          <span>
            <span className="uppercase tracking-[0.14em] text-[10.5px] mr-2">{x.tooOld ? "Needs attention: too old to send" : stateLabel(x.state)}</span>
            {x.meta?.label || x.kind.replace(/_/g, " ")}{x.tooOld && x.meta?.task_id ? ` · ${x.meta.task_id}` : ""}
            {recordedAt(x) && <span>{` · recorded ${recordedAt(x)}`}</span>}
            {x.state === "failed" && failedText(x) ? ` — ${failedText(x)}` : ""}
            {x.state === "held" ? (x.body?.turnout_source_version || x.meta?.turnout) ? " — original outcome needs confirmation" : " — a matching record exists; staff will review" : ""}
          </span>
          {x.state === "failed" && (
            <span className="flex gap-2 shrink-0">
              {x.tooOld && <button type="button" onClick={() => confirmAgedCompletion(x.id)} className="underline underline-offset-2">Confirm and send</button>}
              {isRetryEligible(x) && <button type="button" onClick={() => retryItem(x.id)} className="underline underline-offset-2">Retry</button>}
              <button type="button" onClick={() => dismiss(x.id)} className="underline underline-offset-2">Dismiss</button>
            </span>
          )}
          {x.state === "held" && (x.body?.turnout_source_version || x.meta?.turnout) && <button type="button" onClick={() => reconcileTurnout(x.id)} className="underline underline-offset-2 shrink-0">Check saved outcome</button>}
          {x.state === "held" && !(x.body?.turnout_source_version || x.meta?.turnout) && (
            <button type="button" onClick={() => dismiss(x.id)} className="underline underline-offset-2 shrink-0">OK</button>
          )}
        </div>
      ))}
    </div>
  );
}
