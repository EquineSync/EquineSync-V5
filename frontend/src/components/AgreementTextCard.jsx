import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

// FF-30-R012 (AI_FEATURES=agreement_explanation): a template's stored agreement
// text as immutable, hashed versions, and an AI explanation of one version that
// cites it and is a review aid, not legal advice. With the switch off the
// versions read is 404 and the card renders nothing.
export const LABEL = "A review aid, not legal advice";
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
// Only a job still running may be asked about again under the same request id.
const settled = (job) => job?.status !== "running";
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = () => `explain-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const short = (hash) => String(hash || "").slice(0, 12);
const NOT_REFRESHED = "The stored versions could not be refreshed. Try again shortly.";

export default function AgreementTextCard({ template, refreshKey = 0 }) {
  const [history, setHistory] = useState(null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [shown, setShown] = useState(null);
  const [explanation, setExplanation] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  // Each version asked again after a lost answer keeps its own request id.
  const attempts = useRef({});

  // FF-30-R005 PR A: while sending is on, FormsSignatures refreshes this card on each list load (refreshKey), so the
  // version a send names can be reviewed here. A refresh never changes the versions shown while a draft is being
  // written: the draft is saved against the versions its author saw (add_version refuses it if they are no longer the
  // latest), and the card says it may be out of date until the draft is saved or cleared, when the refresh is made.
  // A refresh that hides the card (switched off, 403/404) drops the draft, and says so if the card comes back. Only a
  // read newer than the one shown is applied. With refreshKey 0 (sending off) the card reads as it always has.
  const reads = useRef(0);
  const shownRead = useRef(0);    // the newest read whose result is shown (its versions, or the card hidden)
  const missedRead = useRef(0);   // the newest refresh not shown because a draft was being written
  const failedRead = useRef(0);   // the newest read that failed (its words stay until a newer read is shown)
  const drafting = useRef(false);
  drafting.current = history !== null && draft.trim() !== "";   // a hidden card holds nothing to keep still
  const draftingNow = drafting.current;
  const [missed, setMissed] = useState(false);
  // Set only when a hide drops a draft; it stays until its author writes or saves again. A hide while a save is in
  // flight waits for the save: stored, nothing was lost; refused, the draft was.
  const [draftDropped, setDraftDropped] = useState(false);
  const saving = useRef(false);
  const droppedWhileSaving = useRef(false);

  const load = useCallback((refresh = false) => {
    const mine = ++reads.current;
    const missedNow = () => {
      missedRead.current = Math.max(missedRead.current, mine);
      setMissed(true);
    };
    const shown = () => {
      shownRead.current = mine;
      if (mine >= missedRead.current) setMissed(false);
    };
    return api.get(`/document-signatures/templates/${encodeURIComponent(template.id)}/texts`)
      .then(({ data }) => {
        if (mine < shownRead.current) return;
        if (refresh && drafting.current) return missedNow();
        shown();
        if (mine > failedRead.current) setMessage(previous => (previous === NOT_REFRESHED ? "" : previous));
        setHistory(data);
      })
      .catch((err) => {
        if (mine < shownRead.current) return;
        const hides = [403, 404].includes(err?.response?.status);
        // A hide older than a refresh already missed under this draft is not the card's state now.
        if (hides && refresh && drafting.current && mine < missedRead.current) return;
        if (!hides && refresh && drafting.current) return missedNow();
        // Off (404) or not a manager (403) hides the panel; a passing failure keeps what is shown.
        if (hides) {
          // A draft is written against versions the card can no longer show (on main a hidden card never came back).
          const hadDraft = drafting.current;
          shown();
          setHistory(null);
          setDraft("");
          drafting.current = false;   // dropped: a refusal landing before the next render finds no draft being written
          setMessage("");
          if (hadDraft && saving.current) droppedWhileSaving.current = true;
          else if (hadDraft) setDraftDropped(true);
        } else {
          failedRead.current = Math.max(failedRead.current, mine);
          if (mine >= missedRead.current) setMissed(false);
          setMessage(NOT_REFRESHED);
        }
      });
  }, [template.id]);
  useEffect(() => { load(refreshKey !== 0); }, [load, refreshKey]);
  // A refresh missed while drafting is made once the draft is saved or cleared.
  useEffect(() => { if (!draftingNow && missed) load(true); }, [draftingNow, missed, load]);
  if (!history) return null;

  const versions = history.versions || [];
  const failing = history.failing_version_ids || [];

  const save = async () => {
    setBusy(true); setMessage("");
    saving.current = true;
    droppedWhileSaving.current = false;
    try {
      const body = { text: draft, expected_latest_version: history.latest_version };
      if (failing.length) body.supersede_failed_version_id = failing[0];
      await api.post(`/document-signatures/templates/${encodeURIComponent(template.id)}/texts`, body);
      saving.current = false;   // settled: a hide from here on is reported as any other
      // Stored, so not lost, even if a refresh hid the card while this was in flight.
      setDraft(""); setDraftDropped(false); setShown(null); setExplanation(null);
      drafting.current = false;   // stored: a hide landing before the next render finds no draft to drop
      await load();
    } catch (err) {
      saving.current = false;
      setMessage(refusalText(err, "The text was not saved."));
      // Refused after a hide dropped the draft: said, unless a new draft has been begun since.
      if (droppedWhileSaving.current && !drafting.current) setDraftDropped(true);
      await load();
    } finally { saving.current = false; setBusy(false); }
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
    if (!attempts.current[key]) attempts.current[key] = newId();
    const requestId = attempts.current[key];
    try {
      await api.post("/ai/agreement-explanations/prepare", { request_id: requestId, version_id: version.id, sha256: version.sha256 });
      const { data } = await api.get(`/ai/agreement-explanations/create-receipts/${encodeURIComponent(requestId)}`);
      if (settled(data.job)) delete attempts.current[key];  // a finished answer: the next ask is new
      if (!ready(data.job)) {
        setMessage(settled(data.job)
          ? "The explanation could not be prepared. You can ask again; the stored text is the agreement."
          : "The explanation is still being prepared. Ask again shortly; the stored text is the agreement.");
        return;
      }
      setExplanation(data);
    } catch (err) {
      setMessage(refusalText(err, "No explanation was prepared. The stored text is the agreement."));
    } finally { setBusy(false); }
  };

  return (
    <div className="mt-2 border-t border-equine-hairline pt-2" data-testid={`agreement-text-${template.id}`}>
      <button type="button" className="text-[12.5px] underline text-equine-ink" onClick={() => setOpen(!open)} aria-expanded={open}
        data-testid="agreement-text-toggle">
        Agreement text · {versions.length ? `version ${history.latest_version}` : "none stored"}
      </button>
      {draftDropped && (
        <div role="status" className="text-[12.5px] text-equine-ink" data-testid="agreement-text-draft-dropped">
          This card was hidden while you were writing, so your unsaved draft was not kept.
        </div>
      )}
      {missed && (
        <div role="status" className="text-[12.5px] text-equine-ink" data-testid="agreement-text-missed">
          These versions may be out of date: a newer one may have been stored while you were writing. Save or clear your
          draft to see the latest.
        </div>
      )}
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
                  <button type="button" className="underline" onClick={() => read(version)}
                    aria-label={`Read version ${version.version} of ${template.display_name || "this template"}`}>Read</button>
                  <button type="button" className="underline" disabled={busy} onClick={() => explain(version)}
                    aria-label={`Explain version ${version.version} of ${template.display_name || "this template"}: ${LABEL.toLowerCase()}`}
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
              <div className="font-medium" data-testid="agreement-explanation-label">{LABEL}</div>
              <div className="text-equine-inkMuted">
                Explains stored version {explanation.cites.version} (<code title={explanation.cites.sha256}>{short(explanation.cites.sha256)}</code>,
                id {explanation.cites.version_id}). It is not legal advice and does not accept, sign, amend or waive anything; the
                stored text is the agreement.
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
          <textarea aria-label={`New agreement text for ${template.display_name || "this template"}`} className="w-full rounded-lg border border-equine-hairline p-2" rows={4} value={draft}
            onChange={(e) => { setDraft(e.target.value); setDraftDropped(false); }}
            placeholder="The exact agreement text this template sends for signature"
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
