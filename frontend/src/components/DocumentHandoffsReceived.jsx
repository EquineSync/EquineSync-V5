import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, activeBarn, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { openProtectedFile } from "../lib/openProtectedFile";

// FF-26-R006, the recipient's side: documents a provider handed to this person, with what they are for
// (GET /me/document-handoffs, core/provider_document_handoffs.py). Nothing shows until the server answers with a list:
// where the switch is off it answers 404, and a read that fails for another reason cannot tell, so it shows nothing
// either. With horseId, only that horse's handoffs show; none shows nothing.
// The server lists a handoff only while the provider has not withdrawn it, the horse is still in the barn the handoff
// was made in, and this person is still its owner, its trainer or that barn's admin or manager. It lists only the
// documents in it that can still be opened: one the provider archives is left out.
export const PURPOSE_LABEL = {
  visit_results: "Visit results", certificate: "Certificate", care_instructions: "Care instructions",
  follow_up: "Follow-up", other: "Other",
};
const KIND_LABEL = { vet_report: "Vet report", farrier_report: "Farrier report", lab_result: "Lab result",
  treatment_plan: "Treatment plan", other: "Other" };

const GONE = new Set([401, 403, 404]);
// A refused Open, in this card's words. The server's own sentences speak of drafts, retained bytes and policies, which
// a person handed a document knows nothing of, so they are not shown.
const STORED = "This document's stored file could not be read, so it was not opened. Ask the provider who handed it to you for the file.";
const REFUSED = {
  401: "This document could not be opened.", 403: "This document could not be opened.",
  404: "This document is no longer available to open here.",   // withdrawn, switched off, or no longer this person's
  409: STORED, 422: STORED,                                    // the stored file is incomplete, fails its check or waits on a policy
  503: "This document cannot be opened right now. Try again later.",
};
const refusedWords = (err) => (!err?.response
  ? "No answer came back, so the document was not opened. Check your connection and try again."
  : REFUSED[err.response.status] || "This document could not be opened. Try again.");
// A file is asked for as a blob (lib/openProtectedFile), so the body of a refused Open arrives as one. The stored
// file's reader refuses with { detail: { code, message } } (core/input_recovery.fail); a route refuses with a sentence.
// Only a 404 needs telling apart: the handoff's own 404 means it changed, the reader's means the stored file is gone
// while the handoff still lists the document.
const readerRefused = (err) => new Promise((resolve) => {
  const body = err?.response?.data;
  if (!(body instanceof Blob)) { resolve(Boolean(body?.detail?.code)); return; }
  const file = new FileReader();
  file.onload = () => { try { resolve(Boolean(JSON.parse(file.result)?.detail?.code)); } catch (unreadable) { resolve(false); } };
  file.onerror = () => resolve(false);
  file.readAsText(body);
});

export default function DocumentHandoffsReceived(props) {
  const { user } = useAuth() || {};
  return <Received key={JSON.stringify([user?.id, activeBarn.get(), props.horseId || ""])} {...props} />;
}

function Received({ horseId, testid = "document-handoffs-received", className = "" }) {
  const [items, setItems] = useState(null);
  const [stale, setStale] = useState(false);   // shown, but the last read of the list failed
  const [opening, setOpening] = useState(null);   // the document being read, as "handoff:document". One at a time.
  const scope = useOperationalContext(() => { setItems(null); setStale(false); });
  const { capture, requestConfig } = scope;
  // An Open refused with 404 reads the list again, and Open is offered again while that read is out, so two reads
  // can be out together and answer in either order. Only the latest read's answer or failure is used.
  const latest = useRef(0);
  const load = useCallback(async () => {
    const mine = ++latest.current;
    const current = capture();
    try {
      const { data } = await api.get("/me/document-handoffs", requestConfig);
      if (!current() || mine !== latest.current) return;
      if (Array.isArray(data?.items)) { setItems(data.items); setStale(false); }
    } catch (err) {
      // Switched off, or no longer this person's to read: nothing shows. Any other failure keeps what is shown, marked.
      if (!current() || mine !== latest.current) return;
      if (GONE.has(err?.response?.status)) setItems(null);
      else setStale(true);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  // While a document is being read every Open is disabled, so a second press sends nothing.
  const open = async (handoff, doc) => {
    const current = capture();
    setOpening(`${handoff.id}:${doc.id}`);
    try {
      await openProtectedFile(
        `/me/document-handoffs/${encodeURIComponent(handoff.id)}/documents/${encodeURIComponent(doc.id)}/download`,
        doc.filename, { requestConfig, current });
    } catch (err) {
      const status = err?.response?.status;
      const fileGone = status === 404 && await readerRefused(err);
      if (!current()) return;   // the person or barn changed, during the read or while its answer was being read
      toast.error(fileGone ? STORED : refusedWords(err));
      // Only these answers mean the handoff, or this person's place in it, may have changed. The reader's own 404 does
      // not: the handoff still lists the document, so reading the list again would show the same.
      if (GONE.has(status) && !fileGone) load();
    } finally {
      setOpening(null);
    }
  };

  const shown = (items || []).filter((row) => !horseId || row.horse_id === horseId);
  if (!shown.length) return null;
  return (
    <section className={`rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-4 ${className}`} data-testid={testid}>
      <div className="label-eyebrow">Documents handed to you</div>
      <p className="text-[12.5px] text-equine-inkMuted mt-1">
        Documents a provider chose to hand to you, with what they are for. A handoff stays here only while the provider
        keeps it, the horse is still at the barn it was at when the handoff was made, and you are still the horse's
        owner, its trainer or an admin or manager of that barn. A document the provider archives can no longer be opened.
      </p>
      {stale ? (
        <p role="status" className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`${testid}-stale`}>
          This may be out of date: it could not be read again.
        </p>
      ) : null}
      <ul className="mt-3 grid gap-3">
        {shown.map((handoff) => (
          <li key={handoff.id} data-testid={`${testid}-${handoff.id}`}>
            <div className="text-equine-ink text-[13.5px]">
              {PURPOSE_LABEL[handoff.purpose] || "Documents"}
              {handoff.purpose_note ? `: ${handoff.purpose_note}` : ""}
            </div>
            <div className="text-[12.5px] text-equine-inkMuted">
              From {handoff.provider_name || "a provider"}
              {horseId ? "" : ` · ${handoff.horse_name || "a horse"}`} · {fmtDate(handoff.created_at)}
            </div>
            {handoff.documents?.length ? (
              <ul className="mt-1 grid gap-1">
                {handoff.documents.map((doc) => (
                  <li key={doc.id} className="flex items-center justify-between gap-3 text-[13px]">
                    <span className="text-equine-ink min-w-0 truncate">
                      {doc.title || doc.filename || "Document"}
                      <span className="text-equine-inkMuted"> · {KIND_LABEL[doc.kind] || "Document"}</span>
                    </span>
                    <button type="button" className="btn-secondary text-[12px] shrink-0" onClick={() => open(handoff, doc)}
                      disabled={opening !== null} data-testid={`${testid}-open-${handoff.id}-${doc.id}`}>
                      {opening === `${handoff.id}:${doc.id}` ? "Opening…" : "Open"}
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-[12.5px] text-equine-inkMuted mt-1" data-testid={`${testid}-none-${handoff.id}`}>
                The documents in this handoff can no longer be opened.
              </p>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
