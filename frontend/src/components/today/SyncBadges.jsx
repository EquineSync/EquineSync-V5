import React, { useLayoutEffect, useRef, useState } from "react";
import { retryFailed, isRetryEligible } from "../../lib/writeQueue";
import { PendingWriteList, usePendingWriteItems } from "../PendingWrites";
import { Check, CloudOff, RotateCw } from "lucide-react";

/** Per-task sync indicator (queued / syncing / retry / failed / synced). */
export const SyncDot = ({ state }) => {
  const map = {
    synced:  { cls: "bg-equine-sage", label: "Synced", pulse: false },
    queued:  { cls: "bg-equine-inkMuted", label: "Queued", pulse: true },
    syncing: { cls: "bg-equine-inkMuted", label: "Syncing", pulse: true },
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
  const q = usePendingWriteItems();
  const [open, setOpen] = useState(false);
  const group = useRef(null);
  const trigger = useRef(null);
  const lastFocused = useRef(null);
  const pending = q.filter((x) => x.state === "queued" || x.state === "syncing").length;
  const failed  = q.filter((x) => x.state === "failed").length;
  const held    = q.filter((x) => x.state === "held").length;
  // "Retry now" also asks at once for the key of an outcome that is waiting for one: its row has no action of its own.
  const retryable = q.filter((x) => (x.state === "failed" || x.keyWait) && isRetryEligible(x)).length;
  const hasTaskReceipt = q.some(
    (item) => item.state === "synced" && (item.kind === "task_complete" || item.kind === "task_skip"),
  );
  const visible = pending > 0 || failed > 0 || held > 0 || hasTaskReceipt;

  useLayoutEffect(() => {
    if (!visible && open) setOpen(false);
  }, [visible, open]);

  useLayoutEffect(() => {
    // Keep the keyboard position when a focused action or the last receipt disappears.
    if (lastFocused.current && !lastFocused.current.isConnected
        && document.activeElement === document.body) {
      (trigger.current || group.current)?.focus();
    }
  });

  return (
    <div
      ref={group}
      role="group"
      aria-label="Task sync"
      tabIndex={-1}
      className={visible ? "relative inline-block" : "sr-only"}
      onFocusCapture={(event) => { lastFocused.current = event.target; }}
      onBlurCapture={(event) => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) {
          lastFocused.current = null;
        }
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        event.stopPropagation();
        setOpen(false);
        trigger.current?.focus();
      }}
    >
      {visible && (<>
        <div
          data-testid="sync-header-badge"
          className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full border text-sm tracking-wide ${
            failed > 0
              ? "bg-equine-clay/10 border-equine-clay/30 text-equine-clay"
              : "bg-equine-lilac/10 border-equine-lilac/30 text-equine-navy"
          }`}
        >
          {failed > 0 ? <CloudOff className="w-3.5 h-3.5" /> : pending > 0
            ? <RotateCw className="w-3.5 h-3.5 animate-spin" />
            : held === 0 ? <Check className="w-3.5 h-3.5" /> : null}
          <button
            type="button"
            ref={trigger}
            data-testid="sync-header-toggle"
            aria-expanded={open}
            aria-controls={open ? "sync-header-items" : undefined}
            onClick={() => setOpen((value) => !value)}
            className="underline-offset-2 hover:underline"
          >
            {failed > 0
              ? `${failed} need${failed > 1 ? "" : "s"} attention`
              : pending > 0 ? `Waiting to sync ${pending}` : held > 0 ? `${held} need${held > 1 ? "" : "s"} review` : "Saved to EquineSync"}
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
          // z-30: above the page's own sticky toolbar, under the shell's header (z-40) and its search and bell panels.
          <div id="sync-header-items" className="absolute right-0 z-30 mt-2 w-[380px] max-w-[92vw] bg-equine-card border border-equine-hairline rounded-2xl shadow-2xl p-2">
            <PendingWriteList items={q} testid="sync-header-items-list" />
          </div>
        )}
      </>)}
    </div>
  );
};
