import React, { useCallback, useState } from "react";
import CitedSummary, { useSummaryOffered } from "./CitedSummary";

// FF-38-R011, Barn Operations B4 (AI_FEATURES=assistant_shift_changes): an optional,
// private summary for barn managers of the recorded feed, hay and turnout changes
// since the start of yesterday. Each point names its records; nothing is changed or
// sent, and it is not feeding advice. Absent unless the server offers it.
export default function ShiftChangesCard() {
  const offered = useSummaryOffered("shift-changes");
  const [unavailable, setUnavailable] = useState(false);
  const hide = useCallback(() => setUnavailable(true), []);
  if (!offered || unavailable) return null;
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2 mb-6" data-testid="shift-changes">
      <div className="label-eyebrow-muted">Feed and turnout changes (AI summary, optional)</div>
      <CitedSummary kind="shift-changes" prepareLabel="Summarise the changes" onUnavailable={hide}
        describe={(ctx) => `A private list of the recorded feed, hay and turnout changes since ${ctx.scope?.barn_day || "yesterday"}.`} />
    </section>
  );
}
