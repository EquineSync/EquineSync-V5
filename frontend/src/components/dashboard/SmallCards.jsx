import React from "react";
import { Card, StatusPill } from "../Primitives";
import { GraduationCap } from "lucide-react";
import { money, parseDate } from "../../lib/api";

/** Operational counters — engine-derived. Calm, no fake percentages. */
export const OperationsCard = ({ summary }) => (
  <Card data-testid="operations-card">
    <div className="flex items-start justify-between mb-4">
      <div>
        <div className="label-eyebrow">Operations</div>
        <h3 className="font-display text-2xl text-equine-ivory mt-1">Today&apos;s flow</h3>
      </div>
      <GraduationCap strokeWidth={1.4} className="text-equine-lavender" />
    </div>
    <div className="text-equine-inkMuted text-sm">
      <Row label="Lessons today" value={summary?.lessons_today ?? 0} />
      <Row label="Owner requests" value={summary?.pending_service_requests ?? 0} />
      <Row label="Feed tasks remaining" value={summary?.feed_pending ?? 0} />
      <Row label="Stall rest horses" value={summary?.stall_rest ?? 0} accent={(summary?.stall_rest ?? 0) > 0 ? "clay" : "ivory"} last />
    </div>
  </Card>
);

const ACCENTS = { ivory: "text-equine-ivory", clay: "text-equine-clay" };

const Row = ({ label, value, accent = "ivory", last = false }) => (
  <div className={`flex justify-between py-2.5 ${last ? "" : "hairline"}`}>
    <span>{label}</span>
    <span className={ACCENTS[accent]}>{value}</span>
  </div>
);

/**
 * UpcomingCareCard — replaces the previous fake-percentage WellnessPulseCard.
 * Surfaces the next handful of scheduled vet / farrier / rehab tasks from the
 * unified engine. Real data, no analytics theatre.
 */
export const UpcomingCareCard = ({
  upcoming = [], matching = null, loading = false, failed = false, checkedAt = null, onRetry,
}) => {
  const items = upcoming.slice(0, 4);
  // R003-2a: how many open visits the server counted beyond those shown. No count given means none is claimed.
  const more = Number.isInteger(matching) ? Math.max(0, matching - items.length) : 0;
  return (
    <Card data-testid="upcoming-care-card">
      <div className="flex items-start justify-between mb-4">
        <div>
          <div className="label-eyebrow">Care · Overdue and next 7 days</div>
          <h3 className="font-display text-2xl text-equine-ivory mt-1">Care visits</h3>
        </div>
      </div>
      {checkedAt && (
        <p className="text-[12.5px] text-equine-inkMuted mb-2">
          Visits last checked: <time dateTime={checkedAt.toISOString()}>{checkedAt.toLocaleString()}</time>
        </p>
      )}
      <div role="status">
        {loading ? (
          <p className="text-[12.5px] text-equine-inkMuted py-3">
            Checking upcoming visits…{checkedAt && " Showing last successful visit data while checking."}
          </p>
        ) : failed ? (
          <p className="text-[12.5px] text-equine-inkMuted py-3">
            {checkedAt
              ? "Couldn't refresh upcoming visits. Last successful visit data may be out of date."
              : "Upcoming visits unavailable. We couldn't load scheduled care."}
          </p>
        ) : null}
      </div>
      {failed && onRetry && (
        <button type="button" onClick={onRetry} disabled={loading} className="btn-secondary tap-44 mb-3">
          {loading ? "Retrying upcoming visits…" : "Retry upcoming visits"}
        </button>
      )}
      {!loading && !failed && checkedAt && items.length === 0 && (
        <div className="text-[12.5px] text-equine-inkMuted py-3 leading-relaxed">
          No overdue vet, farrier or rehab visits, and none in the next 7 days. A quiet stretch.
        </div>
      )}
      {items.length > 0 && (
        <ul className="space-y-2.5">
          {items.map((t) => (
            <li key={t.id} data-testid={`care-visit-${t.id}`} className="flex items-start gap-3 text-[13px]">
              <span className="uppercase tracking-[0.18em] text-[10px] text-equine-ink mt-0.5 w-14 flex-shrink-0">
                {t.category}
              </span>
              <div className="flex-1 min-w-0">
                <div className="text-equine-ivory truncate">{t.title}</div>
                <div className="text-equine-inkMuted text-[11.5px] truncate">
                  {fmtDay(t.scheduled_at)}
                </div>
                {/* FF-01-R003 (AC003): each visit's own due state, in words; the task engine decides it. */}
                <div className="mt-1">
                  <StatusPill tone={(DUE_STATE[t.status] || DUE_STATE.open).tone}>
                    {(DUE_STATE[t.status] || DUE_STATE.open).label}
                  </StatusPill>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
      {items.length > 0 && more > 0 && (
        <p className="text-[12.5px] text-equine-inkMuted mt-3" data-testid="care-visits-more">
          and {more} more open {more === 1 ? "visit" : "visits"}
        </p>
      )}
    </Card>
  );
};

// The task engine's own states (task_engine._derive_status). "Upcoming" is only ever a scheduled visit; a visit
// started and not finished is work in hand, never upcoming.
export const DUE_STATE = {
  overdue: { label: "Overdue · needs action", tone: "warning" },
  due: { label: "Due now", tone: "info" },
  in_progress: { label: "In progress", tone: "info" },
  scheduled: { label: "Upcoming", tone: "neutral" },
  open: { label: "Open", tone: "neutral" },
};

const fmtDay = (iso) => {
  if (!iso) return "";
  try {
    const d = parseDate(iso);
    return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  } catch { return ""; }
};

// money import retained for future revenue-tile sub-component
export { money };
