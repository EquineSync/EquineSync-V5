import React from "react";
import { Link } from "react-router-dom";
import { barnTime } from "../lib/barnTime";
import { groupName } from "../lib/groupLessonNames";
import LessonQuestion from "./LessonQuestion";

// FF-14-R010 (a): each use of a package credit or an agreement's allowance, named by its lesson. The source opens
// only for the person who pays for it (the server says so with can_open); anyone else reads its name. Uses for riders
// this reader doesn't follow come only as a total (other_riders_quarters or other_riders_credits), never one by one.
// A package bought before each credit's lesson was recorded spent some credits with no use listed: unlisted_credits.
// FF-14-R010 (b): a use the reader may ask the trainer about offers Ask Trainer, and says its question's state.
const count = (n) => typeof n === "number" && Number.isFinite(n) && n > 0 ? n : 0;
const GIVEN_BACK = {
  forfeited: "Forfeited: the lesson was reopened after the credits expired",
  refund_due: "Set aside for a refund: the lesson was reopened after the credits expired",
};

export default function AllowanceUses({ row, zone, requestConfig }) {
  if (row.uses === undefined) return null;
  const agreement = row.kind === "contract_allowance";
  const source = row.source || {};
  const others = agreement ? count(row.other_riders_quarters) / 4 : count(row.other_riders_credits);
  const othersLine = !others ? null : agreement
    ? `${others} ${others === 1 ? "unit" : "units"} used for other riders on this agreement.`
    : `${others} ${others === 1 ? "credit" : "credits"} used for other riders on this package.`;
  const unlisted = agreement ? 0 : count(row.unlisted_credits);
  const unlistedLine = unlisted ? `${unlisted} ${unlisted === 1 ? "credit" : "credits"} used before uses were listed.` : null;
  const sourceLine = source.can_open && source.kind === "purchase" && source.purchase_id
    ? <Link className="underline" to={`/billing/trainer-packages/${encodeURIComponent(source.purchase_id)}`}>Open Purchase</Link>
    : source.can_open && source.kind === "agreement"
      ? <Link className="underline" to="/billing/trainer-agreements">Open Agreement</Link>
      : source.name ? <p className="text-sm text-equine-inkMuted">From {source.name}.</p> : null;
  return <div className="mt-3" data-testid={`allowance-uses-${row.id}`}>
    <h4 className="font-semibold">Uses</h4>
    {row.uses === null
      ? <p role="status">The list of uses couldn't be loaded. The count above is unchanged.</p>
      : row.uses.length === 0
        ? (othersLine || unlistedLine ? null : <p>{agreement ? "Nothing has been used in this period yet." : "No credits have been used yet."}</p>)
        : <ul className="mt-2 space-y-2">
          {row.uses.map((use, index) => <li key={index} className="text-sm">
            <p className="font-medium">{use.lesson ? barnTime(use.lesson.start_time, zone) : "A lesson that isn't shown here"}</p>
            <p>
              {use.kind === "late_cancel" ? "Late cancel" : "Lesson"}
              {use.lesson?.group ? " · Group lesson" : ""}
              {use.lesson?.trainer_name ? ` · Trainer: ${use.lesson.group ? groupName(use.lesson.trainer_name, "Trainer") : use.lesson.trainer_name}` : ""}
              {" · "}{agreement ? `Counts as ${use.quarters / 4} of the allowance's ${row.unit || "lessons"}` : `Counts as ${use.credits} ${use.credits === 1 ? "credit" : "credits"}`}
              {agreement && use.version ? ` · Agreement version ${use.version}` : ""}
            </p>
            <p>{use.returned ? GIVEN_BACK[use.returned_to] || "Given back" : "Used"}</p>
            <LessonQuestion allowanceId={row.id} use={use} requestConfig={requestConfig} />
          </li>)}
        </ul>}
    {row.uses !== null && unlistedLine && <p className="mt-2 text-sm">{unlistedLine}</p>}
    {row.uses !== null && othersLine && <p className="mt-2 text-sm">{othersLine}</p>}
    {sourceLine && <div className="mt-2">{sourceLine}</div>}
  </div>;
}
