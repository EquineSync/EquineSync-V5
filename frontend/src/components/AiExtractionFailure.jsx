import React from "react";

const FAILURE_COPY = Object.freeze({
  provider_refused: "The provider declined to prepare this suggestion.",
  provider_incomplete: "The provider returned an incomplete suggestion.",
  provider_output_invalid: "The returned suggestion could not be validated.",
  provider_rate_limited: "The AI provider is busy and did not take this request.",
  provider_unavailable: "The AI provider is not available to this service right now.",
  source_mismatch: "The stored file does not match the upload that was confirmed, so it was not sent to the AI provider.",
});

export function extractionFailureMessage(job) {
  // A category must never downgrade a retained unknown result into retry advice.
  if (job?.status === "extraction_outcome_unknown") return "The provider may have accepted this request, but its outcome is unknown. Keep the original request and check its receipt; do not request another extraction.";
  if (job?.status !== "extraction_failed") return null;
  const category = typeof job.failure_category === "string" ? job.failure_category : "";
  return Object.prototype.hasOwnProperty.call(FAILURE_COPY, category)
    ? FAILURE_COPY[category] : "The recorded extraction failed.";
}

export default function AiExtractionFailure({ job }) {
  const message = extractionFailureMessage(job);
  if (!message) return null;
  return <div className="my-3 rounded-lg border border-equine-clay/30 p-3 text-sm" role="note" data-testid={`ai-extraction-failure-${job.id}`}>
    <p>{message}</p>
    {job.status === "extraction_failed" && <>
      <p>No usable suggestion is available; this extraction did not save official records.</p>
      <p>For manual entry, keep the original source and enter verified details in the usual record screen available to your role. If that screen is unavailable, ask a facility manager for help.</p>
      <p>Creating another extraction is a new request and may use additional AI allowance. Nothing is retried automatically.</p>
    </>}
  </div>;
}
