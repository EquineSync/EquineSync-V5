// WS-D4: the unsent, sending, not-saved and held-for-review items of one kind
// (or one horse), so a field write is never invisible while it waits.
import React, { useEffect, useState } from "react";
import { subscribe, retryFailed, dismiss, stateLabel, reconcileTurnout } from "../lib/writeQueue";

export default function PendingWrites({ kinds = [], horseId = null, testid = "pending-writes" }) {
  const [q, setQ] = useState([]);
  useEffect(() => subscribe(setQ), []);
  const items = q.filter((x) => x.state !== "synced"
    && (kinds.length === 0 || kinds.includes(x.kind))
    && (!horseId || x.meta?.horse_id === horseId));
  if (items.length === 0) return null;
  return (
    <div data-testid={testid} className="mb-3 space-y-1.5">
      {items.map((x) => (
        <div key={x.id} data-testid={`${testid}-${x.state}`}
             className={`flex items-center justify-between gap-3 text-[12px] px-3 py-2 rounded border ${
               x.state === "failed" ? "border-equine-clay/40 bg-equine-clay/5 text-equine-clay"
               : x.state === "held" ? "border-equine-amber/40 bg-equine-amber/5 text-equine-amber"
               : "border-equine-lilac/30 bg-equine-lilac/5 text-equine-platinum/80"}`}>
          <span>
            <span className="uppercase tracking-[0.14em] text-[10.5px] mr-2">{stateLabel(x.state)}</span>
            {x.meta?.label || x.kind.replace(/_/g, " ")}
            {x.state === "failed" && x.error ? ` — ${x.error}` : ""}
            {x.state === "held" ? (x.body?.turnout_source_version || x.meta?.turnout) ? " — original outcome needs confirmation" : " — a matching record exists; staff will review" : ""}
          </span>
          {x.state === "failed" && (
            <span className="flex gap-2 shrink-0">
              <button type="button" onClick={retryFailed} className="underline underline-offset-2">Retry</button>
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
