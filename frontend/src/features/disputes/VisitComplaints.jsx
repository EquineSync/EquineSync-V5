import React, { useRef, useState } from "react";
import DisputeIntakeForm from "./DisputeIntakeForm";
import { CaseItem } from "./PayerDisputes";
import useFocusMoves, { into } from "./useFocusMoves";

const CAME_OF_IT = {
  draft: "Saved as a draft. Only you see it; open it above to send it.",
  // A try with no answer may have saved it; withdrawn above, it is what the same form is answered with if sent again.
  withdrawn: "This complaint was already withdrawn, so nothing changed. Raise another if you still need to.",
};
const SENT = "Sent. The provider sees it when they open their disputes.";

// FF-46-R010: service complaints about one horse's part of a provider's visit, on the visit itself
// (OwnerProviderVisitsPanel), raised, followed and answered where the visit is. The Owner Portal and My bills list
// disputes too, but only to a horse-owner account and to someone with billing access: a horse's owner with another role
// may see neither. `visit` is a row of GET /horses/{id}/provider-visits: its `can_complain` is the server's word on
// whether this reader can raise one (core offer_visit_complaints), and is absent while disputes are off.
// FF-46-R008: this is also the row's concern control. While the row's Service & Payment view is open its button says
// "Raise a Concern" (`wording="concern"`); it is the same control, in the same place, so a form being written stays.
const RAISE = { complaint: ["Raise a complaint", "Raise another complaint"], concern: ["Raise a Concern", "Raise Another Concern"] };

export default function VisitComplaints({ visit, disputes, wording = "complaint" }) {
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
          <button ref={button} type="button" className="mt-2 text-sm underline text-equine-inkMuted"
            onClick={() => { move(into); setRaising(true); setDone(null); }} data-testid={`owner-visit-complain-${visit.id}`}>
            {(RAISE[wording] || RAISE.complaint)[cases.length ? 1 : 0]}
          </button>
        )}
        {raise && raising && (
          <DisputeIntakeForm visit={visit} disputes={disputes} onCancel={() => { move(() => button.current); setRaising(false); }}
            onDone={(row) => { move(() => said.current, undefined, null); setRaising(false); setDone(row); }} />
        )}
        {stands && (
          <p ref={said} tabIndex={-1} role="status" className="text-sm text-equine-ink mt-1" data-testid={`owner-visit-complaint-done-${visit.id}`}>
            {CAME_OF_IT[done.status] || SENT}
          </p>
        )}
      </div>
    </div>
  );
}
