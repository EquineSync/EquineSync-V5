/**
 * FF-34-R004 PR 2 (item 6 on #1670): the billing person's view of this invoice payer's credit with the barn, inside
 * the invoice row on Billing.
 *
 * Credit is what a payer paid above what an invoice owed, kept with the barn it was paid to
 * (core/barn_credit_ledger.py). Every route here answers 404 while FINANCE_FEATURES does not name barn_credit.
 * - GET /invoices/{id}/barn-credit: the payer's balance with the barn and its entries. It passes the same invoice
 *   authority the writes check (the barn's issuer; 404 on a trainer's invoice), so the panel, and every control in it,
 *   shows only once it answers 200. It also answers can_record_overpayment and can_propose_transfer: those two routes
 *   add the payment guard, which looks at the invoice's students, so each control shows only where its answer is true,
 *   and where it is false one line says why (the lead on #1670, 7903775290). Left out, neither shows.
 * - POST /invoices/{id}/apply-barn-credit: pays this invoice down from that credit.
 * - POST /invoices/{id}/overpayment: cash, a check or other money received above what this invoice owes; what it owes
 *   pays it, and the rest becomes the payer's credit.
 * - GET /invoices/{id}/barn-credit-refund-approvals and POST .../{approval_id}/{approve|close} (PR 3): a refund above
 *   the threshold waits for a second person with the barn's billing authority. Someone else approves or declines it;
 *   the person who asked withdraws it. Deciding adds the payment guard for refunds, so its controls need can_refund.
 * - Each lot of credit from this invoice (PR 3; the lead on #1670, 8026924272) says what a refund of it can still take
 *   (remaining_cents) and whether a stopped return holds it (held), from the functions the routes check. The panel
 *   offers Refund up to what is left (POST .../barn-credit-refunds), Payment Came Back on a payment whose excess made
 *   credit (POST .../barn-credit-surplus-returned) and Release on a held lot (.../release). Never to the payer, and
 *   only with can_refund: these routes add the payment guard for refunds.
 * - POST /invoices/{id}/barn-credit-transfers: asks the payer to move some of their credit to another adult at the
 *   barn, chosen from GET /billing/responsibility-candidates. Nothing moves unless the payer accepts, on My Bills.
 * Amounts are typed in dollars and sent as exact cents through the invoice editor's own parse (usdCents). Each write
 * carries a request id. It is kept while the answer is uncertain (none came back, the server failed, it timed out (408)
 * or was throttled (429), or a 409 asks for the same request again), so sending it again never does it twice, and the
 * panel reads the credit again meanwhile. A form with such a request stays open, its fields locked and Back gone, and
 * Check Again sends the same body with the same id (the lead on #2223, 8023789764). A definite refusal makes the next
 * send new.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { invoiceFinancialProjection, invoiceMoney } from "../lib/invoiceFinancialProjection";
import { usdCents } from "../lib/invoiceDraftLines";
import { newRequestId, refusalText } from "../lib/recordWrites";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const CANDIDATES = "/billing/responsibility-candidates";
// The ledger returns this many entries, the newest first (core/barn_credit_ledger.entries).
const HISTORY_LIMIT = 100;

// What each entry kind did to the payer's credit (the ledger stores the amount unsigned), in the barn's words.
const ENTRY = {
  surplus: ["Paid more than an invoice owed", 1],
  transferred_in: ["Moved to the payer", 1],
  returned: ["Given back to the payer's credit", 1],
  unapplied: ["Given back from an invoice", 1],
  applied: ["Applied to an invoice", -1],
  refunded: ["Paid back by the original payment method", -1],
  transferred_out: ["Moved to another person", -1],
  clawed_back: ["Taken back after the payment was returned", -1],
};

// Why an amount can't be sent, for each reason usdCents gives.
const AMOUNT_WORDS = {
  invalid: "Enter an amount in dollars, like 12.50.",
  precision: "Use no more than two decimal places for the amount.",
  large: "This amount is too large to save accurately.",
};

// The overpayment route's methods (OverpaymentIn), in InvoiceFinancialReview's words.
const METHODS = { cash: "Cash", check: "Check", external: "Externally received payment" };

// What became of a refund that waited for a second approval (core/refund_approval states).
const APPROVAL_STATES = { approved: "approved and recorded", declined: "declined", withdrawn: "withdrawn", expired: "expired",
  executing: "being recorded", outcome_pending: "being recorded" };

const isCents = (value) => Number.isInteger(value);
const isId = (value) => typeof value === "string" && value.length > 0;
const isAnswer = (value) => value === undefined || typeof value === "boolean";
// The kinds of entry that are a lot of credit, held by whoever it was paid or moved to (core/barn_credit_ledger).
const LOT_KINDS = ["surplus", "transferred_in"];

function validCredit(data) {
  return Boolean(data) && (data.payer_user_id === null || isId(data.payer_user_id)) && isCents(data.balance_cents)
    && Array.isArray(data.entries) && data.entries.every((entry) => entry && isId(entry.id) && isCents(entry.amount_cents)
      && (entry.remaining_cents === undefined || isCents(entry.remaining_cents)) && isAnswer(entry.held)
      && (entry.release_after === undefined || entry.release_after === null || typeof entry.release_after === "string"))
    && isAnswer(data.can_record_overpayment) && isAnswer(data.can_propose_transfer) && isAnswer(data.can_refund);
}

// The barn's adults who may be asked to receive credit: never the payer (it is already theirs) or the person signed
// in (nobody moves credit to themselves; the server refuses both). A person without a name can't be told apart, so
// is not offered.
function recipients(rows, payer, me) {
  if (!Array.isArray(rows)) return [];
  return rows.filter((row) => row && isId(row.id) && row.id !== payer && row.id !== me
    && typeof row.full_name === "string" && row.full_name.trim());
}

// What this invoice still owes, as Billing counts it: an open or overdue invoice with a current projection.
function owedCents(invoice) {
  if (!["open", "overdue"].includes(invoice?.status)) return 0;
  const projection = invoiceFinancialProjection(invoice);
  const remaining = projection?.remaining_service_amount_cents;
  if (!projection || projection.collection_hold || projection.state !== "payable" || !Number.isSafeInteger(remaining)) return 0;
  return Math.max(remaining, 0);
}

// The exact cents typed, or why they can't be sent.
function amountOf(text) {
  const parsed = usdCents(text);
  if (parsed.reason) return { refusal: AMOUNT_WORDS[parsed.reason] };
  if (parsed.cents <= 0) return { refusal: "Enter an amount greater than zero." };
  return { cents: parsed.cents };
}

// A failure whose request may still have been done, or may be finished by sending the same request again. Keeping
// the id is never unsafe; a new id is the only way to do it twice.
function uncertain(err) {
  const code = err?.response?.status;
  if (!code || code >= 500 || code === 408 || code === 429) return true;
  return code === 409 && /repeat the same request/i.test(refusalText(err, ""));
}

// A lot of credit from this invoice, in the barn's words: how it came, and what is left of it.
function lotWords(entry) {
  const method = METHODS[entry.payment_method] || "a method not recorded";
  // A held lot's refundable figure is nothing while it is held, not what is left of it: say it is held instead.
  const left = entry.held === true ? `${invoiceMoney(entry.amount_cents)}, held`
    : `${invoiceMoney(entry.remaining_cents ?? 0)} of ${invoiceMoney(entry.amount_cents)} left`;
  return entry.kind === "surplus" ? `Paid on this invoice by ${method}: ${left}.`
    : `Moved to the payer from this invoice's credit (${method}): ${left}.`;
}

// A refund above refund_approval's threshold waits for a second approval while that switch is on; the read can't say
// whether it is, so the confirmation says it may (core/refund_approval.THRESHOLD_CENTS).
const APPROVAL_THRESHOLD_CENTS = 50000;
// A request that waited longer than this is expired; the server marks it so on the next decision (EXPIRY_DAYS).
const APPROVAL_EXPIRY_MS = 30 * 24 * 60 * 60 * 1000;
const releasable = (entry) => !entry.release_after || Date.parse(entry.release_after) <= Date.now();

const validDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && !Number.isNaN(Date.parse(value))
  && new Date(value).toISOString().slice(0, 10) === value;

function EntryRow({ entry }) {
  const [label, sign] = ENTRY[entry.kind] || ["Credit changed", 0];
  const amount = invoiceMoney(entry.amount_cents);
  return (
    <li className="py-2 hairline flex items-center justify-between gap-3 text-sm" data-testid={`invoice-barn-credit-entry-${entry.id}`}>
      <span><span className="text-equine-ink">{label}</span> <span className="text-equine-inkMuted">· {fmtDate(entry.at)}</span></span>
      <span className="font-display">{sign > 0 ? `+${amount}` : sign < 0 ? `−${amount}` : amount}</span>
    </li>
  );
}

function Field({ field, value, onChange, inputRef, disabled }) {
  const common = { className: "input mt-1", value, onChange, ref: inputRef, disabled };
  return (
    <label className="block text-sm mt-2">{field.label}
      {field.options ? (
        <select {...common}>
          <option value="">{field.placeholder}</option>
          {field.options.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      ) : <input {...common} type={field.type || "text"} inputMode={field.decimal ? "decimal" : undefined} />}
    </label>
  );
}

// One write: its fields, a check before sending, a second click that says what it will do, then the request.
function CreditForm({ testId, title, confirmLabel, fields, check, words, send, fallback, onDone, onClose, onUncertain,
                      onPending, onRefused, locked, capture }) {
  const [values, setValues] = useState(() => Object.fromEntries(fields.map((field) => [field.name, ""])));
  const [step, setStep] = useState("edit");   // "edit" | "confirm"
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [held, setHeld] = useState(false);   // its answer is uncertain: only the same request may be sent again
  const requestId = useRef(newRequestId());
  const gate = useRef(false);
  const firstField = useRef(null);
  const sentence = useRef(null);
  // Each step moves focus to what it shows: the first field to edit, or the sentence to confirm.
  useEffect(() => { (step === "confirm" ? sentence : firstField).current?.focus(); }, [step]);
  const change = (name) => (event) => {
    requestId.current = newRequestId();   // different fields are a different request
    const next = event.target.value;
    setValues((value) => ({ ...value, [name]: next }));
  };
  const proceed = () => {
    const refusal = check(values);
    setError(refusal || "");
    if (!refusal) setStep("confirm");
  };
  const submit = async () => {
    if (gate.current || locked) return;
    gate.current = true;
    const current = capture();
    setBusy(true); setError("");
    try {
      const response = await send(values, requestId.current);
      if (!current()) return;
      setHeld(false);
      onPending(false);
      onDone(values, response);
    } catch (err) {
      if (!current()) return;
      setError(refusalText(err, fallback));
      if (uncertain(err)) {
        setHeld(true);
        onPending(true);   // keep this form open, and its id, until the request is finished
        onUncertain();
      } else {
        requestId.current = newRequestId();   // that request was refused for good: the next send is a new one
        setHeld(false);
        onPending(false);
        onRefused?.();
      }
    } finally {
      if (current()) setBusy(false);
      gate.current = false;
    }
  };
  return (
    <div className="mt-3" data-testid={testId}>
      <h4 className="label-eyebrow mb-1">{title}</h4>
      {(step === "edit" || held) && fields.map((field, index) => (
        <Field key={field.name} field={field} value={values[field.name]} onChange={change(field.name)}
               inputRef={index === 0 ? firstField : undefined} disabled={held} />
      ))}
      {step === "edit" && !held && (
        <>
          <button type="button" className="btn-primary mt-2 mr-2" disabled={locked} onClick={proceed}>Continue</button>
          <button type="button" className="btn-secondary mt-2" onClick={onClose}>Cancel</button>
        </>
      )}
      {step === "confirm" && (
        <>
          <p className="text-sm" tabIndex={-1} ref={sentence}>{words(values)}</p>
          {/* While held, the only send is the same request again; nothing here can make a new one. */}
          <button type="button" className="btn-primary mt-2 mr-2" disabled={busy || locked} onClick={submit}>{held ? "Check Again" : confirmLabel}</button>
          {!held && <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => { setStep("edit"); setError(""); }}>Back</button>}
        </>
      )}
      {error && <p role="alert" className="mt-2 text-sm">{error}</p>}
    </div>
  );
}

