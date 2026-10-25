import React, { useEffect, useState } from "react";
import { subscribe as subscribeWriteQueue, retryFailed, isRetryEligible } from "../../lib/writeQueue";
import PendingWrites from "../PendingWrites";
import { CloudOff, RotateCw } from "lucide-react";

/** Per-task sync indicator (queued / syncing / retry / failed / synced). */
export const SyncDot = ({ state }) => {
  const map = {
    synced:  { cls: "bg-equine-sage", label: "Synced", pulse: false },
    queued:  { cls: "bg-equine-lavender", label: "Queued", pulse: true },
    syncing: { cls: "bg-equine-lavender", label: "Syncing", pulse: true },
    retry:   { cls: "bg-equine-amber", label: "Retrying", pulse: true },
    failed:  { cls: "bg-equine-clay", label: "Sync failed", pulse: false, ring: true },
    held:    { cls: "bg-equine-amber", label: "Held for review", pulse: false, ring: true },
  };
  const it = map[state] || map.synced;
  return (
    <span className="inline-flex items-center gap-1.5" title={it.label} data-testid={`sync-dot-${state}`}>
      <span className={`relative inline-flex w-1.5 h-1.5 rounded-full ${it.cls}`}>
        {it.pulse && <span className={`absolute inset-0 rounded-full ${it.cls} animate-ping opacity-50`} />}
        {it.ring && <span className="absolute -inset-1 rounded-full ring-1 ring-equine-clay/50" />}
      </span>
    </span>
  );
};

/** Header badge: aggregate queue state; opens the item list (FF-39-R008). */
export const SyncHeaderBadge = () => {
  const [q, setQ] = useState([]);
  const [open, setOpen] = useState(false);
  useEffect(() => subscribeWriteQueue(setQ), []);
  const pending = q.filter((x) => x.state === "queued" || x.state === "syncing").length;
  const failed  = q.filter((x) => x.state === "failed").length;
  const held    = q.filter((x) => x.state === "held").length;
  const retryable = q.filter((x) => x.state === "failed" && isRetryEligible(x)).length;
  if (pending === 0 && failed === 0 && held === 0) return null;
  return (
    <div className="relative inline-block">
      <div
        data-testid="sync-header-badge"
        className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full border text-[11.5px] tracking-wide ${
          failed > 0
            ? "bg-equine-clay/10 border-equine-clay/30 text-equine-clay"
            : "bg-equine-lilac/10 border-equine-lilac/30 text-equine-navy"
        }`}
      >
        {failed > 0 ? <CloudOff className="w-3.5 h-3.5" /> : <RotateCw className="w-3.5 h-3.5 animate-spin" />}
        <button
          type="button"
          data-testid="sync-header-toggle"
          aria-expanded={open}
          aria-controls={open ? "sync-header-items" : undefined}
          onClick={() => setOpen((value) => !value)}
          className="underline-offset-2 hover:underline"
        >
          {failed > 0
            ? `${failed} need${failed > 1 ? "" : "s"} attention`
            : pending > 0 ? `Waiting to sync ${pending}` : `${held} need${held > 1 ? "" : "s"} review`}
        </button>
        {retryable > 0 && (
          <button
            type="button"
            data-testid="sync-retry-now"
            onClick={() => retryFailed()}
            className="ml-1 underline underline-offset-2 hover:text-equine-ink transition-colors"
          >
            Retry now
          </button>
        )}
      </div>
      {open && (
        <div id="sync-header-items" className="absolute right-0 z-50 mt-2 w-[380px] max-w-[92vw] bg-equine-card border border-equine-hairline rounded-2xl shadow-2xl p-2">
          <PendingWrites testid="sync-header-items-list" />
        </div>
      )}
    </div>
  );
};
