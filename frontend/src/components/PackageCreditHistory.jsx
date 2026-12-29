/**
 * FF-14-R007 (a): the lesson each package credit was used on, and any credit given back when its lesson was
 * reopened. Both purchase lists send `credit_uses` while TRAINING_FEATURES names packages
 * (core/package_credit_history.py). Without it, or with an answer this screen can't read, nothing is shown, so a
 * partial history is never taken for the whole of it. A lesson reopened after the credits expired doesn't give its
 * credit back: it is forfeited or set aside for a refund (`returned_to`), and it says so. A purchase older than the
 * per-lesson record spent some credits with no use listed: the server counts them (`unlisted_credits`), and they are
 * counted here too, so the history adds up to what the purchase spent.
 * FF-14-R007 (b): `credit_removals` lists credits the trainer removed, each with the reason the buyer reads. An older
 * server sends none; a list this screen can't read hides the whole history, as above.
 */
import React, { useId, useState } from "react";
import { barnTime } from "../lib/barnTime";

const text = (value) => typeof value === "string" && value.trim() !== "";
const textOrNull = (value) => value === null || text(value);
const WHERE = ["balance", "forfeited", "refund_due"];
const isUse = (use) => Boolean(use) && typeof use === "object" && text(use.lesson_id) && ["lesson", "late_cancel"].includes(use.kind)
  && textOrNull(use.lesson_start)
  && textOrNull(use.used_at) && typeof use.returned === "boolean"
  && (use.returned ? textOrNull(use.returned_at) && WHERE.includes(use.returned_to) : use.returned_at === null && use.returned_to === null);

// Sent only when some were spent with no use listed, so anything but a whole number above 0 is an answer this can't read.
const validUnlisted = (count) => count === undefined || (Number.isInteger(count) && count > 0);

export function validCreditUses(uses) {
  return Array.isArray(uses) && uses.every(isUse);
}

const count = (value) => Number.isSafeInteger(value) && value >= 0;
const isRemoval = (r) => Boolean(r) && typeof r === "object" && Number.isSafeInteger(r.credits) && r.credits > 0
  && text(r.reason) && text(r.at) && count(r.remaining_before) && count(r.remaining_after);

export function removalLine(removal, zone) {
  return `${removal.credits} credit${removal.credits === 1 ? "" : "s"} removed by the trainer ${barnTime(removal.at, zone)}: ${removal.reason.trim()}`;
}

// The lesson's own start time when the server could read it from the purchase's barn; otherwise the time the lesson
// was marked delivered, which is what the credit record holds.
// What used the credit is read first: a late cancel's time is when it was cancelled, and only the trainer gives it back.
export function creditLine(use, zone) {
  if (use.kind === "late_cancel") return lateCancelLine(use, zone);
  const lesson = use.lesson_start ? `Lesson on ${barnTime(use.lesson_start, zone)}`
    : use.used_at ? `Lesson marked delivered ${barnTime(use.used_at, zone)}` : "A lesson";
  if (!use.returned) return `${lesson}: 1 credit used.`;
  if (use.returned_to !== "balance") {
    const when = use.returned_at ? ` ${barnTime(use.returned_at, zone)}` : "";
    return `${lesson}: reopened${when} after the credits expired, so the credit was ${use.returned_to === "forfeited"
      ? "forfeited" : "set aside for a refund"}, not returned.`;
  }
  return use.returned_at ? `${lesson}: credit returned ${barnTime(use.returned_at, zone)}, when the lesson was reopened.`
    : `${lesson}: credit returned when the lesson was reopened.`;
}

function lateCancelLine(use, zone) {
  const what = use.lesson_start ? `Late cancel of the lesson on ${barnTime(use.lesson_start, zone)}`
    : use.used_at ? `Late cancel ${barnTime(use.used_at, zone)}` : "A late cancel";
  if (!use.returned) return `${what}: 1 credit used.`;
  const when = use.returned_at ? ` ${barnTime(use.returned_at, zone)}` : "";
  if (use.returned_to === "balance") return `${what}: credit given back by the trainer${when}.`;
  return `${what}: given back by the trainer${when} after the credits expired, so the credit was ${use.returned_to === "forfeited"
    ? "forfeited" : "set aside for a refund"}, not returned.`;
}

export default function PackageCreditHistory({ purchase, testId, className = "" }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const uses = purchase?.credit_uses;
  const removals = purchase?.credit_removals === undefined ? [] : purchase.credit_removals;
  if (!validCreditUses(uses) || !validUnlisted(purchase.unlisted_credits) || !Array.isArray(removals)
    || !removals.every(isRemoval)) return null;
  if (uses.length === 0 && removals.length === 0) return null;
  const unlisted = purchase.unlisted_credits || 0;
  const returned = uses.filter((use) => use.returned_to === "balance").length;
  const forfeited = uses.filter((use) => use.returned_to === "forfeited").length;
  const refund = uses.filter((use) => use.returned_to === "refund_due").length;
  const spent = uses.length - returned - forfeited - refund + unlisted;
  const removed = removals.reduce((sum, r) => sum + r.credits, 0);
  // One list in time order: a use by when its lesson was marked delivered, a removal by when it was made.
  const lines = [...uses.map((use, i) => ({ at: use.used_at || "", key: `use-${use.lesson_id}-${i}`, text: creditLine(use, purchase.barn_timezone) })),
    ...removals.map((r, i) => ({ at: r.at, key: `removed-${i}`, text: removalLine(r, purchase.barn_timezone) }))]
    .sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0));
  return (
    <div className={`mt-1 text-sm ${className}`.trim()} data-testid={testId}>
      <button type="button" aria-expanded={open} aria-controls={listId} onClick={() => setOpen((shown) => !shown)}
        className="text-[color:var(--es-text)] underline underline-offset-2">Credit History</button>
      <span className="text-equine-inkMuted"> · {spent} credit{spent === 1 ? "" : "s"} used{returned ? `, ${returned} returned` : ""}{forfeited ? `, ${forfeited} forfeited` : ""}{refund ? `, ${refund} set aside for a refund` : ""}{removed ? `, ${removed} removed` : ""}</span>
      {open && (
        <ul id={listId} className="mt-1 space-y-0.5 text-equine-inkMuted">
          {unlisted > 0 && <li>{unlisted} credit{unlisted === 1 ? "" : "s"} used before uses were listed.</li>}
          {lines.map((line) => <li key={line.key}>{line.text}</li>)}
        </ul>
      )}
    </div>
  );
}
