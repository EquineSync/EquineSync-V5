import React, { useRef, useState } from "react";
import DisputeCaseView, { CaseHeadline } from "./DisputeCaseView";
import DisputeIntakeForm from "./DisputeIntakeForm";
import { OPEN, dollars, payerActs, statusOf } from "./disputeWords";
import useFocusMoves, { into } from "./useFocusMoves";

// FF-27-R008, payer side, inside OwnerProviderInvoicesCard. Nothing here renders
// until GET /disputes has answered (useDisputes). The payer is whoever the server
// says pays the invoice now: with the payer designation on, the invoice row's
// payer_access says so ("payer" acts, "owner_view" reads); with it off the card
// lists only the reader's own invoices, and the owner is the payer.

// What came of a case raised here, said only while it is still so (as VisitComplaints does): a draft is sent, or the case
// withdrawn, in Disputes below. A try with no answer may have saved it; withdrawn there, it is what the same form is
// answered with if sent again.
const CAME_OF_IT = {
  draft: "Saved as a draft. Only you see it; send it from Disputes below.",
  withdrawn: "This dispute was already withdrawn, so nothing changed. Raise another if you still need to.",
};
const SENT = "Sent. The provider sees it when they open their disputes.";

export const canRaise = (invoice) => Boolean(invoice?.id) && !["void", "draft"].includes(invoice.status)
  && (!invoice.payer_access || invoice.payer_access.access === "payer");

// Per invoice: the cases open on it, and "Raise a dispute".
export function InvoiceDisputeControl({ invoice, disputes }) {
  const [raising, setRaising] = useState(false);
  const [done, setDone] = useState(null);   // the case just raised, as it was answered
  // Focus goes into the form, back to its button on Cancel, and to what came of it once it is sent.
  const { root, move } = useFocusMoves();
  const button = useRef(null);
  const said = useRef(null);
  if (!disputes.available) return null;
  const open = disputes.items.filter((row) => row.invoice_id === invoice.id && OPEN.includes(row.status)
    && row.respondent_user_id !== disputes.uid);
  const raise = canRaise(invoice);
  const stands = done && disputes.items.some((row) => row.id === done.id && row.status === done.status);
  if (!raise && !open.length) return null;
  return (
    <div ref={root} className="mt-1.5" data-testid={`owner-provider-invoice-disputes-${invoice.id}`}>
      {open.length > 0 && (
        <p className="text-sm text-equine-inkMuted" data-testid={`owner-provider-invoice-open-disputes-${invoice.id}`}>
          {open.length === 1 ? `A dispute on this invoice is open: ${statusOf(open[0])[1].toLowerCase()}.` : `${open.length} disputes on this invoice are open.`} See Disputes below.
        </p>
      )}
      {raise && !raising && (
        <button ref={button} type="button" className="text-sm underline text-equine-inkMuted" onClick={() => { move(into); setRaising(true); setDone(null); }}
          data-testid={`owner-provider-invoice-raise-${invoice.id}`}>Raise a dispute</button>
      )}
      {raise && raising && (
        <DisputeIntakeForm invoice={invoice} disputes={disputes} onCancel={() => { move(() => button.current); setRaising(false); }}
          onDone={(row) => { move(() => said.current, undefined, null); setRaising(false); setDone(row); }} />
      )}
      {stands && <p ref={said} tabIndex={-1} role="status" className="text-sm text-equine-ink mt-1" data-testid={`owner-provider-invoice-dispute-done-${invoice.id}`}>{CAME_OF_IT[done.status] || SENT}</p>}
    </div>
  );
}

const subjectOf = (row, invoice) => {
  if (invoice) {
    const who = invoice.branding?.business_name || invoice.provider_name || row.respondent_name || "Provider";
    return [who, invoice.horse_name, dollars(invoice.total)].filter(Boolean).join(" · ");
  }
  if (row.source === "provider_visit") return `Visit${row.respondent_name ? ` with ${row.respondent_name}` : ""}`;
  return row.respondent_name || "Invoice";
};

// One case in a list: its headline, and the case itself once it is opened.
export function CaseItem({ row, viewpoint, subject, invoiceStatus, disputes, open, onToggle }) {
  return (
    <li className="rounded-lg border border-equine-hairline p-3" data-testid={`payer-dispute-${row.id}`}>
      <div className="flex items-start justify-between gap-3">
        <CaseHeadline row={row} viewpoint={viewpoint} subject={subject} invoiceStatus={invoiceStatus} />
        <button type="button" className="text-sm underline text-equine-inkMuted shrink-0" aria-expanded={open}
          onClick={onToggle} data-testid={`payer-dispute-toggle-${row.id}`}>
          {open ? "Close" : "Open"}
        </button>
      </div>
      {open && <DisputeCaseView row={row} viewpoint={viewpoint} disputes={disputes} invoiceStatus={invoiceStatus} />}
    </li>
  );
}

// The reader's cases (as payer, or as an owner who reads), newest first, as the server lists them.
export function PayerDisputesSection({ disputes, invoices }) {
  const [opened, setOpened] = useState(null);
  if (!disputes.available) return null;
  const cases = disputes.items.filter((row) => row.respondent_user_id !== disputes.uid);
  if (!cases.length && !disputes.failed) return null;
  const byId = Object.fromEntries((invoices || []).map((invoice) => [invoice.id, invoice]));
  return (
    <section className="mt-5 pt-4 border-t border-equine-hairline" data-testid="payer-disputes">
      <h3 className="font-display text-xl text-equine-ink">Disputes</h3>
      <p className="text-sm text-equine-inkMuted mb-2">
        Each dispute is its own case, linked to the invoice or the visit it is about. EquineSync records every step and does not decide them: the provider answers, and on an invoice dispute may propose an outcome, which the payer accepts or appeals; an appeal goes back to the same provider. On a service complaint the provider may offer remedies: the payer, or about a visit the horse&apos;s owner who raised it, accepts or declines each one. No one is notified of a step: the other side sees it when they open their disputes.
      </p>
      {disputes.failed && (
        <p className="text-sm text-equine-clay mb-2" data-testid="payer-disputes-failed">
          Your disputes could not be loaded again. <button type="button" className="underline" onClick={disputes.load}>Try again</button>
        </p>
      )}
      <ul className="space-y-2">
        {cases.map((row) => {
          const invoice = row.invoice_id ? byId[row.invoice_id] : null;
          const viewpoint = payerActs(row, disputes.uid, byId) ? "payer" : "reader";
          return (
            <CaseItem key={row.id} row={row} viewpoint={viewpoint} subject={subjectOf(row, invoice)} invoiceStatus={invoice?.status}
              disputes={disputes} open={opened === row.id} onToggle={() => setOpened(opened === row.id ? null : row.id)} />
          );
        })}
      </ul>
    </section>
  );
}
