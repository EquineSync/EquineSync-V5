import React, { useState } from "react";
import { Card } from "../../components/Primitives";
import DisputeCaseView, { CaseHeadline } from "./DisputeCaseView";
import { needsVisits, reworkStuck, useOwnVisits } from "./Remedies";
import { dollars } from "./disputeWords";

// FF-27-R008, provider side, on /service-provider/invoices: the cases where this
// provider is the respondent, about an invoice (raised by whoever pays it) or about a
// visit (a service complaint raised by an owner of a horse on it, core _visit_subject).
// `disputes` is the page's useDisputes(): hidden until GET /disputes answers (switched
// off in production). `invoices` are the provider's own invoice rows; an invoice's
// status decides whether the provider may reopen an accepted outcome, and which remedies it can
// still take. `visitAccess` is what the page's operating-center read says about visits (Remedies.jsx).

const subjectOf = (row, invoice) => {
  if (invoice) return [invoice.horse_name || invoice.horse_id, dollars(invoice.total)].filter(Boolean).join(" · ");
  return row.source === "provider_visit" ? "Visit" : "Invoice";
};

export default function ProviderDisputesSection({ disputes, invoices = [], visitAccess = {} }) {
  const [opened, setOpened] = useState(null);
  const cases = disputes.available ? disputes.items.filter((row) => row.respondent_user_id === disputes.uid) : [];
  const open = cases.find((row) => row.id === opened);
  const visits = useOwnVisits(disputes, open && needsVisits(open) ? open.id : null, visitAccess);
  if (!disputes.available) return null;
  const byId = Object.fromEntries(invoices.map((invoice) => [invoice.id, invoice]));
  return (
    <Card hover={false} className="mt-6" data-testid="provider-disputes">
      <div className="label-eyebrow mb-2">Disputes</div>
      <h2 className="font-display text-3xl text-equine-ink mb-2">Disputes about your invoices and visits</h2>
      <p className="text-[13px] text-equine-inkMuted mb-2">
        Each was raised by whoever pays one of your invoices, or by a horse&apos;s owner about a visit. You acknowledge it, review it and respond. On an invoice dispute you may propose an outcome; they accept it or appeal, and an appeal comes back to you. On a service complaint you may offer remedies, and they accept or decline each one. EquineSync records every step and does not decide. You are not notified of new cases or steps: they appear here when you open this page or read the list again.
      </p>
      <button type="button" className="text-[12.5px] underline text-equine-inkMuted mb-4" onClick={disputes.load} data-testid="provider-disputes-reload">
        Read the list again
      </button>
      {disputes.failed && (
        <p className="text-[12.5px] text-equine-clay mb-3" data-testid="provider-disputes-failed">
          Your disputes could not be loaded again. <button type="button" className="underline" onClick={disputes.load}>Try again</button>
        </p>
      )}
      {cases.length === 0 ? (
        <p className="text-[13px] text-equine-inkMuted" data-testid="provider-disputes-empty">No disputes about your invoices or visits.</p>
      ) : (
        <ul className="space-y-3">
          {cases.map((row) => {
            const invoice = row.invoice_id ? byId[row.invoice_id] : null;
            return (
              <li key={row.id} className="rounded-lg border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`provider-dispute-${row.id}`}>
                <div className="flex items-start justify-between gap-3">
                  <CaseHeadline row={row} viewpoint="provider" subject={subjectOf(row, invoice)} invoiceStatus={invoice?.status} reworkStuck={reworkStuck(row, visits)} />
                  <button type="button" className="text-[12.5px] underline text-equine-inkMuted shrink-0" aria-expanded={opened === row.id}
                    onClick={() => setOpened(opened === row.id ? null : row.id)} data-testid={`provider-dispute-toggle-${row.id}`}>
                    {opened === row.id ? "Close" : "Open"}
                  </button>
                </div>
                {opened === row.id && (
                  <DisputeCaseView row={row} viewpoint="provider" disputes={disputes} invoiceStatus={invoice?.status} visits={visits} />
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
