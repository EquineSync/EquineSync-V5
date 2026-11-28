import React from "react";
import { barnTime } from "../lib/barnTime";

// FF-01-R006 (R006-1b), the lead (23 Nov 2026): under a widget, when its read was made ("Checked 9:05 AM MT"), whether it
// answered or failed. After a failed refresh, the rows still shown are said to be from their own time, with Try again
// ("Not refreshed since …"). Times are on the barn's clock; without the barn's zone, on the viewer's, with its zone named.
const TIME = { hour: "numeric", minute: "2-digit" };

export default function WidgetReadNote({ read, timezone, testid, onRetry }) {
  if (read.status === "failed" && read.rows) {
    return (
      <div role="alert" className="mt-2 text-[12px] text-equine-clay flex items-center gap-3 flex-wrap" data-testid={`${testid}-stale`}>
        <span>
          Not refreshed since <time dateTime={read.since}>{barnTime(read.since, timezone, TIME, "")}</time>.
          {" "}Checked <time dateTime={read.at}>{barnTime(read.at, timezone, TIME, "")}</time>.
        </span>
        <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry} disabled={read.retrying}
          aria-busy={read.retrying || undefined}>
          {read.retrying ? "Trying again…" : "Try again"}
        </button>
      </div>
    );
  }
  if (read.status !== "answered" && read.status !== "failed") return null;
  return (
    <p className="mt-2 text-[11.5px] text-equine-inkMuted" data-testid={`${testid}-checked`}>
      Checked <time dateTime={read.at}>{barnTime(read.at, timezone, TIME, "")}</time>
    </p>
  );
}
