import React from "react";
import { Card } from "../Primitives";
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
    <div className="text-equine-silver/85 text-sm">
      <Row label="Lessons today" value={summary?.lessons_today ?? 0} />
      <Row label="Owner requests" value={summary?.pending_service_requests ?? 0} accent="amber" />
      <Row label="Feed tasks remaining" value={summary?.feed_pending ?? 0} />
      <Row label="Stall rest horses" value={summary?.stall_rest ?? 0} accent="clay" last />
    </div>
  </Card>
);

const ACCENTS = { ivory: "text-equine-ivory", amber: "text-equine-amber", clay: "text-equine-clay" };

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
  upcoming = [], loading = false, failed = false, checkedAt = null, onRetry,
}) => {
  const items = upcoming.slice(0, 4);
  return (
    <Card data-testid="upcoming-care-card">
      <div className="flex items-start justify-between mb-4">
        <div>
          <div className="label-eyebrow">Care · Looking ahead</div>
          <h3 className="font-display text-2xl text-equine-ivory mt-1">Upcoming visits</h3>
        </div>
      </div>
      {checkedAt && (
        <p className="text-[12.5px] text-equine-platinum/65 mb-2">
          Visits last checked: <time dateTime={checkedAt.toISOString()}>{checkedAt.toLocaleString()}</time>
        </p>
      )}
      <div role="status">
        {loading ? (
          <p className="text-[12.5px] text-equine-platinum/65 py-3">
            Checking upcoming visits…{checkedAt && " Showing last successful visit data while checking."}
          </p>
        ) : failed ? (
          <p className="text-[12.5px] text-equine-platinum/65 py-3">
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
        <div className="text-[12.5px] text-equine-platinum/65 py-3 leading-relaxed">
          No scheduled vet, farrier or rehab visits in the next week. A quiet stretch.
        </div>
      )}
      {items.length > 0 && (
        <ul className="space-y-2.5">
          {items.map((t) => (
            <li key={t.id} className="flex items-start gap-3 text-[13px]">
              <span className="uppercase tracking-[0.18em] text-[10px] text-equine-lilac/75 mt-0.5 w-14 flex-shrink-0">
                {t.category}
              </span>
              <div className="flex-1 min-w-0">
                <div className="text-equine-ivory truncate">{t.title}</div>
                <div className="text-equine-platinum/55 text-[11.5px] truncate">
                  {fmtDay(t.scheduled_at)}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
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