const AMOUNT = { name: "amount", label: "Amount ($)", decimal: true };
const REASON = { name: "reason", label: "Reason" };
const EVIDENCE = { name: "evidence", label: "Supporting record" };
const evidenceRefusal = (evidence) => (evidence.trim().length < 3 ? "Enter the supporting record, at least 3 characters." : "");

// The one line that says why a control the payment guard refused is missing (the guard's own words, made specific).
function consentLine(overpayment, transfer, refund) {
  const parts = [];
  if (overpayment) parts.push("an overpayment can be recorded");
  if (transfer) parts.push(parts.length ? "a transfer proposed" : "a transfer can be proposed");
  if (refund) parts.push(parts.length ? "a refund recorded or decided" : "a refund can be recorded or decided");
  if (!parts.length) return "";
  const what = parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(", ")} or ${parts[parts.length - 1]}`;
  return `Guardian or consent setup is required before ${what} on this invoice.`;
}

const validApproval = (row) => Boolean(row) && isId(row.id) && isCents(row.amount_cents) && typeof row.state === "string";

const DECISIONS = {
  approve: { label: "Approve", route: "approve", done: "The refund was approved and recorded." },
  decline: { label: "Decline", route: "close", done: "The refund request was declined." },
  withdraw: { label: "Withdraw", route: "close", done: "Your refund request was withdrawn." },
};

// One refund that waits, or waited, for a second approval. While it waits: someone else may approve or decline it, the
// person who asked may withdraw it, and nobody approves a refund of their own credit (the server refuses all three
// otherwise). Each decision asks once more. A failed one says why and the list is read again, since the server's state
// decides: a decision sent again after it was made is refused, never made twice.
function ApprovalRow({ row, me, payer, canDecide, idle, lot, base, requestConfig, capture, locked, onDecided, onFailed }) {
  const [asking, setAsking] = useState(null);   // a key of DECISIONS while waiting for the second click
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const amount = invoiceMoney(row.amount_cents);
  const expired = row.state === "pending" && Date.now() - Date.parse(row.created_at) > APPROVAL_EXPIRY_MS;
  const waiting = row.state === "pending" && !expired;
  // Approving takes the refund from its lot: where this panel shows that lot with less left, the route must refuse it.
  const uncovered = waiting && lot && lot.remaining_cents < row.amount_cents;
  // No decision while one of the panel's forms is open: a decision reads the panel again, which could hide that form.
  const choices = !waiting || !canDecide || !idle ? [] : row.requested_by === me ? ["withdraw"]
    : [...(payer === me || uncovered ? [] : ["approve"]), "decline"];
  const confirming = asking && choices.includes(asking) ? asking : null;
  const words = {
    approve: `Approving records this refund of ${amount} by the original payment method. It can't be undone here.`,
    decline: "Declining closes this request. Nothing is refunded.",
    withdraw: "Withdrawing closes your request. Nothing is refunded.",
  };
  const decide = async () => {
    if (gate.current || locked || !confirming) return;
    gate.current = true;
    const current = capture();
    const decision = DECISIONS[confirming];
    setBusy(true); setError("");
    try {
      await api.post(`${base}/barn-credit-refund-approvals/${row.id}/${decision.route}`, {}, requestConfig);
      if (!current()) return;
      setAsking(null);
      onDecided(decision.done);
    } catch (err) {
      if (!current()) return;
      setError(refusalText(err, "The decision could not be confirmed. The list was read again; check it before deciding again."));
      setAsking(null);
      onFailed();
    } finally {
      if (current()) setBusy(false);
      gate.current = false;
    }
  };
  return (
    <li className="py-2 hairline text-sm" data-testid={`invoice-barn-credit-approval-${row.id}`}>
      {waiting ? (
        <p>A refund of {amount} is waiting for a second approval. It goes back by the original payment method
          ({METHODS[row.payment_method] || "not recorded"}).</p>
      ) : <p>A refund of {amount}: {APPROVAL_STATES[expired ? "expired" : row.state] || row.state}.</p>}
      {row.reason && <p>Reason: {row.reason}</p>}
      {uncovered && <p>What is left of this credit is {invoiceMoney(lot.remaining_cents)}, less than this refund, so it can&apos;t be approved now.</p>}
      {confirming ? (
        <div className="mt-1">
          <p>{words[confirming]}</p>
          <button type="button" className="btn-primary mt-1 mr-2" disabled={busy || locked} onClick={decide}>Confirm {DECISIONS[confirming].label}</button>
          <button type="button" className="btn-secondary mt-1" disabled={busy} onClick={() => setAsking(null)}>Cancel</button>
        </div>
      ) : choices.length > 0 && (
        <div className="mt-1">
          {choices.map((key) => (
            <button key={key} type="button" className="btn-secondary mr-2" disabled={locked} onClick={() => { setError(""); setAsking(key); }}>
              {DECISIONS[key].label}
            </button>
          ))}
        </div>
      )}
      {error && <p role="alert" className="mt-1">{error}</p>}
    </li>
  );
}

