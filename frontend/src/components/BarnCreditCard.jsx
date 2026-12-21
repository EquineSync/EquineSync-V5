/**
 * FF-34-R004 PR 1 (item 6 on #1670): the payer's own credit with a barn, on My Bills.
 *
 * Credit is what a payer paid above what an invoice owed, kept with the barn it was paid to
 * (core/barn_credit_ledger.py). This card reads it from two routes, both answering 404 while
 * FINANCE_FEATURES does not name barn_credit, and 403 to a minor account:
 * - GET /billing/my-barn-credit: the balance with the active barn, its entries, and any other barn
 *   that still holds some (credit stays with that barn after a horse is sold or moved);
 * - GET /billing/barn-credit-transfers: the barn's requests to move some of it to another person, each
 *   naming who would receive it (recipient_name), which only the payer answers
 *   (POST /billing/barn-credit-transfers/{id}/{accept|decline}).
 * Off or refused, the card shows nothing; while loading too. Any other failure says the credit is
 * unavailable, with a way to read it again.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { invoiceMoney } from "../lib/invoiceFinancialProjection";
import { refusalText } from "../lib/recordWrites";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const MY = "/billing/my-barn-credit";
const TRANSFERS = "/billing/barn-credit-transfers";

// What each entry kind did to the payer's credit (the ledger stores the amount unsigned).
const ENTRY = {
  surplus: ["Paid more than an invoice owed", 1],
  transferred_in: ["Moved to you", 1],
  returned: ["Given back to your credit", 1],
  unapplied: ["Given back from an invoice", 1],
  applied: ["Applied to an invoice", -1],
  refunded: ["Paid back to you", -1],
  transferred_out: ["Moved to another person", -1],
  clawed_back: ["Taken back after the payment was returned", -1],
};

const isCents = (value) => Number.isInteger(value);

function validCredit(data) {
  return data && isCents(data.balance_cents) && Array.isArray(data.entries) && Array.isArray(data.other_barns);
}

function EntryRow({ entry }) {
  const [label, sign] = ENTRY[entry.kind] || ["Credit changed", 0];
  const amount = invoiceMoney(entry.amount_cents || 0);
  return (
    <li className="py-2 hairline flex items-center justify-between gap-3 text-sm" data-testid={`barn-credit-entry-${entry.id}`}>
      <span><span className="text-equine-ink">{label}</span> <span className="text-equine-inkMuted">· {fmtDate(entry.at)}</span></span>
      <span className="font-display">{sign > 0 ? `+${amount}` : sign < 0 ? `−${amount}` : amount}</span>
    </li>
  );
}

function TransferRow({ transfer, onAnswered, requestConfig, capture, locked }) {
  const [asking, setAsking] = useState(null);   // "accept" | "decline" while waiting for the second click
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const amount = invoiceMoney(transfer.amount_cents || 0);
  // Who would receive it (the lead on #1670, 7899468255): the name the server read just now, or these words without one.
  const recipient = (typeof transfer.recipient_name === "string" && transfer.recipient_name.trim()) || "another person at this barn";
  const answer = async () => {
    if (gate.current || locked || !asking) return;
    gate.current = true;
    const current = capture();
    setBusy(true); setError("");
    try {
      await api.post(`${TRANSFERS}/${transfer.id}/${asking}`, { confirmed: true }, requestConfig);
      if (!current()) return;
      setAsking(null);
      onAnswered();
    } catch (err) {
      if (current()) setError(refusalText(err, "Your answer could not be saved. Refresh this page and try again."));
    } finally {
      if (current()) setBusy(false);
      gate.current = false;
    }
  };
  const label = asking === "accept" ? "Accept" : "Decline";
  return (
    <li className="py-3 hairline" data-testid={`barn-credit-transfer-${transfer.id}`}>
      <p className="text-equine-ink">The barn asks to move {amount} of your credit to {recipient}.</p>
      {transfer.reason && <p className="text-sm">Reason: {transfer.reason}</p>}
      {transfer.expires_at && <p className="text-sm text-equine-inkMuted">Answer by {fmtDate(transfer.expires_at)}</p>}
      {asking ? (
        <div className="mt-2">
          <p className="text-sm">{asking === "accept" ? `Accepting moves ${amount} of your credit to ${recipient}. It can't be undone here.`
            : "Declining keeps your credit as it is."}</p>
          <button type="button" className="btn-primary mt-2 mr-2" disabled={busy || locked} onClick={answer}>Confirm {label}</button>
          <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => { setAsking(null); setError(""); }}>Cancel</button>
        </div>
      ) : (
        <div className="mt-2">
          <button type="button" className="btn-primary mr-2" disabled={locked} onClick={() => setAsking("accept")}>Accept</button>
          <button type="button" className="btn-secondary" disabled={locked} onClick={() => setAsking("decline")}>Decline</button>
        </div>
      )}
      {error && <p role="alert" className="mt-2 text-sm">{error}</p>}
    </li>
  );
}

export default function BarnCreditCard() {
  const [state, setState] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => setState({ status: "loading" }));
  const reload = useCallback(() => setAttempt((value) => value + 1), []);

  useEffect(() => {
    if (locked) return undefined;
    let mounted = true;
    const scopeCurrent = capture();
    const current = () => mounted && scopeCurrent();
    setState({ status: "loading" });   // nothing from an earlier read stays on screen meanwhile
    Promise.all([api.get(MY, requestConfig), api.get(TRANSFERS, requestConfig)])
      .then(([mine, waiting]) => {
        if (!validCredit(mine?.data) || !Array.isArray(waiting?.data?.transfers)) throw new Error("Barn credit unavailable");
        if (current()) setState({ status: "on", credit: mine.data, transfers: waiting.data.transfers });
      })
      .catch((err) => {
        if (!current()) return;
        const code = err?.response?.status;
        setState({ status: code === 404 || code === 403 ? "off" : "error" });
      });
    return () => { mounted = false; };
  }, [attempt, capture, requestConfig, locked]);

  if (locked || state.status === "loading" || state.status === "off") return null;
  if (state.status === "error") {
    return (
      <section className="mt-6" role="alert" data-testid="barn-credit-error">
        <p>Your barn credit is unavailable right now.</p>
        <button type="button" className="btn-secondary mt-2" onClick={reload}>Try Again</button>
      </section>
    );
  }
  const { credit, transfers } = state;
  const others = credit.other_barns.filter((barn) => (barn.balance_cents || 0) > 0);
  if (!credit.balance_cents && !credit.entries.length && !others.length && !transfers.length) return null;
  return (
    <section className="mt-6 rounded-xl border border-equine-cloud p-5" data-testid="barn-credit" aria-labelledby="barn-credit-title">
      <h2 id="barn-credit-title" className="font-display text-2xl">Barn Credit</h2>
      <p className="mt-2" data-testid="barn-credit-balance">Your credit with this barn: {invoiceMoney(credit.balance_cents)}</p>
      <p className="text-sm text-equine-inkMuted">Credit stays with the barn it was paid to. The barn can apply it to your invoices or pay it back.</p>
      {transfers.length > 0 && (
        <div className="mt-4" data-testid="barn-credit-transfers">
          <h3 className="label-eyebrow mb-1">Waiting for Your Answer</h3>
          <ul>
            {transfers.map((transfer) => (
              <TransferRow key={transfer.id} transfer={transfer} onAnswered={reload} requestConfig={requestConfig}
                           capture={capture} locked={locked} />
            ))}
          </ul>
        </div>
      )}
      {credit.entries.length > 0 && (
        <div className="mt-4" data-testid="barn-credit-history">
          <h3 className="label-eyebrow mb-1">History</h3>
          <ul>{credit.entries.map((entry) => <EntryRow key={entry.id} entry={entry} />)}</ul>
        </div>
      )}
      {others.length > 0 && (
        <div className="mt-4" data-testid="barn-credit-other-barns">
          <h3 className="label-eyebrow mb-1">Credit with Other Barns</h3>
          <ul>
            {others.map((barn) => (
              <li key={barn.barn_id} className="py-2 hairline flex items-center justify-between gap-3 text-sm"
                  data-testid={`barn-credit-other-${barn.barn_id}`}>
                <span className="text-equine-ink">{barn.barn_name || "Another barn"}</span>
                <span className="font-display">{invoiceMoney(barn.balance_cents)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
