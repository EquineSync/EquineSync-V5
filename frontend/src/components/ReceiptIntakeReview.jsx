import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, subscribeAuthorityChanges } from "../lib/api";
import { sha256Hex } from "../lib/uploads";
import { typeLabel } from "../lib/inboxGmail";

export default function ReceiptIntakeReview({ sourceId, sourceType, manualSourceId, onManualSelected, onConfirmed }) {
  const [review, setReview] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const running = useRef(false);
  const source = useRef(sourceId);
  const manual = useRef(manualSourceId ?? null);
  const clear = useCallback(() => {
    generation.current += 1;
    running.current = false;
    setReview(null); setError(""); setBusy(false);
  }, []);
  useLayoutEffect(() => {
    const selected = manualSourceId ?? null;
    // The parent also retains selections made here. Its echo belongs to the same comparison.
    if (source.current === sourceId && manual.current === selected) return;
    source.current = sourceId;
    manual.current = selected;
    clear();
  }, [sourceId, manualSourceId, clear]);
  useEffect(() => {
    const unsubscribe = subscribeAuthorityChanges?.(() => { manual.current = null; clear(); });
    return () => { generation.current += 1; unsubscribe?.(); };
  }, [clear]);
  const path = "/ai/receipt-intake/" + encodeURIComponent(sourceId);
  async function perform(action) {
    if (running.current) return;
    const epoch = generation.current;
    const current = () => epoch === generation.current;
    running.current = true; setBusy(true); setError("");
    try { await action(current); }
    catch { if (current()) { setReview(null); setError("This receipt review is unavailable. Open it again."); } }
    finally { if (current()) { running.current = false; setBusy(false); } }
  }
  async function propose(current, manualId) {
    const { data } = await api.get(path, { params: manualId ? { manual_source_id: manualId } : {} });
    if (current()) setReview(data);
  }
  function compareFile(file) {
    if (!file) return;
    perform(async (current) => {
      const digest = await sha256Hex(file);
      if (!current()) return;
      if (!digest) throw new Error();
      const { data } = await api.post("/ai/draft-jobs/upload-intents", {
        source_type: sourceType, filename: file.name, mime_type: "application/pdf", byte_size: file.size,
      });
      if (!current()) return;
      const put = await fetch(data.upload.url, { method: "PUT", headers: data.upload.headers, body: file });
      if (!current()) return;
      if (!put.ok) throw new Error();
      await api.post("/ai/draft-jobs/upload-intents/" + encodeURIComponent(data.source.id) + "/confirm", {
        source_id: data.source.id, byte_size: file.size, sha256: digest,
      });
      if (current()) { manual.current = data.source.id; onManualSelected?.(data.source.id); await propose(current, data.source.id); }
    });
  }
  return <section aria-label="Receipt destination review">
    {error && <p role="alert">{error}</p>}
    {error && manual.current && <button type="button" disabled={busy} onClick={() => perform(async current => {
      manual.current = null; onManualSelected?.(null); await propose(current, null);
    })}>Review without the previous manual selection</button>}
    {!review ? <button type="button" disabled={busy} onClick={() => perform(current => propose(current, manual.current))}>Review receipt destination</button> : <>
      <p>Proposed barn: {review.barn_name} ({review.choice.barn_id})</p>
      <p>Destination: Private AI drafts</p><p>Candidate type: {typeLabel(review.choice.candidate_type)}</p>
      <ul>{review.sources.map(s => <li key={s.id}>{s.origin === "gmail" ? "Gmail attachment" : "Manual upload"} · {s.id}</li>)}</ul>
      <p>{review.comparison === "exact_bytes" ? "Possible duplicate: the stored PDFs have identical content. Both sources are kept."
        : review.comparison === "different_bytes" ? "The stored PDFs have different content. Both sources are kept separately."
        : "No matching manual upload was found."}</p>
      <label>Compare a manual PDF<input type="file" accept="application/pdf,.pdf" disabled={busy}
        onChange={event => compareFile(event.target.files?.[0])} /></label>
      <button type="button" disabled={busy} onClick={() => perform(async current => {
        const { data } = await api.post(path + "/confirm", review.choice);
        if (current()) onConfirmed(data);
      })}>Confirm receipt destination</button>
      <button type="button" disabled={busy} onClick={() => setReview(null)}>Cancel receipt review</button>
    </>}
  </section>;
}
