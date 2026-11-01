/**
 * FF-14-R006: account credit a client holds with a trainer (core/trainer_credit_ledger.py),
 * read from the API only while FINANCE_FEATURES=account_credit is on (404 otherwise).
 * Shown to the trainer (their clients' balances) and to the payer (their balances
 * with each trainer). Spending it is a later slice.
 */
import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { centsToMoney } from "../lib/trainerPackagePricing";

// The account-credit wallets at `path`: status "loading" | "on" | "off" (switch off,
// the API answers 404) | "error".
export function useCreditWallets(path, refreshVersion = 0, config = undefined) {
  const [state, setState] = useState({ status: "loading", wallets: [], spend_scope: null });
  useEffect(() => {
    let live = true;
    // Nothing from an earlier read (another barn or session) stays on screen meanwhile.
    setState({ status: "loading", wallets: [], spend_scope: null });
    (config ? api.get(path, config) : api.get(path))
      .then((r) => {
        if (!live) return;
        if (!Array.isArray(r.data?.wallets)) throw new Error("Account credit unavailable");
        setState({ status: "on", wallets: r.data.wallets, spend_scope: r.data.spend_scope ?? null });
      })
      .catch((err) => { if (live) setState({ status: err?.response?.status === 404 ? "off" : "error", wallets: [], spend_scope: null }); });
    return () => { live = false; };
  }, [path, refreshVersion, config]);
  return state;
}

const SCOPE_TEXT = {
  packages: "It can be spent on your lesson packages.",
  packages_and_invoices: "It can be spent on your lesson packages and invoices.",
  anything: "It can be spent on anything you bill through EquineSync.",
};

// Balances held as account credit: the trainer's clients, or the payer's trainers.
export function CreditWalletList({ title, wallets, nameKey, fallbackName, spendScope, showScope = false, testId }) {
  const held = wallets.filter((w) => (w.balance_cents ?? 0) > 0);
  if (!held.length) return null;
  return (
    <div className="mt-6" data-testid={testId}>
      <div className="label-eyebrow mb-2">{title}</div>
      <div className="space-y-1">
        {held.map((w) => (
          <div key={w.wallet_id} className="py-2 hairline flex items-center justify-between gap-3 text-[13px]" data-testid={`${testId}-${w.wallet_id}`}>
            <span className="text-equine-silver/85">{w[nameKey] || fallbackName}</span>
            <span className="text-equine-ivory font-display">{centsToMoney(w.balance_cents)}</span>
          </div>
        ))}
      </div>
      <p className="text-[12px] text-equine-platinum/55 mt-1">
        {showScope && SCOPE_TEXT[spendScope] ? `${SCOPE_TEXT[spendScope]} ` : ""}
        Spending account credit is not available yet; balances are kept until it is.
      </p>
    </div>
  );
}
