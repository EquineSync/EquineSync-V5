import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

// FF-30-R012 (AI_FEATURES=agreement_explanation): a template's stored agreement
// text as immutable, hashed versions, and an AI explanation of one version that
// cites it and is a review aid, not legal advice. With the switch off the
// versions read is 404 and the card renders nothing.
export const LABEL = "A review aid, not legal advice";
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = () => `explain-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const short = (hash) => String(hash || "").slice(0, 12);

export default function AgreementTextCard({ template }) {
  const [history, setHistory] = useState(null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [shown, setShown] = useState(null);
  const [explanation, setExplanation] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  // The same version asked again after a lost answer keeps its request id.
  const attempt = useRef({ key: "", id: "" });

  const load = useCallback(() => api.get(`/document-signatures/templates/${encodeURIComponent(template.id)}/texts`)
    .then(({ data }) => setHistory(data)).catch(() => setHistory(null)), [template.id]);
  useEffect(() => { load(); }, [load]);
  if (!history) return null;

  const versions = history.versions || [];
  const failing = history.failing_version_ids || [];

  const save = async () => {
    setBusy(true); setMessage("");
    try {
      const body = { text: draft, expected_latest_version: history.latest_version };
      if (failing.length) body.supersede_failed_version_id = failing[0];
      await api.post(`/document-signatures/templates/${encodeURIComponent(template.id)}/texts`, body);
      setDraft(""); setShown(null); setExplanation(null);
      await load();
    } catch (err) {
      setMessage(refusalText(err, "The text was not saved."));
      await load();
    } finally { setBusy(false); }
  };

  const read = async (version) => {
    setMessage(""); setExplanation(null);
    try {
      const { data } = await api.get(`/document-signatures/agreement-texts/${encodeURIComponent(version.id)}`);
      setShown(data);
    } catch (err) { setShown(null); setMessage(refusalText(err, "This version could not be read.")); }
  };

  const explain = async (version) => {
    setBusy(true); setMessage(""); setExplanation(null);
    const key = `${version.id}:${version.sha256}`;
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    const requestId = attempt.current.id;
    try {
      await api.post("/ai/agreement-explanations/prepare", { request_id: requestId, version_id: version.id, sha256: version.sha256 });
      const { data } = await api.get(`/ai/agreement-explanations/create-receipts/${encodeURIComponent(requestId)}`);
      if (!ready(data.job)) {
        if (String(data.job?.status || "").includes("failed")) attempt.current = { key: "", id: "" };
        setMessage("The explanation is not ready, or could not be prepared. The stored text is the agreement.");
        return;
      }
      attempt.current = { key: "", id: "" };
      setExplanation(data);
    } catch (err) {
      setMessage(refusalText(err, "No explanation was prepared. The stored text is the agreement."));
    } finally { setBusy(false); }
  };

  return (
    <div className="mt-2 border-t border-equine-hairline pt-2" data-testid={`agreement-text-${template.id}`}>
      <button type="button" className="text-[12.5px] underline text-equine-ink" onClick={() => setOpen(!open)}
        data-testid="agreement-text-toggle">
        Agreement text · {versions.length ? `version ${history.latest_version}` : "none stored"}
      </button>
      {open && (
        <div className="mt-2 space-y-2 text-[12.5px]">
          {failing.length > 0 && (
            <div className="text-equine-clay" data-testid="agreement-text-failing">
              A stored version fails its check and is not used. Adding a version supersedes it.
            </div>
          )}
          {versions.map((version) => (
            <div key={version.id} className="flex flex-wrap items-center gap-2" data-testid={`agreement-version-${version.version}`}>
              <span>Version {version.version} · {short(version.sha256)}</span>
              <span>{version.hash_verified ? "hash verified" : "fails its check"}</span>
              {version.hash_verified && (
                <>
                  <button type="button" className="underline" onClick={() => read(version)}>Read</button>
                  <button type="button" className="underline" disabled={busy} onClick={() => explain(version)}
                    data-testid={`agreement-explain-${version.version}`}>Explain ({LABEL.toLowerCase()})</button>
                </>
              )}
            </div>
          ))}
          {shown && !explanation && (
            <div data-testid="agreement-text-shown">
              <div className="text-equine-inkMuted">Version {shown.version} · {short(shown.sha256)}</div>
              <pre className="whitespace-pre-wrap rounded-lg bg-equine-soft/55 p-2">{shown.text}</pre>
            </div>
          )}
          {explanation && (
            <div className="rounded-lg border border-equine-hairline p-2" data-testid="agreement-explanation">
              <div className="font-medium" data-testid="agreement-explanation-label">{explanation.label}</div>
              <div className="text-equine-inkMuted">
                Explains stored version {explanation.cites.version} ({short(explanation.cites.sha256)}). It is not legal advice and
                does not accept, sign, amend or waive anything; the stored text is the agreement.
              </div>
              <ol className="list-decimal pl-5 mt-1 space-y-1">
                {explanation.explanation.points.map((point, n) => (
                  <li key={n}>
                    {point.text}
                    {point.quotes.map((quote) => (
                      <blockquote key={quote.id} className="text-equine-inkMuted pl-2 border-l">{quote.id}: {quote.text}</blockquote>
                    ))}
                    {point.unclear.map((item) => <div key={item} className="text-equine-inkMuted">Unclear: {item}</div>)}
                  </li>
                ))}
              </ol>
              {explanation.explanation.dropped_uncited_points > 0 && (
                <div className="text-equine-inkMuted">{explanation.explanation.dropped_uncited_points} point(s) left out: they cited nothing in this version.</div>
              )}
            </div>
          )}
          <textarea className="w-full rounded-lg border border-equine-hairline p-2" rows={4} value={draft}
            onChange={(e) => setDraft(e.target.value)} placeholder="The exact agreement text this template sends for signature"
            data-testid="agreement-text-draft" />
          <button type="button" className="btn-secondary" disabled={busy || !draft.trim()} onClick={save} data-testid="agreement-text-save">
            {failing.length ? "Add a version superseding the failed one" : `Add as version ${history.latest_version + 1}`}
          </button>
          {message && <div role="status" data-testid="agreement-text-message">{message}</div>}
        </div>
      )}
    </div>
  );
}
