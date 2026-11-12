import React, { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { CATEGORY_LABEL, OUTCOME_LABEL, dayLabel, timingLabel } from "../lib/providerVisits";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-46-R009 part C (section C.3): once an owner accepts a handover to this provider, the previous provider's own
// records on that horse — their visits, visit notes and document details — show here, labelled as theirs and
// read-only. The server (GET /service-provider/succession/horses/{horseId}/predecessor-records) returns only what
// the acceptance allows: this horse, this barn, never invoices, payouts, disputes or messages, and never who owns
// the horse. It loads when a provider opens a horse's records. 403/404 (the switch is off, the reader isn't a provider,
// or no accepted handover reaches them now) says none are available; any other failure says so and can be tried again.
// The visit shape is the owner panel's read-only one, with no share controls. The page names the horse.
const VISIT_STATE = {
  planned: ["info", "Planned"], missed: ["warning", "Missed"], completed: ["success", "Completed"],
  unresolved: ["warning", "Work remaining"], cancelled: ["neutral", "Cancelled"],
};
const DOCUMENT_KIND_LABEL = {
  vet_report: "Vet report", farrier_report: "Farrier report", lab_result: "Lab result",
  treatment_plan: "Treatment plan", other: "Other",
};

function Result({ result }) {
  if (!result) return null;
  return (
    <div className="mt-1 space-y-0.5 text-[13px] text-equine-ivory">
      {result.outcome !== "completed" && <div>{OUTCOME_LABEL[result.outcome] || result.outcome}</div>}
      {result.performed_on && <div className="text-[12px] text-equine-inkMuted">Done {dayLabel(result.performed_on)}</div>}
      {result.service_performed && <div className="break-words">{result.service_performed}</div>}
      {result.remaining_work && <div className="break-words">Still to do: {result.remaining_work}</div>}
      {result.notes && <div className="whitespace-pre-wrap break-words">{result.notes}</div>}
      {result.follow_up_due && <div className="text-[12px] text-equine-inkMuted">Follow up by {dayLabel(result.follow_up_due)}</div>}
    </div>
  );
}

function Handover({ handover, index }) {
  const { visits = [], visit_notes: notes = [], documents = [] } = handover;
  const empty = visits.length === 0 && notes.length === 0 && documents.length === 0;
  return (
    <div className="border-t border-equine-silver/10 pt-3 first:border-t-0 first:pt-0" data-testid={`provider-predecessor-handover-${index}`}>
      <div className="text-[12px] text-equine-inkMuted">{handover.label}{handover.handover_on ? ` Handover date ${dayLabel(handover.handover_on)}.` : ""}</div>
      {empty && <p className="mt-2 text-[13px] text-equine-inkMuted" data-testid={`provider-predecessor-empty-${index}`}>No earlier records were shared on this horse.</p>}
      {visits.length > 0 && (
        <ul className="mt-2 space-y-2">
          {visits.map((visit) => {
            const [tone, label] = VISIT_STATE[visit.state] || ["neutral", visit.state];
            return (
              <li key={visit.id} className="rounded-lg border border-equine-silver/10 bg-equine-black/30 p-3" data-testid={`provider-predecessor-visit-${visit.id}`}>
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div className="min-w-0">
                    <div className="text-equine-ivory break-words">{visit.service}</div>
                    <div className="text-[12px] text-equine-inkMuted break-words">{[CATEGORY_LABEL[visit.category] || visit.category, timingLabel(visit.timing)].filter(Boolean).join(" · ")}</div>
                  </div>
                  <StatusPill tone={tone}>{label}</StatusPill>
                </div>
                <Result result={visit.result} />
              </li>
            );
          })}
        </ul>
      )}
      {notes.length > 0 && (
        <ul className="mt-2 space-y-1.5">
          {notes.map((note) => (
            <li key={note.id} className="text-[13px]" data-testid={`provider-predecessor-note-${note.id}`}>
              <span className="text-equine-ivory break-words">{note.title || "Visit note"}</span>
              <span className="text-[12px] text-equine-inkMuted"> · {[CATEGORY_LABEL[note.category] || note.category, note.visit_date ? dayLabel(note.visit_date) : null, note.follow_up_due ? `follow up by ${dayLabel(note.follow_up_due)}` : null].filter(Boolean).join(" · ")}</span>
            </li>
          ))}
        </ul>
      )}
      {documents.length > 0 && (
        <ul className="mt-2 space-y-1.5">
          {documents.map((doc) => (
            <li key={doc.id} className="text-[13px]" data-testid={`provider-predecessor-doc-${doc.id}`}>
              <span className="text-equine-ivory break-words">{doc.title || doc.filename}</span>
              <span className="text-[12px] text-equine-inkMuted"> · {[DOCUMENT_KIND_LABEL[doc.kind] || doc.kind, doc.uploaded_at ? new Date(doc.uploaded_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : null].filter(Boolean).join(" · ")}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function ProviderPredecessorRecords({ horseId }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [gone, setGone] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setData(null); setFailed(false); setGone(false); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data: body } = await api.get(`/service-provider/succession/horses/${encodeURIComponent(horseId)}/predecessor-records`, requestConfig);
      if (current()) { setData(body); setFailed(false); }
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { setData(null); setFailed(false); setGone(true); }   // off, or the acceptance no longer reaches this horse
      else setFailed(true);
    }
  }, [horseId, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  if (failed && !data) {
    return (
      <div className="text-[13px] text-equine-clay" role="status" data-testid={`provider-predecessor-failed-${horseId}`}>
        Earlier provider records could not be loaded. <button type="button" className="underline" onClick={() => load()}>Try again</button>
      </div>
    );
  }
  if (gone || (data && !(data.handovers || []).length)) {
    return <p className="text-[13px] text-equine-inkMuted" data-testid={`provider-predecessor-none-${horseId}`}>No earlier records are available for this horse.</p>;
  }
  if (!data) return <p className="text-[13px] text-equine-inkMuted" data-testid={`provider-predecessor-loading-${horseId}`}>Loading earlier records...</p>;
  return (
    <section data-testid={`provider-predecessor-records-${horseId}`} className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4">
      <div className="label-eyebrow mb-1">Earlier provider records</div>
      <div className="space-y-3">
        {data.handovers.map((handover, index) => <Handover key={index} handover={handover} index={index} />)}
      </div>
    </section>
  );
}
