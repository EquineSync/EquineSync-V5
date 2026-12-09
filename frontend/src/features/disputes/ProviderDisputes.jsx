import React, { useState } from "react";
import { Card } from "../../components/Primitives";
import DisputeCaseView, { CaseHeadline } from "./DisputeCaseView";
import { dollars } from "./disputeWords";

// FF-27-R008, provider side, on /service-provider/invoices: the cases where this
// provider is the respondent. `disputes` is the page's useDisputes(): hidden until
// GET /disputes answers (switched off in production). `invoices` are the provider's
// own invoice rows (status decides which outcomes the invoice can take); `refunds`
// maps an invoice id to the billing action of a refund recorded on this page, which
// a refund correction links.

const subjectOf = (row, invoice) => {
  if (invoice) return [invoice.horse_name || invoice.horse_id, dollars(invoice.total)].filter(Boolean).join(" · ");
  return row.source === "provider_visit" ? "Visit" : "Invoice";
};

export default function ProviderDisputesSection({ disputes, invoices = [], refunds = {} }) {
  const [opened, setOpened] = useState(null);
  if (!disputes.available) return null;
  const cases = disputes.items.filter((row) => row.respondent_user_id === disputes.uid);
  const byId = Object.fromEntries(invoices.map((invoice) => [invoice.id, invoice]));
  return (
    <Card hover={false} className="mt-6" data-testid="provider-disputes">
      <div className="label-eyebrow mb-2">Disputes</div>
      <h2 className="font-display text-3xl text-equine-ink mb-2">Disputes about your invoices</h2>
      <p className="text-[13px] text-equine-inkMuted mb-4">
        A payer raised each of these. You acknowledge it, review it, respond and may propose an outcome; the payer accepts it or appeals, and an appeal comes back to you. EquineSync records every step and does not decide. You are not notified of new cases or steps: they appear here when you open this page.
      </p>
      {disputes.failed && (
        <p className="text-[12.5px] text-equine-clay mb-3" data-testid="provider-disputes-failed">
          Your disputes could not be loaded again. <button type="button" className="underline" onClick={disputes.load}>Try again</button>
        </p>
      )}
      {cases.length === 0 ? (
        <p className="text-[13px] text-equine-inkMuted" data-testid="provider-disputes-empty">No disputes about your invoices.</p>
      ) : (
        <ul className="space-y-3">
          {cases.map((row) => {
            const invoice = row.invoice_id ? byId[row.invoice_id] : null;
            return (
              <li key={row.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`provider-dispute-${row.id}`}>
                <div className="flex items-start justify-between gap-3">
                  <CaseHeadline row={row} viewpoint="provider" subject={subjectOf(row, invoice)} />
                  <button type="button" className="text-[12.5px] underline text-equine-inkMuted shrink-0" aria-expanded={opened === row.id}
                    onClick={() => setOpened(opened === row.id ? null : row.id)} data-testid={`provider-dispute-toggle-${row.id}`}>
                    {opened === row.id ? "Close" : "Open"}
                  </button>
                </div>
                {opened === row.id && (
                  <DisputeCaseView row={row} viewpoint="provider" disputes={disputes} invoiceStatus={invoice?.status}
                    refundAction={row.invoice_id ? refunds[row.invoice_id] : null} />
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
