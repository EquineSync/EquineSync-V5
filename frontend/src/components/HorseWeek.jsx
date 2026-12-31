import React, { useCallback, useState } from "react";
import CitedSummary, { useSummaryOffered } from "./CitedSummary";

// FF-38-R011, Owner O1 (AI_FEATURES=assistant_horse_week): an optional, private
// summary of the horse's last seven days from what the owner already sees.
// Shown only where the server offers it (paid owner, barn or trainer plan, B26c/B26d; the owner's own
// horse). It always carries the not-medical-advice notice, and a point drawn
// from a health record says so beside it (founder B25).
// The caption's name is for this screen only (ctx.shown): what is sent to the AI says "the horse" when a young
// rider at the barn shares a word of it.
export default function HorseWeek({ horseId }) {
  const offered = useSummaryOffered("horse-week", Boolean(horseId));
  // A lessee or a removed custodian may reach this page without owning the horse:
  // then the panel is absent rather than a dead end.
  const [unavailable, setUnavailable] = useState(false);
  const hide = useCallback(() => setUnavailable(true), []);
  if (!offered || unavailable) return null;
  return (
    <section className="rounded-xl border border-equine-hairline bg-equine-card p-5 space-y-2" data-testid="owner-horse-week">
      <h2 className="font-display text-2xl">AI Week Summary</h2>
      <CitedSummary kind="horse-week" subject={horseId} prepareLabel="Summarise the week" onUnavailable={hide}
        describe={(ctx) => `A private summary of ${ctx.shown?.horse || ctx.scope?.horse || "your horse"}'s last ${ctx.scope?.days || 7} days, from records you can already see.`} />
    </section>
  );
}
