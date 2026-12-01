import React from "react";

export default function HeldInstructionsCheck({ reviews }) {
  if (!reviews?.unchecked) return null;
  return (
    <div role="alert" data-testid="instruction-reviews-unchecked"
      className="mb-4 text-equine-clay text-[13px] py-2 flex items-center gap-3 flex-wrap">
      <span>Held instructions could not be checked.</span>
      <button type="button" className="btn-secondary min-h-[44px]" onClick={reviews.reload}
        disabled={reviews.retrying} aria-busy={reviews.retrying || undefined}>
        {reviews.retrying ? "Trying again…" : "Try again"}
      </button>
    </div>
  );
}