export default function InvoiceBarnCredit({ invoice, onChanged }) {
  const { user } = useAuth() || {};
  const [state, setState] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [open, setOpen] = useState(null);       // "apply" | "transfer" | "overpayment"
  const [pending, setPending] = useState(false); // the open form's request may still be done; keep it open to finish
  const [message, setMessage] = useState("");
  const { capture, requestConfig, locked } = useOperationalContext(() => {
    setState({ status: "loading" }); setOpen(null); setPending(false); setMessage("");
  });
  const reload = useCallback(() => setAttempt((value) => value + 1), []);
  const base = `/invoices/${invoice.id}`;

  useEffect(() => {
    if (locked) return undefined;
    let mounted = true;
    const scopeCurrent = capture();
    const current = () => mounted && scopeCurrent();
    api.get(`${base}/barn-credit`, requestConfig)
      .then(async ({ data }) => {
        if (!validCredit(data)) throw new Error("Barn credit unavailable");
        // Propose Transfer needs this read too, so it is made only when a transfer could be offered; refused, the panel
        // stays and the button does not show.
        const [people, approvals] = await Promise.all([
          data.payer_user_id && data.balance_cents > 0 && data.can_propose_transfer === true
            ? api.get(CANDIDATES, requestConfig).then(({ data: rows }) => (Array.isArray(rows) ? rows : []), () => [])
            : [],
          // Refunds waiting for (or decided after) a second approval; refused or switched off, the section is absent.
          data.payer_user_id
            ? api.get(`${base}/barn-credit-refund-approvals`, requestConfig)
              .then(({ data: rows }) => (Array.isArray(rows) ? rows.filter(validApproval) : []), () => [])
            : [],
        ]);
        if (current()) setState({ status: "on", credit: data, people, approvals });
      })
      .catch((err) => {
        if (!current()) return;
        const code = err?.response?.status;
        setState({ status: code === 404 || code === 403 ? "off" : "error" });
      });
    return () => { mounted = false; };
  }, [attempt, base, capture, requestConfig, locked]);

  if (locked || state.status === "loading" || state.status === "off") return null;
  if (state.status === "error") {
    return (
      <section className="mt-4" role="alert" data-testid="invoice-barn-credit-error">
        <p>The payer&apos;s barn credit is unavailable right now.</p>
        <button type="button" className="btn-secondary mt-2" onClick={reload}>Try Again</button>
      </section>
    );
  }
  const { credit } = state;
  if (!credit.payer_user_id) return null;   // nobody holds credit for an invoice with no payer
  const balance = credit.balance_cents;
  const owed = owedCents(invoice);
  const people = recipients(state.people, credit.payer_user_id, user?.id);
  const canApply = balance > 0 && owed > 0;
  // Each guarded control shows only where the read's guard answer is true; where it is false, one line says why.
  const overpaymentFits = owed > 0;
  const canOverpay = overpaymentFits && credit.can_record_overpayment === true;
  const canTransfer = balance > 0 && people.length > 0 && credit.can_propose_transfer === true;
  const approvals = state.approvals || [];
  // The lots of credit this invoice made that its payer holds. The routes also act on this invoice's credit now held by
  // someone else (moved by transfer, or left with an earlier payer); this panel reads only the payer's wallet, so those
  // aren't listed.
  const lots = credit.entries.filter((entry) => LOT_KINDS.includes(entry.kind) && entry.invoice_id === invoice.id);
  const refundsAllowed = credit.can_refund === true;
  const ownCredit = credit.payer_user_id === user?.id;   // nobody refunds or releases their own credit
  const consent = consentLine(overpaymentFits && credit.can_record_overpayment === false,
    balance > 0 && credit.can_propose_transfer === false,
    (lots.length > 0 || approvals.some((row) => row.state === "pending")) && credit.can_refund === false);
  // A form whose request may still be done stays open, so the same request can finish it, whatever the panel now shows.
  const shows = (which, allowed) => open === which && (allowed || pending);
  const heldRefusal = (cents) => (cents > balance ? `The payer's credit with this barn is ${invoiceMoney(balance)}, less than that.` : "");
  const reasonRefusal = (reason) => (reason.trim().length < 3 ? "Enter a reason of at least 3 characters." : "");
  const nameOf = (id) => people.find((person) => person.id === id)?.full_name;
  const close = () => { setOpen(null); setPending(false); };
  const done = (words) => { setOpen(null); setPending(false); setMessage(words); reload(); onChanged?.(); };
  // An uncertain answer: read the credit as it is now, and let the page read the invoice again.
  const recheck = () => { reload(); onChanged?.(); };
  const shared = { locked, capture, onClose: close, onUncertain: recheck, onPending: setPending };
  const start = (which) => () => { setMessage(""); setOpen(which); };

  return (
    <section className="mt-4 rounded-xl border border-equine-cloud p-4" data-testid="invoice-barn-credit" aria-labelledby={`invoice-barn-credit-${invoice.id}`}>
      <h3 id={`invoice-barn-credit-${invoice.id}`} className="font-display text-xl">Barn Credit</h3>
      <p className="mt-1" data-testid="invoice-barn-credit-balance">The payer&apos;s credit with this barn: {invoiceMoney(balance)}</p>
      {message && <p role="status" className="mt-2 text-sm">{message}</p>}
      {credit.entries.length > 0 && (
        <>
          <ul className="mt-2">{credit.entries.map((entry) => <EntryRow key={entry.id} entry={entry} />)}</ul>
          {credit.entries.length >= HISTORY_LIMIT && <p className="text-sm text-equine-inkMuted mt-1">Only the newest {HISTORY_LIMIT} entries are shown.</p>}
        </>
      )}
      {consent && <p className="mt-2 text-sm" data-testid="invoice-barn-credit-consent">{consent}</p>}
      {approvals.length > 0 && (
        <div className="mt-3" data-testid="invoice-barn-credit-approvals">
          <h4 className="label-eyebrow mb-1">Refund Approvals</h4>
          <ul>
            {approvals.map((row) => (
              <ApprovalRow key={row.id} row={row} me={user?.id} payer={credit.payer_user_id} canDecide={credit.can_refund === true}
                           idle={!open} lot={lots.find((entry) => entry.id === row.surplus_entry_id)}
                           base={base} requestConfig={requestConfig} capture={capture} locked={locked}
                           onDecided={(words) => { setMessage(words); reload(); onChanged?.(); }} onFailed={reload} />
            ))}
          </ul>
        </div>
      )}
      {lots.length > 0 && (
        <div className="mt-3" data-testid="invoice-barn-credit-lots">
          <h4 className="label-eyebrow mb-1">Credit from This Invoice</h4>
          <ul>
            {lots.map((entry) => {
              const canRefund = refundsAllowed && !ownCredit && entry.remaining_cents > 0;
              // Once the return of this payment is recorded on the invoice, there is nothing left to record.
              const returned = (invoice.financial_ledger?.entries || []).some((row) => row?.kind === "payment_returned"
                && row.related_entry_id === entry.payment_entry_id);
              const canReturn = refundsAllowed && entry.kind === "surplus" && isId(entry.payment_entry_id) && !returned;
              const waitsToRelease = entry.held === true && !releasable(entry);
              const canRelease = refundsAllowed && !ownCredit && entry.held === true && isId(entry.payment_entry_id) && !waitsToRelease;
              const payment = { payment_entry_id: entry.payment_entry_id };
              const record = (route, { reason, evidence }, requestId) => api.post(route, { request_id: requestId, ...payment,
                reason: reason.trim(), evidence_reference: evidence.trim(), confirmed: true }, requestConfig);
              const checkRecord = ({ reason, evidence }) => reasonRefusal(reason) || evidenceRefusal(evidence);
              return (
                <li key={entry.id} className="py-2 hairline text-sm" data-testid={`invoice-barn-credit-lot-${entry.id}`}>
                  <p>{lotWords(entry)}</p>
                  {entry.held === true && <p>A return of this payment holds this credit.</p>}
                  {waitsToRelease && <p>A return was tried recently; this hold can be released after {new Date(entry.release_after).toLocaleString("en-US")}.</p>}
                  {!open && (canRefund || canReturn || canRelease) && (
                    <div className="mt-1">
                      {canRefund && <button type="button" className="btn-secondary mr-2" disabled={locked} onClick={start(`refund:${entry.id}`)}>Refund</button>}
                      {canReturn && <button type="button" className="btn-secondary mr-2" disabled={locked} onClick={start(`returned:${entry.id}`)}>Payment Came Back</button>}
                      {canRelease && <button type="button" className="btn-secondary" disabled={locked} onClick={start(`release:${entry.id}`)}>Release</button>}
                    </div>
                  )}
                  {shows(`refund:${entry.id}`, canRefund) && (
                    <CreditForm {...shared} testId="invoice-barn-credit-refund" title="Refund" confirmLabel="Confirm Refund"
                      fields={[AMOUNT, { name: "date", label: "Refund date", type: "date" }, REASON, EVIDENCE]}
                      check={({ amount, date, reason, evidence }) => {
                        const { cents, refusal } = amountOf(amount);
                        if (refusal) return refusal;
                        if (cents > entry.remaining_cents) return `What is left of this credit is ${invoiceMoney(entry.remaining_cents)}, less than that.`;
                        if (!validDate(date)) return "Enter the date the refund was paid.";
                        return reasonRefusal(reason) || evidenceRefusal(evidence);
                      }}
                      words={({ amount }) => {
                        const money = invoiceMoney(amountOf(amount).cents);
                        const cents = amountOf(amount).cents;
                        const second = cents > APPROVAL_THRESHOLD_CENTS
                          ? ` A refund above ${invoiceMoney(APPROVAL_THRESHOLD_CENTS)} may wait for a second billing person to approve it before the payer's credit goes down.` : "";
                        return `Recording a refund of ${money} paid back by the original payment method (${METHODS[entry.payment_method] || "not recorded"}). The payer's credit goes down by ${money}.${second}`;
                      }}
                      send={({ amount, date, reason, evidence }, requestId) => api.post(`${base}/barn-credit-refunds`,
                        { request_id: requestId, surplus_entry_id: entry.id, amount_cents: amountOf(amount).cents, refund_date: date,
                          reason: reason.trim(), evidence_reference: evidence.trim(), confirmed: true }, requestConfig)}
                      fallback="The refund could not be recorded. Try again; the same request is never recorded twice."
                      onDone={({ amount }, response) => {
                        const money = invoiceMoney(amountOf(amount).cents);
                        done(response?.data?.state === "awaiting_second_approval"
                          ? `The refund of ${money} is waiting for a second approval.` : `Refund of ${money} recorded.`);
                      }} />
                  )}
                  {shows(`returned:${entry.id}`, canReturn) && (
                    <CreditForm {...shared} testId="invoice-barn-credit-returned" title="Payment Came Back" confirmLabel="Confirm Return"
                      fields={[REASON, EVIDENCE]} check={checkRecord} onRefused={recheck}
                      words={() => "Recording that this payment came back takes back the credit it made. Any of it applied to the payer's other invoices is undone, which opens them again, and the return is recorded on this invoice. If some of it was refunded or moved to another person, nothing changes, and the reason is shown."}
                      send={(values, requestId) => record(`${base}/barn-credit-surplus-returned`, values, requestId)}
                      fallback="The return could not be recorded. Try again; the same request is never recorded twice."
                      onDone={() => done("The returned payment was recorded and its credit taken back.")} />
                  )}
                  {shows(`release:${entry.id}`, canRelease) && (
                    <CreditForm {...shared} testId="invoice-barn-credit-release" title="Release" confirmLabel="Confirm Release"
                      fields={[REASON, EVIDENCE]} check={checkRecord}
                      words={() => "Releasing lets the payer use this credit again. Anything a return already undid stays undone."}
                      send={(values, requestId) => record(`${base}/barn-credit-surplus-returned/release`, values, requestId)}
                      fallback="The release could not be recorded. Try again; the same request is never recorded twice."
                      onDone={(_values, response) => {
                        const after = response?.data?.state;
                        done(after === "taken" ? "The return had already taken this credit back; there was nothing to release."
                          : after === "held_again" ? "A return holds this credit again." : "The hold was released.");
                      }} />
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {!open && (canApply || canTransfer || canOverpay) && (
        <div className="mt-3">
          {canApply && <button type="button" className="btn-secondary mr-2" disabled={locked} onClick={start("apply")}>Apply Credit</button>}
          {canTransfer && <button type="button" className="btn-secondary mr-2" disabled={locked} onClick={start("transfer")}>Propose Transfer</button>}
          {canOverpay && <button type="button" className="btn-secondary" disabled={locked} onClick={start("overpayment")}>Record Overpayment</button>}
        </div>
      )}
      {shows("apply", canApply) && (
        <CreditForm {...shared} testId="invoice-barn-credit-apply" title="Apply Credit" confirmLabel="Confirm Apply" fields={[AMOUNT, REASON]}
          check={({ amount, reason }) => {
            const { cents, refusal } = amountOf(amount);
            return refusal || heldRefusal(cents) || (cents > owed ? `This invoice owes ${invoiceMoney(owed)}, less than that.` : "")
              || reasonRefusal(reason);
          }}
          words={({ amount }) => `Applying ${invoiceMoney(amountOf(amount).cents)} of the payer's credit lowers what this invoice owes.`}
          send={({ amount, reason }, requestId) => api.post(`${base}/apply-barn-credit`,
            { request_id: requestId, amount_cents: amountOf(amount).cents, reason: reason.trim(), confirmed: true }, requestConfig)}
          fallback="The credit could not be applied. Try again; the same request is never applied twice."
          onDone={({ amount }) => done(`Applied ${invoiceMoney(amountOf(amount).cents)} of the payer's credit to this invoice.`)} />
      )}
      {shows("transfer", canTransfer) && (
        <CreditForm {...shared} testId="invoice-barn-credit-transfer" title="Propose Transfer" confirmLabel="Confirm Proposal"
          fields={[{ name: "recipient", label: "Move to", placeholder: "Choose a person", options: people.map((p) => [p.id, p.full_name]) }, AMOUNT, REASON]}
          check={({ recipient, amount, reason }) => {
            if (!nameOf(recipient)) return "Choose who would receive the credit.";
            const { cents, refusal } = amountOf(amount);
            return refusal || heldRefusal(cents) || reasonRefusal(reason);
          }}
          words={({ recipient, amount }) => `This asks the payer to move ${invoiceMoney(amountOf(amount).cents)} of their credit to ${nameOf(recipient)}. Nothing moves unless the payer accepts.`}
          send={({ recipient, amount, reason }, requestId) => api.post(`${base}/barn-credit-transfers`,
            { request_id: requestId, recipient_user_id: recipient, amount_cents: amountOf(amount).cents, reason: reason.trim(), confirmed: true }, requestConfig)}
          fallback="The proposal could not be sent. Try again; the same request is never sent twice."
          onDone={() => done("Sent to the payer to answer. Nothing moves unless they accept.")} />
      )}
      {shows("overpayment", canOverpay) && (
        <CreditForm {...shared} testId="invoice-barn-credit-overpayment" title="Record Overpayment" confirmLabel="Confirm Payment"
          fields={[{ ...AMOUNT, label: "Amount received ($)" },
            { name: "method", label: "How it was received", placeholder: "Choose how it was received", options: Object.entries(METHODS) },
            { name: "date", label: "Date received", type: "date" }, REASON, { name: "evidence", label: "Supporting record" }]}
          check={({ amount, method, date, reason, evidence }) => {
            const { cents, refusal } = amountOf(amount);
            if (refusal) return refusal;
            if (cents <= owed) return `That is not more than this invoice owes (${invoiceMoney(owed)}). Record it as a payment instead.`;
            if (!METHODS[method]) return "Choose how the money was received.";
            if (!validDate(date)) return "Enter the date the money was received.";
            return reasonRefusal(reason) || (evidence.trim().length < 3 ? "Enter the supporting record, at least 3 characters." : "");
          }}
          words={({ amount }) => {
            const cents = amountOf(amount).cents;
            return `Recording ${invoiceMoney(cents)} received: ${invoiceMoney(owed)} pays this invoice as it stands now, and ${invoiceMoney(cents - owed)} becomes the payer's credit with this barn.`;
          }}
          send={({ amount, method, date, reason, evidence }, requestId) => api.post(`${base}/overpayment`,
            { request_id: requestId, amount_received_cents: amountOf(amount).cents, payment_method: method, received_date: date,
              reason: reason.trim(), evidence_reference: evidence.trim(), confirmed: true }, requestConfig)}
          fallback="The payment could not be recorded. Try again; the same request is never recorded twice."
          onDone={({ amount }, response) => {
            // The server splits the payment by what the invoice owed when it arrived; say the credit it made.
            const made = response?.data?.credit?.amount_cents;
            const received = `Recorded ${invoiceMoney(amountOf(amount).cents)} received.`;
            done(isCents(made) ? `${received} ${invoiceMoney(made)} is now the payer's credit with this barn.` : received);
          }} />
      )}
    </section>
  );
}
