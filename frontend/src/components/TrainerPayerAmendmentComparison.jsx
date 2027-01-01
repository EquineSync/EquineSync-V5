import React from "react";

const labels = {
  price_cents: "Service amount", currency: "Currency", cadence: "Payment frequency", allowance_count: "Included allowance count",
  allowance_unit: "Allowance description", allowance_period: "Allowance period", proration_method: "Partial-period method",
  custom_count: "Partial-period count", group_lesson_quarters: "Group lesson rate (quarter units)",
};
const storedTerm = (v, key) => key === "proration_method" ? (v[key] ?? "by_day") : v[key];
const amount = (cents, currency) => Number.isSafeInteger(cents) ? `${(cents / 100).toFixed(2)} ${currency}` : "Not recorded";
const termText = (v, key) => key === "price_cents" ? amount(v.price_cents, v.currency)
  : String(storedTerm(v, key) ?? "Not recorded").replaceAll("_", " ");
const dates = v => `${v.effective_from} ${v.effective_through ? `through ${v.effective_through}` : "onward"}`;

function matches(side, v) {
  return side?.terms && side.version === v.version && side.effective_from === v.effective_from
    && (side.effective_through ?? null) === (v.effective_through ?? null)
    && Object.keys(labels).every(key => side.terms[key] === storedTerm(v, key));
}

export default function TrainerPayerAmendmentComparison({ agreement, proposed, payerId }) {
  const review = agreement.amendment_comparison;
  if (!payerId || agreement.status !== "active" || proposed.status !== "pending" || proposed.payer_user_id !== payerId
      || !matches(review?.proposed, proposed)) return null;
  const current = agreement.versions.find(v => v.version === review.current?.version && v.version < proposed.version
    && v.status === "accepted" && v.payer_user_id === payerId);
  if (!current || !matches(review.current, current)) return null;
  const keys = Object.keys(labels).filter(key => storedTerm(current, key) != null || storedTerm(proposed, key) != null);
  const price = v => amount(v.pricing_disclosure?.quote?.buyer_price_cents, v.currency);
  const bookedCount = review.booked_lesson_count;
  return <>
    <table className="my-3 text-left">
      <caption>Agreement changes</caption>
      <thead><tr><th scope="col">Term</th><th scope="col">Current version {current.version}</th><th scope="col">Proposed version {proposed.version}</th></tr></thead>
      <tbody>
        <tr><th scope="row">Effective dates</th><td>{dates(current)}</td><td>{dates(proposed)}</td></tr>
        {keys.map(key => <tr key={key}><th scope="row">{labels[key]}</th><td>{termText(current, key)}</td><td>{termText(proposed, key)}</td></tr>)}
        <tr><th scope="row">Regular payment price including the platform service fee</th><td>{price(current)}</td><td>{price(proposed)}</td></tr>
      </tbody>
    </table>
    {Number.isSafeInteger(bookedCount) && bookedCount >= 0 && (
      <p>{bookedCount} booked {bookedCount === 1 ? "lesson" : "lessons"} within the proposed dates.</p>
    )}
    {keys.every(key => storedTerm(current, key) === storedTerm(proposed, key)) && <p>The compared terms are unchanged.</p>}
  </>;
}
