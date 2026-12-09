import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, activeBarn, fmtDate } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { openProtectedFile } from "../lib/openProtectedFile";

// FF-26-R006, the recipient's side: documents a provider handed to this person, with what they are for
// (GET /me/document-handoffs, core/provider_document_handoffs.py). Nothing shows until the server answers with a list:
// where the switch is off it answers 404, and a read that fails for another reason cannot tell, so it shows nothing
// either. With horseId, only that horse's handoffs show; none shows nothing.
// The server lists a handoff only while the provider has not withdrawn it and this person is still connected to the
// horse in that barn, and lists only the documents in it that can still be opened.
export const PURPOSE_LABEL = {
  visit_results: "Visit results", certificate: "Certificate", care_instructions: "Care instructions",
  follow_up: "Follow-up", other: "Other",
};
const KIND_LABEL = { vet_report: "Vet report", farrier_report: "Farrier report", lab_result: "Lab result",
  treatment_plan: "Treatment plan", other: "Other" };

const GONE = new Set([401, 403, 404]);

export default function DocumentHandoffsReceived(props) {
  const { user } = useAuth() || {};
  return <Received key={JSON.stringify([user?.id, activeBarn.get(), props.horseId || ""])} {...props} />;
}

function Received({ horseId, testid = "document-handoffs-received", className = "" }) {
  const [items, setItems] = useState(null);
  const [stale, setStale] = useState(false);   // shown, but the last read of the list failed
  const scope = useOperationalContext(() => { setItems(null); setStale(false); });
  const { capture, requestConfig } = scope;
  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/me/document-handoffs", requestConfig);
      if (current() && Array.isArray(data?.items)) { setItems(data.items); setStale(false); }
    } catch (err) {
      // Switched off, or no longer this person's to read: nothing shows. Any other failure keeps what is shown, marked.
      if (!current()) return;
      if (GONE.has(err?.response?.status)) setItems(null);
      else setStale(true);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const open = async (handoff, doc) => {
    const current = capture();
    try {
      await openProtectedFile(
        `/me/document-handoffs/${encodeURIComponent(handoff.id)}/documents/${encodeURIComponent(doc.id)}/download`,
        doc.filename, { requestConfig, current });
    } catch {
      if (!current()) return;
      toast.error("This document could not be opened, so the list is being read again.");
      load();
    }
  };

  const shown = (items || []).filter((row) => !horseId || row.horse_id === horseId);
  if (!shown.length) return null;
  return (
    <section className={`rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-4 ${className}`} data-testid={testid}>
      <div className="label-eyebrow">Documents handed to you</div>
      <p className="text-[12.5px] text-equine-inkMuted mt-1">
        Documents a provider chose to hand to you, with what they are for. They stay here while the provider keeps the
        handoff and you are connected to the horse.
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
                      data-testid={`${testid}-open-${handoff.id}-${doc.id}`}>
                      Open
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
