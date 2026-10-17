import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

export function AiPersistenceDisclosure() {
  return <p className="text-[13px] text-equine-inkMuted leading-relaxed mb-4">
    New AI requests ask OpenAI not to store the response for later API retrieval.
    Provider abuse-monitoring retention may still apply. Temporary provider PDF
    files are tracked separately. Your private EquineSync drafts and source files
    remain subject to their own retention rules; cleanup does not erase them.
  </p>;
}

const messages = {
  not_recorded: "Provider file cleanup was not recorded for this job. No deletion is confirmed.",
  not_applicable: "No temporary provider File was used for this request.",
  upload_outcome_unknown: "The provider upload outcome is unknown. Cleanup cannot proceed without its verified file identity; support review is needed.",
  in_use: "The temporary provider PDF file is in use or its extraction outcome needs review. Cleanup is not yet available.",
  cleanup_pending: "Provider file cleanup is pending. No deletion is confirmed.",
  cleanup_in_progress: "A provider file cleanup attempt has a pending outcome. Check its status before another attempt.",
  confirmed_deleted: "OpenAI acknowledged deletion of this temporary PDF file. This is not independent verification of absence or erasure of all provider retention.",
};

export default function AiProviderPersistence({ job, onUpdated }) {
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");
  const requestId = useRef(null);
  const inFlight = useRef(false);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const cleanup = job.provider_file_cleanup || { status: "not_recorded", retry_allowed: false };
  const status = cleanup.status;

  const perform = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true); setNotice("");
    try {
      let result;
      if (pending || !cleanup.retry_allowed) {
        result = await api.get(`/ai/draft-jobs/${job.id}`);
      } else {
        requestId.current = requestId.current || `cleanup_${globalThis.crypto?.randomUUID?.() || `${Date.now()}_${Math.random().toString(36).slice(2)}`}`;
        setPending(true);
        result = await api.post(`/ai/draft-jobs/${job.id}/provider-file-cleanup`, { request_id: requestId.current });
      }
      if (!active.current) return;
      const current = result?.data?.job;
      if (current?.id !== job.id || !current.provider_file_cleanup) throw new Error("Unverified cleanup response");
      onUpdated(current);
      // A fresh private job read is the authority after an unknown response.
      // A recorded expired attempt can release an explicit new retry only when
      // the server allows it. A missing receipt still holds the original key.
      const refreshed = current.provider_file_cleanup;
      const receipt = refreshed.attempts?.find((row) => row.request_id === requestId.current);
      const recordedExpiredAttempt = refreshed.status === "cleanup_in_progress" &&
        refreshed.retry_allowed === true && (!requestId.current || Boolean(receipt));
      const held = refreshed.status !== "confirmed_deleted" && !recordedExpiredAttempt && (
        refreshed.status === "cleanup_in_progress" ||
        (requestId.current && (!receipt || receipt.outcome === "pending"))
      );
      setPending(Boolean(held));
      if (!held) requestId.current = null;
      setNotice("Cleanup status refreshed. No extraction or official save was requested.");
    } catch (_) {
      if (!active.current) return;
      setPending(true);
      setNotice("Cleanup outcome could not be confirmed. Check the job status before requesting another attempt.");
    } finally {
      inFlight.current = false;
      if (active.current) setBusy(false);
    }
  };

  const visibleCheck = pending || ["cleanup_pending", "cleanup_in_progress", "in_use", "upload_outcome_unknown"].includes(status);
  return <section className="mb-4 rounded-lg border border-equine-cloud p-3 text-[12.5px]" aria-label="Provider persistence and cleanup">
    {job.provider_persistence_policy !== "responses-store-false-v1" && <p>Response storage policy was not recorded for this earlier job.</p>}
    <p>{messages[status] || "Provider cleanup status is unavailable. No deletion is confirmed."}</p>
    {cleanup.attempt_count > 0 && <p>Cleanup attempts: {cleanup.attempt_count} of {cleanup.attempt_limit}.</p>}
    {status === "cleanup_pending" && cleanup.attempt_count >= cleanup.attempt_limit && <p>The cleanup attempt limit is reached. Support review is needed.</p>}
    {visibleCheck && <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={perform}>
      {busy ? "Checking cleanup..." : pending || !cleanup.retry_allowed ? "Check cleanup status" : "Retry provider file cleanup"}
    </button>}
    {notice && <p role="status" className="mt-2">{notice}</p>}
  </section>;
}
