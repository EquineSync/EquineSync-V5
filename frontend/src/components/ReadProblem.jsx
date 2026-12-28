import React from "react";

// FF-01-R006: what a widget says when its read didn't answer, in the care screens' words (FF-10-R009). A refusal
// (403/404, see lib/readFailure) is said neutrally, with no reason and no Try again. Anything else is a failed read: it
// never reads as empty, and offers Try again. `stale` is a failed refresh of a list that is still shown. While a retry
// is in flight (`retrying`) the words stay, because nothing new is known yet, and the button says so and waits.
// `unshown` is a widget that broke while drawing (WidgetBoundary, G-172): its read is not known to have failed, so it
// says only that it could not be shown, with the same Try again and the same testid as a failed read.
export default function ReadProblem({ kind, what, testid, onRetry, stale = false, retrying = false }) {
  if (kind === "refused") {
    return (
      <div role="status" className="text-equine-inkMuted text-sm py-2" data-testid={`${testid}-read-refused`}>
        {what} aren't available to you.
      </div>
    );
  }
  return (
    <div role="alert" className="text-equine-clay text-sm py-2 flex items-center gap-3 flex-wrap" data-testid={`${testid}-read-${stale ? "stale" : "failed"}`}>
      <span>{kind === "unshown" ? `${what} could not be shown. Try again.`
        : stale ? `${what} could not be refreshed, so this list may be out of date.`
        : `${what} could not be loaded. Check your connection before assuming there are none.`}</span>
      {onRetry && (
        <button type="button" className="btn-secondary min-h-[44px]" onClick={onRetry} disabled={retrying} aria-busy={retrying || undefined}>
          {retrying ? "Trying again…" : "Try again"}
        </button>
      )}
    </div>
  );
}

// The common shape: refused, loading, failed before any answer, or the answer (with a stale note if a refresh failed).
export function ReadRows({ answered, failed, pending = false, what, testid, onRetry, empty, isEmpty, children }) {
  if (failed === "refused") return <ReadProblem kind="refused" what={what} testid={testid} />;
  if (!answered) {
    return failed ? <ReadProblem kind="failed" what={what} testid={testid} onRetry={onRetry} retrying={pending} />
      : <div role="status" className="text-equine-inkMuted text-sm py-2" data-testid={`${testid}-loading`}>Loading…</div>;
  }
  return (
    <>
      {failed && <ReadProblem kind="failed" stale what={what} testid={testid} onRetry={onRetry} retrying={pending} />}
      {isEmpty ? empty : children}
    </>
  );
}
