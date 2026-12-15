import React, { useRef, useState } from "react";
import DisputeIntakeForm from "./DisputeIntakeForm";
import { CaseItem } from "./PayerDisputes";
import useFocusMoves, { into } from "./useFocusMoves";

// FF-46-R010: service complaints about one horse's part of a provider's visit, on the visit itself
// (OwnerProviderVisitsPanel). They are raised, followed and answered here: My bills lists disputes too, but only to
// someone with billing access, which whoever raises one may not have. `visit` is a row of
// GET /horses/{id}/provider-visits: its `can_complain` is the server's word on whether this reader can raise one
// (core offer_visit_complaints), and is absent while disputes are off.
export default function VisitComplaints({ visit, disputes }) {
  const [raising, setRaising] = useState(false);
  const [done, setDone] = useState(null);   // the case just raised, as it was answered
  const [opened, setOpened] = useState(null);
  // As InvoiceDisputeControl: focus goes into the form, back to its button on Cancel, and to what came of it once sent.
  const button = useRef(null);
  const { root, move } = useFocusMoves({}, () => button.current);
  const said = useRef(null);
  if (!disputes.available) return null;
  // The reader's own: a complaint about a visit is read by whoever raised it and by the provider (core _party).
  const cases = disputes.items.filter((row) => row.visit_id === visit.id && row.horse_id === visit.horse_id && row.opened_by === disputes.uid);
  const raise = visit.can_complain && (!Array.isArray(disputes.kinds) || disputes.kinds.includes("service_complaint"));
  if (!raise && !cases.length) return null;
  // What came of it is said only while it is still so: a draft can be sent, or the case withdrawn, in the list above.
  const stands = done && cases.some((row) => row.id === done.id && row.status === done.status);
  return (
    <div className="mt-2" data-testid={`owner-visit-complaints-${visit.id}`}>
      {cases.length > 0 && (
        <ul className="space-y-2">
          {cases.map((row) => (
            <CaseItem key={row.id} row={row} viewpoint="payer" disputes={disputes} open={opened === row.id}
              onToggle={() => setOpened(opened === row.id ? null : row.id)} />
          ))}
        </ul>
      )}
      <div ref={root}>
        {raise && !raising && (
          <button ref={button} type="button" className="mt-2 text-[12.5px] underline text-equine-inkMuted"
            onClick={() => { move(into); setRaising(true); setDone(null); }} data-testid={`owner-visit-complain-${visit.id}`}>
            {cases.length ? "Raise another complaint" : "Raise a complaint"}
          </button>
        )}
        {raise && raising && (
          <DisputeIntakeForm visit={visit} disputes={disputes} onCancel={() => { move(() => button.current); setRaising(false); }}
            onDone={(row) => { move(() => said.current, undefined, null); setRaising(false); setDone(row); }} />
        )}
        {stands && (
          <p ref={said} tabIndex={-1} role="status" className="text-[12.5px] text-equine-ink mt-1" data-testid={`owner-visit-complaint-done-${visit.id}`}>
            {done.status === "draft" ? "Saved as a draft. Only you see it; open it above to send it." : "Sent. The provider sees it when they open their disputes."}
          </p>
        )}
      </div>
    </div>
  );
}
