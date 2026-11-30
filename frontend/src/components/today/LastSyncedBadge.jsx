import React, { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { barnTime } from "../../lib/barnTime";

// FF-01-R006 (R006-1c-3), the lead (28 Nov 2026): after an hour the time is told on the barn's clock with the zone named
// ("Updated 9:05 AM CT"); with no barn zone, on the viewer's clock, and the badge says so ("Updated 9:05 AM, your
// time"), never a bare HH:MM that could be read as the barn's.
const TIME = { hour: "numeric", minute: "2-digit" };

/**
 * LastSyncedBadge — quietly dependable, never alarming.
 *
 * Used on /today and /dashboard so the operator always knows whether the data
 * in front of them is fresh. Strictly informational. No connectivity-state
 * dramatization, no warning colours.
 *
 * Props:
 *   at         Date|string when the data was last refreshed (null hides the badge).
 *   onRefresh  Callback for tap-to-refresh.
 *   refreshing Whether a refresh is currently in flight (spins the icon).
 *   verb       "Synced" (default, used on /today) or "Updated" (used on /dashboard).
 *   tone       "primary" (default) or "secondary" (smaller, borderless — for Dashboard).
 *   timezone   The barn's zone, for a time over an hour old; none means the viewer's own clock, named as such.
 */
export default function LastSyncedBadge({
  at,
  onRefresh,
  refreshing = false,
  verb = "Synced",
  tone = "primary",
  timezone,
}) {
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((n) => n + 1), 30_000);
    return () => clearInterval(id);
  }, []);

  if (!at) return null;
  const now = Date.now();
  const diffSec = Math.max(0, Math.floor((now - new Date(at).getTime()) / 1000));
  let label;
  if (diffSec < 45) label = `${verb} just now`;
  else if (diffSec < 90) label = `${verb} 1 min ago`;
  else if (diffSec < 3600) label = `${verb} ${Math.round(diffSec / 60)}m ago`;
  else if (timezone) label = `${verb} ${barnTime(at, timezone, TIME, "")}`;
  else label = `${verb} ${new Date(at).toLocaleString([], TIME)}, your time`;

  const secondary = tone === "secondary";
  const cls = secondary
    ? "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10.5px] uppercase tracking-[0.18em] text-equine-inkMuted hover:text-equine-ink transition-colors"
    : "inline-flex items-center gap-2 px-3 py-1.5 rounded-full border border-equine-hairline bg-equine-card/60 text-equine-inkMuted text-[11.5px] tracking-wide hover:border-equine-graphite transition-colors tap-44";

  return (
    <button
      type="button"
      onClick={onRefresh}
      disabled={refreshing}
      data-testid={secondary ? "dashboard-last-synced" : "today-last-synced"}
      title="Tap to refresh"
      className={cls}
    >
      <RefreshCw
        strokeWidth={1.6}
        className={`${secondary ? "w-3 h-3" : "w-3.5 h-3.5"} ${refreshing ? "animate-spin" : ""}`}
      />
      <span>{label}</span>
    </button>
  );
}
