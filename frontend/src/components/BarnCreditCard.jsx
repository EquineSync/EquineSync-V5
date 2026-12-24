/**
 * FF-34-R004 PR 1 (item 6 on #1670): the payer's own credit with a barn, on My Bills.
 *
 * Credit is what a payer paid above what an invoice owed, kept with the barn it was paid to
 * (core/barn_credit_ledger.py). This card reads it from two routes, both answering 404 while
 * FINANCE_FEATURES does not name barn_credit, and 403 to a minor account:
 * - GET /billing/my-barn-credit: the balance with the active barn, its entries, and any other barn
 *   that still holds some (credit stays with that barn after a horse is sold or moved);
 * - GET /billing/barn-credit-transfers: the requests, from any barn holding the payer's credit, to move
 *   some of it to another person, each naming who would receive it (recipient_name), which only the
 *   payer answers (POST /billing/barn-credit-transfers/{id}/{accept|decline}).
 * Off or refused, the card shows nothing; while loading too. That covers 404 (the switch is off), 403 (a minor
 * account) and 402: the billing router sits behind the facility gate (server.py), which answers 402 to an owner
 * whose workspace hasn't paid before the switch can answer at all, and these reads are not among the calls that pay
 * a bill already issued (core/tenancy.py BILL_PAYMENT_ROUTES; the lead on #2199, 7904353674). Any other failure, or
 * an answer whose figures are not whole cents, says the credit is unavailable, with a way to read it again.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { invoiceMoney } from "../lib/invoiceFinancialProjection";
import { refusalText } from "../lib/recordWrites";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const MY = "/billing/my-barn-credit";
const TRANSFERS = "/billing/barn-credit-transfers";
// Answers that mean the card has nothing to show: unpaid workspace (402), minor account (403), switch off (404).
const OFF = new Set([402, 403, 404]);
// The ledger returns this many entries, the newest first (core/barn_credit_ledger.entries).
const HISTORY_LIMIT = 100;

// What each entry kind did to the payer's credit (the ledger stores the amount unsigned). A refund goes
// back by the payment's own method, which is the original payer's even when the credit came by transfer.
const ENTRY = {
  surplus: ["Paid more than an invoice owed", 1],
  transferred_in: ["Moved to you", 1],
  returned: ["Given back to your credit", 1],
  unapplied: ["Given back from an invoice", 1],
  applied: ["Applied to an invoice", -1],
  refunded: ["Paid back by the original payment method", -1],
  transferred_out: ["Moved to another person", -1],
  clawed_back: ["Taken back after the payment was returned", -1],
};

const isCents = (value) => Number.isInteger(value);
const isId = (value) => typeof value === "string" && value.length > 0;

// Every figure the card prints, and every id it answers with, as the routes promise them.
function validCredit(data) {
  return Boolean(data) && isCents(data.balance_cents) && Array.isArray(data.entries) && Array.isArray(data.other_barns)
    && data.entries.every((entry) => entry && isId(entry.id) && isCents(entry.amount_cents))
    && data.other_barns.every((barn) => barn && isId(barn.barn_id) && isCents(barn.balance_cents));
}

function validTransfers(rows) {
  return Array.isArray(rows) && rows.every((row) => row && isId(row.id) && isCents(row.amount_cents));
}

// The barn a transfer is from: the active one, or another barn holding the payer's credit (named when the card knows it).
function barnOf(transfer, credit) {
  if (transfer.barn_id === credit.barn_id) return { here: true, name: null, balance: credit.balance_cents };
  const other = credit.other_barns.find((barn) => barn.barn_id === transfer.barn_id);
  return { here: false, name: other?.barn_name || null, balance: other?.balance_cents ?? 0 };
}

function EntryRow({ entry }) {
  const [label, sign] = ENTRY[entry.kind] || ["Credit changed", 0];
  const amount = invoiceMoney(entry.amount_cents);
  return (
    <li className="py-2 hairline flex items-center justify-between gap-3 text-sm" data-testid={`barn-credit-entry-${entry.id}`}>
      <span><span className="text-equine-ink">{label}</span> <span className="text-equine-inkMuted">· {fmtDate(entry.at)}</span></span>
      <span className="font-display">{sign > 0 ? `+${amount}` : sign < 0 ? `−${amount}` : amount}</span>
    </li>
  );
}

function TransferRow({ transfer, credit, onAnswered, onRefused, requestConfig, capture, locked }) {
  const [asking, setAsking] = useState(null);   // "accept" | "decline" while waiting for the second click
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const amount = invoiceMoney(transfer.amount_cents);
  const barn = barnOf(transfer, credit);
  // Who would receive it (the lead on #1670, 7899468255): the name the server read just now, or words naming the barn.
  const named = typeof transfer.recipient_name === "string" && transfer.recipient_name.trim();
  const where = barn.here ? "this barn" : barn.name || "that barn";
  const recipient = named || `another person at ${where}`;
  const asks = barn.here ? `This barn asks to move ${amount} of your credit to ${recipient}.`
    : `${barn.name || "Another barn"} asks to move ${amount} of your credit with ${where} to ${recipient}.`;
  // Accepting moves credit the barn holds now; with less there, the route refuses it, so it is not offered.
  const covered = transfer.amount_cents <= barn.balance;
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
      if (!current()) return;
      const words = refusalText(err, "Your answer could not be saved. Refresh this page and try again.");
      const code = err?.response?.status;
      // Answered or lapsed elsewhere, or no longer this payer's: say why, and read the list as it is now.
      if (code === 404 || code === 409) onRefused(words);
      else setError(words);
    } finally {
      if (current()) setBusy(false);
      gate.current = false;
    }
  };
  const label = asking === "accept" ? "Accept" : "Decline";
  return (
    <li className="py-3 hairline" data-testid={`barn-credit-transfer-${transfer.id}`}>
      <p className="text-equine-ink">{asks}</p>
      {transfer.reason && <p className="text-sm">Reason: {transfer.reason}</p>}
      {transfer.expires_at && <p className="text-sm text-equine-inkMuted">Answer by {fmtDate(transfer.expires_at)}</p>}
      {!covered && <p className="text-sm">Your credit there is less than {amount}, so this can&apos;t be accepted now.</p>}
      {asking ? (
        <div className="mt-2">
          <p className="text-sm">{asking === "accept" ? `Accepting moves ${amount} of your credit to ${recipient}. It can't be undone here.`
            : "Declining keeps your credit as it is."}</p>
          <button type="button" className="btn-primary mt-2 mr-2" disabled={busy || locked} onClick={answer}>Confirm {label}</button>
          <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => { setAsking(null); setError(""); }}>Cancel</button>
        </div>
      ) : (
        <div className="mt-2">
          <button type="button" className="btn-primary mr-2" disabled={locked || !covered} onClick={() => setAsking("accept")}>Accept</button>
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
  const [notice, setNotice] = useState("");   // why an answer was refused; it stays after the row is gone
  const { capture, requestConfig, locked } = useOperationalContext(() => { setState({ status: "loading" }); setNotice(""); });
  const reload = useCallback(() => setAttempt((value) => value + 1), []);
  const answered = useCallback(() => { setNotice(""); reload(); }, [reload]);
  const refused = useCallback((words) => { setNotice(words); reload(); }, [reload]);

  useEffect(() => {
    if (locked) return undefined;
    let mounted = true;
    const scopeCurrent = capture();
    const current = () => mounted && scopeCurrent();
    setState({ status: "loading" });   // nothing from an earlier read stays on screen meanwhile
    Promise.all([api.get(MY, requestConfig), api.get(TRANSFERS, requestConfig)])
      .then(([mine, waiting]) => {
        if (!validCredit(mine?.data) || !validTransfers(waiting?.data?.transfers)) throw new Error("Barn credit unavailable");
        if (current()) setState({ status: "on", credit: mine.data, transfers: waiting.data.transfers });
      })
      .catch((err) => {
        if (!current()) return;
        const code = err?.response?.status;
        setState({ status: OFF.has(code) ? "off" : "error" });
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
  const others = credit.other_barns.filter((barn) => barn.balance_cents > 0);
  if (!credit.balance_cents && !credit.entries.length && !others.length && !transfers.length && !notice) return null;
  return (
    <section className="mt-6 rounded-xl border border-equine-cloud p-5" data-testid="barn-credit" aria-labelledby="barn-credit-title">
      <h2 id="barn-credit-title" className="font-display text-2xl">Barn Credit</h2>
      {notice && <p role="alert" className="mt-2 text-sm" data-testid="barn-credit-notice">{notice}</p>}
      <p className="mt-2" data-testid="barn-credit-balance">Your credit with this barn: {invoiceMoney(credit.balance_cents)}</p>
      <p className="text-sm text-equine-inkMuted">Credit stays with the barn it was paid to. The barn can apply it to your invoices or pay it back.</p>
      {transfers.length > 0 && (
        <div className="mt-4" data-testid="barn-credit-transfers">
          <h3 className="label-eyebrow mb-1">Waiting for Your Answer</h3>
          <ul>
            {transfers.map((transfer) => (
              <TransferRow key={transfer.id} transfer={transfer} credit={credit} onAnswered={answered} onRefused={refused}
                           requestConfig={requestConfig} capture={capture} locked={locked} />
            ))}
          </ul>
        </div>
      )}
      {credit.entries.length > 0 && (
        <div className="mt-4" data-testid="barn-credit-history">
          <h3 className="label-eyebrow mb-1">History</h3>
          <ul>{credit.entries.map((entry) => <EntryRow key={entry.id} entry={entry} />)}</ul>
          {credit.entries.length >= HISTORY_LIMIT && <p className="text-sm text-equine-inkMuted mt-1">Only the newest {HISTORY_LIMIT} entries are shown.</p>}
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
