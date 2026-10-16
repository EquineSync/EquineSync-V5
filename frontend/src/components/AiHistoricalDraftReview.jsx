import React, { useState } from "react";
import { api } from "../lib/api";
import { operationError, useOperationalContext } from "../hooks/useOperationalRecovery";

function ReadOnlyValues({ value, prefix = "" }) {
  if (!value || typeof value !== "object") return null;
  return <dl className="space-y-1 text-sm break-words">{Object.entries(value).map(([key, item]) => {
    const label = `${prefix}${key}`.replace(/_/g, " ");
    return item && typeof item === "object"
      ? <div key={key}><dt className="font-semibold">{label}</dt><dd className="pl-3"><ReadOnlyValues value={item} /></dd></div>
      : <div key={key}><dt className="inline font-semibold">{label}: </dt><dd className="inline">{item === null || item === "" ? "Not entered" : String(item)}</dd></div>;
  })}</dl>;
}

export default function AiHistoricalDraftReview({ draft }) {
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const scope = useOperationalContext(() => { setResult(null); setError(""); setBusy(false); });
  const load = async () => {
    const current = scope.capture();
    if (!current() || busy) return;
    setBusy(true); setError(""); setResult(null);
    try {
      const { data } = await api.get(`/recovery-drafts/${draft.draft_id}/ai-history`, scope.requestConfig);
      if (!current()) return;
      if (data.draft_id !== draft.draft_id || data.record_id !== draft.record_id || data.source_version !== draft.source_version ||
          data.historical !== true || data.read_only !== true || data.unconfirmed !== true) throw new Error("This historical draft could not be verified.");
      setResult(data);
    } catch (failure) { if (current()) setError(operationError(failure, "Historical input is unavailable in this context.")); }
    finally { if (current()) setBusy(false); }
  };
  if (scope.locked) return null;
  return <section className="mb-3 rounded-lg border border-equine-cloud p-3" data-testid={`ai-history-${draft.draft_id}`}>
    <h3 className="font-semibold">Historical unconfirmed draft</h3>
    <p className="text-sm text-equine-inkMuted">Read only. These suggestions and your saved edits belong to an earlier version. Review the current suggestions separately before any official save.</p>
    <p className="text-xs break-all my-2">Previous source version: {draft.source_version}</p>
    {!result && <button type="button" className="btn-secondary" disabled={busy} onClick={load}>View historical unconfirmed draft</button>}
    {error && <p role="alert">{error}</p>}
    {result && <div data-testid={`ai-history-content-${draft.draft_id}`} className="mt-3 space-y-3">
      {result.original_output_available ? <div><h4 className="font-semibold">Original suggestions</h4><ReadOnlyValues value={result.original_output?.draft_result} /></div>
        : <p>The original generated values were not retained for this older draft. Your saved edits below remain available.</p>}
      <div><h4 className="font-semibold">Your saved edits</h4><ReadOnlyValues value={result.private_input?.candidateEdits} /></div>
      <div><h4 className="font-semibold">Your note</h4><p className="whitespace-pre-wrap break-words text-sm">{result.private_input?.reviewNote || "No note entered"}</p></div>
      <button type="button" className="btn-secondary" onClick={() => setResult(null)}>Close historical view</button>
    </div>}
  </section>;
}
