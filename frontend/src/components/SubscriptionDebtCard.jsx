// What a plan that ended still owes (#960): the reinstatement fee and any unpaid
// invoices, from /subscriptions/me's `debt`. A button here says exactly what it
// charges. Inside the native shell this is one line of text: no link, no price.
import React from "react";
import { AlertTriangle, ArrowRight, CheckCircle2, ExternalLink } from "lucide-react";

import { NATIVE_BALANCE_NOTE } from "../lib/nativeShell";
import { formatCents } from "../lib/subscriptionBilling";
import { Card } from "./Primitives";

// `title` names whose balance it is when the page shows more than one (a manager's own plan beside the barn's).
// `plansHere` is false where the page offers no plan to choose (someone reading only their own plan): the fee line
// then makes no promise about buttons that are not there.
// `nothingElseOwed` is false while another balance card on the page still shows something owed: "paid" is then said
// without "Nothing more is owed", which would be untrue of the page the person is reading.
// `paidWords` says whose fee was paid when the page has two balances: the confirmation can stand on a card with no
// title, right beside the other balance.
export default function SubscriptionDebtCard({ debt, loaded, nativeShell, busy, offline = false, returnedFromPayment, onPayFee,
  title = "Previous Plan Balance", plansHere = true, nothingElseOwed = true,
  paidWords = "Your reinstatement fee is paid." }) {
  if (nativeShell) {
    if (!debt) return null;
    return (
      <Card hover={false} className="mb-6" data-testid="subscription-debt-card">
        <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-native-note">
          {NATIVE_BALANCE_NOTE}
        </p>
      </Card>
    );
  }
  if (!debt) {
    if (!returnedFromPayment) return null;
    // Nothing read is no news: only a balance that loaded can say nothing is owed.
    if (!loaded) {
      return (
        <Card hover={false} className="mb-6" data-testid="subscription-debt-card">
          <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-unread">
            We couldn&apos;t read your balance just now. Refresh this page to see what is still owed.
          </p>
        </Card>
      );
    }
    return (
      <Card hover={false} className="mb-6" data-testid="subscription-debt-card">
        <p className="text-[15px] text-equine-ink inline-flex items-center gap-2" data-testid="subscription-debt-settled">
          <CheckCircle2 className="w-4 h-4 text-equine-sage" /> {paidWords}{nothingElseOwed ? " Nothing more is owed." : ""}
        </p>
      </Card>
    );
  }
  const fee = debt.fee_cents || 0;
  // One payment covers one ended plan's fee: this is what the next Checkout charges.
  const nextFee = debt.fee_next_cents || 0;
  // Stripe couldn't confirm the amount just now: what's on record may be stale, so it isn't stated.
  const unconfirmed = debt.fee_confirmed === false;
  const feeAmount = unconfirmed ? "" : `${formatCents(nextFee)} `;
  const feeName = `${feeAmount}reinstatement fee`;
  const balance = debt.balance_cents || 0;
  const taxNote = debt.tax_at_checkout ? " Any tax is added at checkout." : "";
  const urls = debt.invoice_urls || [];
  // The fee was billed on an invoice this account is not shown (another account holds its Stripe customer too): it
  // can't be paid or stated here, so the card neither says billing is finishing nor that the fee is paid.
  const billedElsewhere = debt.fee_billed_elsewhere === true;
  return (
    <Card hover={false} className="mb-6 border-equine-clay/40 bg-equine-clay/10" data-testid="subscription-debt-card">
      <div className="flex items-start gap-4 flex-wrap">
        <div className="rounded-full bg-equine-clay/15 p-2 border border-equine-clay/30">
          <AlertTriangle className="w-4 h-4 text-equine-clay" />
        </div>
        <div className="flex-1 min-w-[220px] space-y-2">
          <div className="font-display text-xl text-equine-ink" data-testid="subscription-debt-title">{title}</div>
          {returnedFromPayment && !fee && !billedElsewhere && (
            <p className="text-[15px] text-equine-ink leading-relaxed" data-testid="subscription-debt-fee-paid">
              {paidWords}
            </p>
          )}
          {fee > 0 && debt.fee_only && (
            <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-fee">
              A {feeName} is owed.{unconfirmed ? " The exact amount shows at checkout." : ""} Paying it doesn&apos;t change your plan.{taxNote}
            </p>
          )}
          {fee > 0 && !debt.fee_only && (
            <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-fee-on-plan">
              A {feeName} is added when you {plansHere ? "choose a plan below" : "next choose a plan"}.{unconfirmed ? " The exact amount shows at checkout." : ""}{taxNote}
            </p>
          )}
          {fee > nextFee && !unconfirmed && (
            <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-fee-remaining">
              That covers one of your ended plans. Another {formatCents(fee - nextFee)} in fees remains after it.
            </p>
          )}
          {balance > 0 && (
            <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-balance">
              {formatCents(balance)} in unpaid invoices is still owed.
            </p>
          )}
          {billedElsewhere && debt.fee_billed_elsewhere_words && (
            <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-billed-elsewhere">
              {debt.fee_billed_elsewhere_words}
            </p>
          )}
          {!fee && !balance && !billedElsewhere && (
            <p className="text-[15px] text-equine-inkMuted leading-relaxed" data-testid="subscription-debt-finishing">
              We&apos;re finishing the billing on your previous subscription. This can take up to an hour.
            </p>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
            {fee > 0 && debt.fee_only && (
              <button
                onClick={onPayFee}
                disabled={busy || offline}
                data-testid="subscription-pay-fee-btn"
                className="px-4 py-2 rounded-full text-sm tracking-wide font-medium bg-equine-action text-equine-onAction hover:bg-equine-actionHover disabled:opacity-50 disabled:cursor-not-allowed transition-colors inline-flex items-center gap-1.5"
              >
                {busy ? "Opening…" : `Pay the ${feeAmount}Reinstatement Fee`} <ArrowRight className="w-3.5 h-3.5" />
              </button>
            )}
            {urls.map((url, i) => (
              <a
                key={url}
                href={url}
                target="_blank"
                rel="noopener noreferrer"
                data-testid={`subscription-pay-invoice-${i}`}
                className="px-4 py-2 rounded-full text-sm tracking-wide font-medium border border-equine-lavenderDeep/50 text-equine-ink underline hover:bg-equine-lavenderSoft/15 transition-colors inline-flex items-center gap-1.5"
              >
                {urls.length > 1 ? `Pay Invoice ${i + 1}` : "Pay Invoice"} <ExternalLink className="w-3.5 h-3.5" />
              </a>
            ))}
          </div>
        </div>
      </div>
    </Card>
  );
}
