import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { StatusPill } from "../../components/Primitives";
import {
  AMOUNT, Block, ConfirmStep, FIELD, Links, LinksEditor, Opener, TextStep, cleanLinks, named,
} from "./DisputeFields";
import { ClientRemedies, ProviderRemedies, RemedyList } from "./Remedies";
import {
  GONE, KIND_LABEL, OPEN, OUTCOME_STATE, RESOLUTION, ROUTE, TREATMENT, TREATMENT_STATE, dollars, liveRemedies, nextWords,
  UNRECORDED, errorInPlaceOfAnswer, newOperationId, refusal, sentence, stageOf, statusOf, stepWords,
  carries, offeredWords, recordedWords, remediesOf, treatmentBlocked, when,
} from "./disputeWords";
import useFocusMoves, { into } from "./useFocusMoves";

// FF-27-R008: one dispute case, with the steps this reader may take at its status.
// viewpoint: "payer" (acts for the payer side), "provider" (the respondent), or
// "reader" (reads only: the horse owner of an invoice someone else pays, or a
// co-owner's shared view). The server re-checks every step and fences it on its
// own read. A step it refuses 409 (the case moved, or a rule of its own) or 404,
// or whose answer did not arrive or was an error in its place (disputeWords
// errorInPlaceOfAnswer), is read again and shown as it is. Any other refusal is
// shown in the server's words. What is said after that read depends on its
// answer: only a read that put the case in place is called "read again".
// Accept and Confirm name what they confirm, and evidence, a response and an offered
// remedy carry a request id (run, below), so the server answers each for what was read
// and sent. A service complaint's remedies (FF-46-R010) are in Remedies.jsx.

const UNKNOWN = "The answer did not arrive, so it is not known whether this step was recorded.";
// The app server's own failure (500, plain text) or a gateway's page (502, 504): neither says whether the step was
// recorded (disputeWords.errorInPlaceOfAnswer). A 5xx with the server's own sentence is shown in those words.
const ERRORED = "An error came back, so it is not known whether this step was recorded.";
const NOT_READ_AGAIN = "The case could not be read again, so what is shown may be out of date. Reload the page before trying again.";
// core/dispute_cases.withdraw clears the case's hold; only an invoice case holds anything (a visit complaint has no invoice).
const WITHDRAW = "Withdraw this case? It closes the case.";
const WITHDRAW_INVOICE = "Withdraw this case? It closes the case and releases any hold on the invoice.";
const WITHDRAW_REMEDIES = "Withdraw this case? It closes the case, and the remedies still open on it end.";
const withdrawWords = (row) => (liveRemedies(row).length ? WITHDRAW_REMEDIES : row.invoice_id ? WITHDRAW_INVOICE : WITHDRAW);
// Steps whose send repeats once: the same text sent again carries the same request id until it is answered, so a send
// whose answer was lost and which is sent again adds one item (core/dispute_cases add_evidence, respond, offer_remedy,
// fulfil_remedy: a repeat answers the case and writes nothing). Each step keeps its own id, and each remedy's record
// its own, so sending one does not forget another's. Once the case shown carries the id, what was sent has been seen
// to land, and the same words after that are a new send (disputeWords.carries). The ids live in this view (attempts,
// in run): once the case is closed and opened again, text typed again after a lost answer is a new send, and the
// server adds it.
const REPEAT_ONCE = new Set(["evidence", "response", "remedies", "remedy/fulfil"]);

const outcomeLine = (outcome) => [RESOLUTION[outcome.resolution] || outcome.resolution,
  TREATMENT[outcome.obligation_treatment] || outcome.obligation_treatment,
  outcome.amount != null ? dollars(outcome.amount) : null].filter(Boolean).join(" · ");

export function CaseDetails({ row }) {
  const lines = Array.isArray(row.lines) ? row.lines : [];
  const asked = Array.isArray(row.information_requests) ? row.information_requests : [];
  const responses = Array.isArray(row.responses) ? row.responses : [];
  const evidence = Array.isArray(row.evidence) ? row.evidence : [];
  const history = Array.isArray(row.outcome_history) ? row.outcome_history : [];
  const events = Array.isArray(row.events) ? row.events : [];
  const treatment = row.treatment;
  return (
    <div data-testid={`dispute-details-${row.id}`}>
      {row.details_withheld && (
        <p className="text-[12.5px] text-equine-inkMuted mt-2" data-testid={`dispute-withheld-${row.id}`}>
          Some details are withheld from this view: what was said, the evidence and the notes{row.kind === "service_complaint" ? ", and the remedies" : ""}.
        </p>
      )}
      {row.summary && <Block title="What is disputed"><p className="text-[13px] text-equine-ink whitespace-pre-wrap break-words">{row.summary}</p></Block>}
      {lines.length > 0 && (
        <Block title="Invoice lines named">
          <ul className="text-[12.5px] text-equine-ink space-y-0.5">
            {lines.map((line) => (
              <li key={line.index}>{line.description || `Line ${Number(line.index) + 1}`}: {dollars(line.disputed_amount)} disputed of {dollars(line.line_amount)}</li>
            ))}
          </ul>
          {row.protective_hold && (
            <p className="text-[12.5px] text-equine-inkMuted mt-1" data-testid={`dispute-hold-${row.id}`}>
              While this case is open, the provider&apos;s automatic payment reminders skip this invoice. It can still be paid.
            </p>
          )}
        </Block>
      )}
      {Array.isArray(row.links) && row.links.length > 0 && <Block title="Linked records"><Links links={row.links} /></Block>}
      {asked.length > 0 && (
        <Block title="Questions from the provider">
          <ul className="space-y-1 text-[12.5px]">
            {asked.map((item, index) => (
              <li key={index} className="break-words">
                <div className="text-equine-ink">Q: {item.question}</div>
                <div className="text-equine-inkMuted">{item.answer ? `A: ${item.answer}` : "Not answered yet."}</div>
              </li>
            ))}
          </ul>
        </Block>
      )}
      {responses.length > 0 && (
        <Block title="Provider's responses">
          <ul className="space-y-1 text-[12.5px] text-equine-ink">
            {responses.map((item, index) => <li key={index} className="whitespace-pre-wrap break-words">{item.text} <span className="text-equine-inkMuted">({when(item.at)})</span></li>)}
          </ul>
        </Block>
      )}
      {evidence.length > 0 && (
        <Block title="Evidence">
          <ul className="space-y-1 text-[12.5px] text-equine-ink">
            {evidence.map((item, index) => (
              <li key={index} className="break-words">
                <span className="text-equine-inkMuted">{item.party === "respondent" ? "Provider" : row.source === "provider_visit" ? "Horse's owner" : "Payer"}, {when(item.at)}: </span>
                {item.note || ""}
                <Links links={item.links} />
              </li>
            ))}
          </ul>
        </Block>
      )}
      {row.outcome && (
        <Block title={`Outcome: ${OUTCOME_STATE[row.outcome.state] || row.outcome.state}`} testid={`dispute-outcome-${row.id}`}>
          <p className="text-[12.5px] text-equine-ink">{outcomeLine(row.outcome)}</p>
          {row.outcome.summary && <p className="text-[12.5px] text-equine-ink whitespace-pre-wrap break-words">{row.outcome.summary}</p>}
        </Block>
      )}
      {history.length > 0 && (
        <Block title="Earlier outcomes">
          <ul className="space-y-1 text-[12.5px] text-equine-ink">
            {history.map((item, index) => (
              <li key={index} className="break-words">
                {OUTCOME_STATE[item.state] || item.state}: {outcomeLine(item)}
                {item.appeal && <div className="text-equine-inkMuted">Appeal: {item.appeal}</div>}
                {item.reason && <div className="text-equine-inkMuted">Reason for reopening: {item.reason}</div>}
              </li>
            ))}
          </ul>
        </Block>
      )}
      <RemedyList row={row} />
      {treatment && (
        <Block title="Correction" testid={`dispute-treatment-${row.id}`}>
          <p className="text-[12.5px] text-equine-ink">{TREATMENT[treatment.kind] || treatment.kind}: {TREATMENT_STATE[treatment.state] || treatment.state}</p>
          {treatment.note && <p className="text-[12.5px] text-equine-ink whitespace-pre-wrap break-words">What was done: {treatment.note}</p>}
          <Links links={treatment.links} />
          {(treatment.history || []).map((round, index) => (
            <p key={index} className="text-[12.5px] text-equine-inkMuted break-words">Earlier correction{round.note ? ` (${round.note})` : ""} was said not done: {round.reason}</p>
          ))}
        </Block>
      )}
      {events.length > 0 && (
        <details className="mt-3">
          <summary className="text-[12.5px] text-equine-inkMuted cursor-pointer">Steps recorded ({events.length})</summary>
          <ol className="text-[12.5px] text-equine-inkMuted mt-1 space-y-0.5">
            {events.map((event, index) => <li key={index}>{stepWords(event.step)}, {when(event.at)}</li>)}
          </ol>
        </details>
      )}
    </div>
  );
}

// held, in each form: nothing on this case may be sent until it has been read again (DisputeCaseView).
function EvidenceForm({ busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [note, setNote] = useState("");
  const [links, setLinks] = useState([]);
  const sent = cleanLinks(links);
  const typed = Boolean(note.trim() || sent.length);
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const ready = (note.trim() || sent.length) && !busy && !held;
  return (
    <form className="grid gap-2 mt-2" data-testid={testid}
      onSubmit={(event) => { event.preventDefault(); if (ready) onSubmit({ note: note.trim() || null, links: sent }); }}>
      <label className="text-[12.5px] text-equine-inkMuted">A note
        <textarea className={FIELD} rows={3} maxLength={2000} value={note} disabled={busy} onChange={(event) => setNote(event.target.value)} data-testid={`${testid}-note`} />
      </label>
      <LinksEditor value={links} onChange={setLinks} disabled={busy} testid={`${testid}-links`} />
      <p className="text-[12.5px] text-equine-inkMuted">Evidence is a note and links to records; there is no file upload. Linked records stay marked as not verified.</p>
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Add evidence"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

// A refund or a void is left out: its correction links a billing action (core VERIFIED_TREATMENTS)
// whose id no screen shows, so it could be accepted here but never recorded.
const PROPOSABLE = ["credit", "rework", "other"];

function OutcomeForm({ busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [resolution, setResolution] = useState("partial");
  const [treatment, setTreatment] = useState("credit");
  const [amount, setAmount] = useState("");
  const [summary, setSummary] = useState("");
  const typed = Boolean(summary.trim() || amount.trim());
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const options = resolution === "no_change" ? ["no_change"] : PROPOSABLE;
  const chosen = options.includes(treatment) ? treatment : options[0];
  const needsAmount = chosen === "credit";
  const amountOk = !needsAmount || (AMOUNT.test(amount.trim()) && Number(amount) > 0);
  const ready = summary.trim() && amountOk && !busy && !held;
  const send = (event) => {
    event.preventDefault();
    if (!ready) return;
    onSubmit({ resolution, obligation_treatment: chosen, summary: summary.trim(), ...(needsAmount ? { amount: Number(amount.trim()) } : {}) });
  };
  return (
    <form className="grid gap-2 mt-2 sm:grid-cols-2" onSubmit={send} data-testid={testid}>
      <label className="text-[12.5px] text-equine-inkMuted">Resolution
        <select className={FIELD} value={resolution} disabled={busy} onChange={(event) => setResolution(event.target.value)} data-testid={`${testid}-resolution`}>
          <option value="full">Resolved in full</option>
          <option value="partial">Resolved in part</option>
          <option value="no_change">No change</option>
        </select>
      </label>
      <label className="text-[12.5px] text-equine-inkMuted">What changes on the invoice
        <select className={FIELD} value={chosen} disabled={busy} onChange={(event) => setTreatment(event.target.value)} data-testid={`${testid}-treatment`}>
          {options.map((kind) => <option key={kind} value={kind}>{TREATMENT[kind]}</option>)}
        </select>
      </label>
      {needsAmount && (
        <label className="text-[12.5px] text-equine-inkMuted">Amount in dollars
          <input className={FIELD} inputMode="decimal" value={amount} disabled={busy} onChange={(event) => setAmount(event.target.value)} placeholder="0.00" data-testid={`${testid}-amount`} />
        </label>
      )}
      <label className="text-[12.5px] text-equine-inkMuted sm:col-span-2">Explain the outcome
        <textarea className={FIELD} rows={3} maxLength={2000} value={summary} disabled={busy} onChange={(event) => setSummary(event.target.value)} data-testid={`${testid}-summary`} />
      </label>
      <p className="text-[12.5px] text-equine-inkMuted sm:col-span-2">
        The payer accepts this outcome or appeals it, and an appeal comes back to you. A refund or a void is not offered here: recording either needs its billing-action id, which no screen shows yet.
      </p>
      <div className="flex gap-3 items-center sm:col-span-2">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Propose this outcome"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

// A refund or a void closes the case only by linking its billing action (core record_correction), and no
// screen shows that id yet: the provider page's refund and void receipts drop it (finance_editor_commands).
const CANNOT_RECORD = {
  refund: "Recording a refund needs the refund's billing-action id, which no screen shows yet, so it can't be recorded here. The payer can reopen the accepted outcome or withdraw the case; you can reopen it only once the invoice can no longer take a refund.",
  void: "Recording a void needs the void's billing-action id, which no screen shows yet, so it can't be recorded here. The payer can reopen the accepted outcome or withdraw the case; you can reopen it once the invoice can no longer be voided.",
};

function CorrectionForm({ busy, held, onSubmit, onCancel, onTyped, testid }) {
  const [note, setNote] = useState("");
  const [links, setLinks] = useState([]);
  const typed = Boolean(note.trim() || cleanLinks(links).length);
  useEffect(() => { if (onTyped) onTyped(typed); }, [typed, onTyped]);
  const ready = note.trim() && !busy && !held;
  return (
    <form className="grid gap-2 mt-2" data-testid={testid}
      onSubmit={(event) => { event.preventDefault(); if (ready) onSubmit({ note: note.trim(), links: cleanLinks(links) }); }}>
      <label className="text-[12.5px] text-equine-inkMuted">Say what was done
        <textarea className={FIELD} rows={3} maxLength={2000} value={note} disabled={busy} onChange={(event) => setNote(event.target.value)} data-testid={`${testid}-note`} />
      </label>
      <LinksEditor value={links} onChange={setLinks} disabled={busy} testid={`${testid}-links`} />
      <p className="text-[12.5px] text-equine-inkMuted">The payer confirms it, or says it was not done and it comes back to you.</p>
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={`${testid}-send`}>{busy ? "Sending..." : "Record the correction"}</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function PayerSteps({ row, busy, held, form, setForm, run, typed, invoiceStatus }) {
  const id = row.id;
  const status = row.status;
  const proposed = status === "under_review" && row.outcome?.state === "proposed";
  const treatment = status === "under_review" ? row.treatment?.state : null;
  const open = OPEN.includes(status);
  const t = (name) => `dispute-${name}-${id}`;
  return (
    <div className="grid gap-2">
      {status === "draft" && (
        <div className="flex flex-wrap gap-2 items-center">
          <button type="button" className="btn-primary text-[12px]" disabled={busy || held} onClick={() => run("submit", undefined)} data-testid={t("submit")}>Send to the provider</button>
          <span className="text-[12.5px] text-equine-inkMuted">The provider sees it when they open their disputes.</span>
        </div>
      )}
      {status === "awaiting_information" && (form === "information"
        ? <TextStep label="Your answer" maxLength={2000} button="Send the answer" busy={busy} held={held} onTyped={typed} testid={t("information")}
            onSubmit={(text) => run("information", { text })} onCancel={() => setForm(null)} />
        : <div><Opener label="Answer the question" opens="information" setForm={setForm} busy={busy} testid={t("information-open")} /></div>)}
      {proposed && (
        <div className="grid gap-2" data-testid={t("proposal")}>
          <p className="text-[12.5px] text-equine-inkMuted">
            Accepting takes the proposed outcome as it stands when you confirm. A no-change outcome closes the case; any other outcome waits for the provider&apos;s correction, and any hold stays on until then. An appeal sends it back to the same provider; EquineSync does not decide it.
          </p>
          <div className="flex flex-wrap gap-2">
            <ConfirmStep label="Accept" question="Accept this outcome as it stands now?" confirm="Yes, accept it" busy={busy} held={held} primary version={row.version}
              onConfirm={() => run("outcome/accept", undefined, named("proposal_at", row.outcome?.at))} testid={t("accept")} />
            {form !== "appeal" && <Opener label="Appeal" opens="appeal" setForm={setForm} busy={busy} testid={t("appeal-open")} />}
          </div>
          {form === "appeal" && <TextStep label="Why the proposed outcome is not accepted" maxLength={2000} button="Send the appeal" busy={busy} held={held} onTyped={typed}
            testid={t("appeal")} onSubmit={(text) => run("outcome/appeal", { text })} onCancel={() => setForm(null)} />}
        </div>
      )}
      {treatment === "awaiting_confirmation" && (
        <div className="grid gap-2" data-testid={t("confirmation")}>
          <p className="text-[12.5px] text-equine-inkMuted">The provider recorded the correction. Confirm it only if it was done; that closes the case. If it was not done, it goes back to the provider.</p>
          <div className="flex flex-wrap gap-2">
            <ConfirmStep label="Confirm it was done" question="Confirm the correction was done? This closes the case." confirm="Yes, confirm" busy={busy} held={held} primary version={row.version}
              onConfirm={() => run("correction/confirm", undefined, named("correction_at", row.treatment?.recorded_at))} testid={t("confirm")} />
            {form !== "reject" && <Opener label="It was not done" opens="reject" setForm={setForm} busy={busy} testid={t("reject-open")} />}
          </div>
          {form === "reject" && <TextStep label="What was not done" maxLength={2000} button="Send" busy={busy} held={held} onTyped={typed} testid={t("reject")}
            onSubmit={(text) => run("correction/reject", { text })} onCancel={() => setForm(null)} />}
        </div>
      )}
      {treatment === "awaiting_correction" && UNRECORDED.includes(row.treatment?.kind) && (
        <p className="text-[12.5px] text-equine-inkMuted" data-testid={t("correction-unrecorded")}>
          The provider can&apos;t record this {row.treatment.kind} on these screens yet: it needs a billing-action id that no screen shows. You can reopen the accepted outcome, or withdraw the case.
        </p>
      )}
      {treatment === "awaiting_correction" && (form === "reopen"
        ? <TextStep label="Why the accepted outcome cannot be carried out" maxLength={2000} button="Reopen it" busy={busy} held={held} onTyped={typed} testid={t("reopen")}
            hint="Reopening puts the accepted outcome back under review; any hold stays on." onSubmit={(text) => run("outcome/reopen", { text })} onCancel={() => setForm(null)} />
        : <div><Opener label="Reopen the accepted outcome" opens="reopen" setForm={setForm} busy={busy} testid={t("reopen-open")} /></div>)}
      {row.kind === "service_complaint" && (
        <ClientRemedies row={row} invoiceStatus={invoiceStatus} busy={busy} held={held} form={form} setForm={setForm} run={run} typed={typed} />
      )}
      {open && (form === "evidence"
        ? <EvidenceForm busy={busy} held={held} onTyped={typed} testid={t("evidence")} onSubmit={(body) => run("evidence", body)} onCancel={() => setForm(null)} />
        : <div><Opener label="Add evidence" opens="evidence" setForm={setForm} busy={busy} testid={t("evidence-open")} /></div>)}
      {(status === "draft" || open) && (
        <div>
          <ConfirmStep label="Withdraw" question={withdrawWords(row)} confirm="Yes, withdraw"
            busy={busy} held={held} version={row.version} onConfirm={() => run("withdraw", undefined)} testid={t("withdraw")} />
        </div>
      )}
    </div>
  );
}

function ProviderSteps({ row, busy, held, form, setForm, run, typed, invoiceStatus, visits }) {
  const id = row.id;
  const status = row.status;
  const outcome = row.outcome?.state;
  const treatment = status === "under_review" ? row.treatment : null;
  const pending = outcome === "proposed" || ["awaiting_correction", "awaiting_confirmation"].includes(treatment?.state);
  const discussing = (status === "received" || status === "under_review") && !pending;
  const complaint = row.kind === "service_complaint";
  const responded = Array.isArray(row.responses) && row.responses.length > 0;
  const t = (name) => `dispute-${name}-${id}`;
  return (
    <div className="grid gap-2">
      {status === "submitted" && (
        <div><button type="button" className="btn-primary text-[12px]" disabled={busy || held} onClick={() => run("acknowledge", undefined)} data-testid={t("acknowledge")}>Acknowledge</button></div>
      )}
      {status === "received" && (
        <div><button type="button" className="btn-primary text-[12px]" disabled={busy || held} onClick={() => run("review", undefined)} data-testid={t("review")}>Start the review</button></div>
      )}
      {discussing && (
        <div className="flex flex-wrap gap-2">
          {form !== "response" && <Opener label="Respond" opens="response" setForm={setForm} busy={busy} testid={t("response-open")} />}
          {form !== "request" && <Opener label="Ask for information" opens="request" setForm={setForm} busy={busy} testid={t("request-open")} />}
          {status === "under_review" && !complaint && responded && form !== "outcome" && (
            <Opener label="Propose an outcome" opens="outcome" setForm={setForm} busy={busy} testid={t("outcome-open")} />
          )}
        </div>
      )}
      {discussing && form === "response" && <TextStep label="Your response" maxLength={4000} button="Send the response" busy={busy} held={held} onTyped={typed} testid={t("response")}
        onSubmit={(text) => run("response", { text })} onCancel={() => setForm(null)} />}
      {discussing && form === "request" && <TextStep label="What information is needed" maxLength={1000} button="Ask" busy={busy} held={held} onTyped={typed} testid={t("request")}
        hint="The case waits for their answer." onSubmit={(text) => run("request-information", { text })} onCancel={() => setForm(null)} />}
      {discussing && status === "under_review" && !complaint && !responded && (
        <p className="text-[12.5px] text-equine-inkMuted" data-testid={t("needs-response")}>Record a response before proposing an outcome.</p>
      )}
      {complaint && (
        <ProviderRemedies row={row} invoiceStatus={invoiceStatus} visits={visits} busy={busy} held={held} form={form} setForm={setForm} run={run} typed={typed} />
      )}
      {discussing && form === "outcome" && !complaint && (
        <OutcomeForm busy={busy} held={held} onTyped={typed} testid={t("outcome")} onSubmit={(body) => run("outcome", body)} onCancel={() => setForm(null)} />
      )}
      {status === "under_review" && outcome === "proposed" && (
        <p className="text-[12.5px] text-equine-inkMuted">The payer is deciding on your proposed outcome.</p>
      )}
      {treatment?.state === "awaiting_correction" && (
        <div className="grid gap-2" data-testid={t("correction-due")}>
          {UNRECORDED.includes(treatment.kind)
            ? <p className="text-[12.5px] text-equine-inkMuted" data-testid={t("correction-unrecorded")}>{CANNOT_RECORD[treatment.kind]}</p>
            : form === "correction"
              ? <CorrectionForm busy={busy} held={held} onTyped={typed} testid={t("correction")} onSubmit={(body) => run("correction", body)} onCancel={() => setForm(null)} />
              : <div><Opener label="Record the correction" opens="correction" setForm={setForm} busy={busy} testid={t("correction-open")} /></div>}
          {treatmentBlocked(treatment.kind, invoiceStatus) && (form === "reopen"
            ? <TextStep label="Why the accepted outcome cannot be carried out" maxLength={2000} button="Reopen it" busy={busy} held={held} onTyped={typed} testid={t("reopen")}
                hint="The invoice can no longer take this outcome, so it goes back under review." onSubmit={(text) => run("outcome/reopen", { text })} onCancel={() => setForm(null)} />
            : <div><Opener label="Reopen the accepted outcome" opens="reopen" setForm={setForm} busy={busy} testid={t("reopen-open")} /></div>)}
        </div>
      )}
      {treatment?.state === "awaiting_confirmation" && (
        <p className="text-[12.5px] text-equine-inkMuted">Your correction is recorded. The payer confirms it, or says it was not done and it comes back to you.</p>
      )}
      {OPEN.includes(status) && (form === "evidence"
        ? <EvidenceForm busy={busy} held={held} onTyped={typed} testid={t("evidence")} onSubmit={(body) => run("evidence", body)} onCancel={() => setForm(null)} />
        : <div><Opener label="Add evidence" opens="evidence" setForm={setForm} busy={busy} testid={t("evidence-open")} /></div>)}
    </div>
  );
}

const DONE = {
  submit: () => "Sent. The provider sees it when they open their disputes.",
  withdraw: () => "Withdrawn. The case is closed.",
  information: () => "Your answer is recorded. The provider sees it when they open their disputes.",
  evidence: () => "Evidence added.",
  "outcome/accept": (row) => (row.closed_at ? "Accepted. The case is closed." : "Accepted. The provider records the correction next."),
  "outcome/appeal": () => "Appealed. The case goes back to the provider.",
  "correction/confirm": () => "Confirmed. The case is closed.",
  "correction/reject": () => "Recorded. The correction goes back to the provider.",
  "outcome/reopen": () => "Reopened. The case is back under review.",
  acknowledge: () => "Acknowledged.",
  review: () => "Review started.",
  "request-information": () => "Your question is recorded. They see it when they open their disputes.",
  response: () => "Response recorded.",
  outcome: () => "Outcome proposed. The payer sees it when they open their disputes.",
  correction: (row) => (row.closed_at ? "Correction recorded and checked. The case is closed." : "Correction recorded. The payer confirms it next."),
  remedies: (row, sent) => offeredWords(row, sent.request_id),
  "remedy/decision": (row, sent) => ({ accept: "Accepted.", decline: "Declined.", release: "Released. The provider no longer owes it." }[sent.decision]),
  "remedy/fulfil": (row, sent, path) => recordedWords(row, remediesOf(row).find((remedy) => path === `remedies/${remedy.id}/fulfil`), sent.request_id),
  "remedy/confirm": (row, sent) => (sent.confirmed ? "Confirmed." : "Recorded. The remedy goes back to the provider."),
  close: () => "Closed. The complaint is resolved.",
};
// A remedy's steps name the remedy in their path (remedies/<id>/decision); their words do not depend on which one.
const stepOf = (path) => path.replace(/^remedies\/[^/]+\//, "remedy/");

// What each step form is called when the case moving (a read, or a step that is not the form's own) closes it with
// typed text in it.
const FORM_NAME = {
  information: "answer", appeal: "appeal", reject: "note on what was not done", reopen: "reason for reopening",
  evidence: "evidence", response: "response", request: "request for information", outcome: "proposed outcome",
  correction: "correction", offer: "remedy offer", decline: "reason for declining", release: "reason for releasing it",
  undone: "note on what was not done", record: "record of the remedy",
};
// A form about one remedy is named <form>:<remedy id>.
const formName = (name) => FORM_NAME[name.split(":")[0]];
// unanswered: a send from the form got no answer that says whether it was recorded (it was lost, or an error came
// back in its place), so what was sent may have been. Otherwise nothing typed in it was recorded: it was never sent,
// or the server refused it, and a refused step writes nothing.
const closedWords = ({ name, unanswered }) => (unanswered
  ? `This case changed while your ${formName(name)} was open, so it was closed. What you sent from it may have been recorded: check the case before writing it again.`
  : `This case changed while your ${formName(name)} was open, so it was closed and what was typed in it was not recorded. Check the case before writing it again.`);

export default function DisputeCaseView({ row, viewpoint, disputes, invoiceStatus, visits }) {
  // The step form that is open, with the case's version when it was opened. Every write raises the version
  // (core/dispute_cases._act), so once a read brings the case at a higher version it has moved since the form was
  // opened: the form is closed, and what was typed into it with it. Versions shown never go down (useDisputes keeps
  // the newer of two reads), so a form closed this way does not come back by itself when the case returns to a status
  // that offers it.
  // The open form also keeps whether it holds typed text (typed, as the form reports it) and whether a send from it got
  // no answer that says if it was recorded (unanswered, set by run).
  const [opened, setOpened] = useState(null);
  const form = opened && opened.version >= row.version ? opened.name : null;
  const setForm = (name) => setOpened(name ? { name, version: row.version } : null);
  const typed = useCallback((has) => setOpened((was) => (was && Boolean(was.typed) !== has ? { ...was, typed: has } : was)), []);
  // One step at a time per case. The step in flight and its answer are kept in useDisputes, not
  // here, so closing and reopening this view while a step is out neither forgets nor repeats it.
  const step = disputes.steps?.[row.id] || {};
  const busy = Boolean(step.busy);
  // What was said of an answered step (said.at, in run: the case's version then) goes once the case is shown at a
  // higher version: it has moved on, and "confirms it next" may no longer be so. A refusal stays until the next step.
  const notice = !step.notice || step.notice.at < row.version ? null : step.notice;
  const shown = useRef(row.version);
  shown.current = row.version;
  // When the open form (above) is closed by a higher version with typed text in it, the case says so, once, naming the
  // form, after its notice: what was typed went with it (useDisputes.formClosed). Only the form's own step closes the
  // form itself (run's setForm: its answer, or its lost or errored answer read again at a higher version), and then
  // nothing more is said than its answer. Any other step's answer, the form's own refusal (409, 404) read again at a
  // higher version, and any read close it through the version. Nothing is said while a step on this case is out (busy):
  // settle puts that step's notice in place when it answers, and the words follow it, saying what was sent from the
  // form may have been recorded if run marked its send unanswered.
  const { formClosed } = disputes;
  const told = useRef(null);
  useEffect(() => {
    if (busy || !opened || opened.version >= row.version || told.current === opened) return;
    told.current = opened;
    if (opened.typed) formClosed(row.id, closedWords(opened));
  }, [busy, opened, row.version, row.id, formClosed]);
  // A notice that waits for a read (onceRead: an answer that was lost, an error in its place, or refused 404 or 409,
  // and a re-read that failed too) holds every step on this case: nothing can be sent until the case has been read again, by "Read the case
  // again" (useDisputes.refresh) or a later list read (useDisputes.load), sent after the notice's stamp. Either puts
  // the notice's onceRead words in place, so the notice and what can be sent go by one fact. A step whose answer was
  // lost may still have been recorded: the read says so by the case's version. Typed text, Cancel and the buttons
  // that open a form stay available.
  const held = Boolean(notice?.onceRead);
  // "Read the case again" is busy only for the hold it was pressed for, named by that notice's stamp (null: the
  // button is not busy). A later hold has a later stamp, which a read still out from before cannot lift, so the later hold offers its
  // own read; and the earlier read, landing, leaves the later one's busy state alone.
  const reading = useRef(null);
  const [readingFor, setReadingFor] = useState(null);
  const readingNow = held && readingFor === notice.since;
  // Where focus goes (useFocusMoves): into the form a button opens; from Cancel, back to that button, or to the words in
  // its place; after a step is answered, to the notice; after "Read the case again", to the notice, or back to that
  // button if the read failed; after "Read your visits again", to what took that button's place, or if the button is
  // still there it is left alone, unless what had focus went away.
  // When a read takes away what has focus and none of these is waiting, it goes to the start of the form it was in; if
  // that went too, to the notice, or with none to the line that says who acts next. That waits for a step that is out,
  // and for the words about a form closed with typed text in it (above).
  const telling = Boolean(opened?.typed) && opened.version < row.version && told.current !== opened;
  const noticeAt = useRef(null);
  const { root, move } = useFocusMoves({ step: busy, read: readingNow, visits: visits?.status === "loading", instead: busy || telling },
    () => noticeAt.current || document.getElementById(`dispute-next-${row.id}`));
  const rereadAt = useRef(null);
  const choose = (name) => {
    const remedy = root.current.querySelector("form")?.closest("[role='group']");
    move(name ? (view) => into(view.querySelector("form"))
      : (view) => [...view.querySelectorAll("[data-opens]")].find((button) => button.dataset.opens === form) || into(remedy));
    setForm(name);
  };
  const ownVisits = visits && {
    ...visits,
    read: (event) => {
      const button = event.currentTarget;
      const place = button.closest("[role='group']") || button.closest("form");
      move((_, lost) => {
        if (!button.isConnected) return into(place);
        // lost: what had focus went away since the press, and it was not this button. A reader who is back on it stays.
        return lost && document.activeElement !== button ? null : document.activeElement;
      }, "visits");
      visits.read();
    },
  };
  const readAgain = async () => {
    const since = notice?.since;
    if (reading.current === since) return;
    reading.current = since;
    move(() => rereadAt.current || noticeAt.current, "read");
    setReadingFor(since);
    try {
      await disputes.refresh(row.id);   // answers null on a failed read: the notice and the hold stay as they are
    } finally {
      if (reading.current === since) {
        reading.current = null;
        setReadingFor(null);
      }
    }
  };

  // The request id of each step being sent that repeats once (REPEAT_ONCE), by step: kept for the same text, renewed
  // when it changes or the case shown carries it, cleared once a send of that step is answered with the case.
  const attempts = useRef({});
  const run = async (path, body, names) => {
    if (held || !disputes.claim(row.id)) return false;
    move(() => noticeAt.current, "step");
    const current = disputes.capture();
    // The open form's own send: a form's step sends a body, a step with no form sends none (names, if any, say what a
    // one-click step confirms; they do not make it a form's). Only a form's step closes the open form itself, so
    // nothing is said of what was typed in it; any other step leaves it to its version (above).
    const fromForm = body !== undefined;
    let sent = fromForm || names ? { ...body, ...names } : undefined;
    if (REPEAT_ONCE.has(stepOf(path))) {
      const key = JSON.stringify(body);
      const last = attempts.current[path];
      if (last?.key !== key || carries(row, last.id)) attempts.current[path] = { key, id: newOperationId() };
      sent = { ...sent, request_id: attempts.current[path].id };
    }
    let said = null;
    try {
      const { data } = await api.post(`${ROUTE}/${row.id}/${path}`, sent, disputes.requestConfig);
      if (!current()) return false;
      delete attempts.current[path];
      disputes.replace(data);
      if (fromForm) setForm(null);
      const done = (DONE[stepOf(path)] || (() => "Recorded."))(data || {}, sent || {}, path);
      said = { ...(typeof done === "string" ? { ok: true, text: done } : done), at: Math.max(data?.version || 0, shown.current || 0) };
      return true;
    } catch (error) {
      if (!current()) return false;
      const status = error?.response?.status;
      const refusedHere = status === 409 || status === 404;
      if (refusedHere || !error?.response || errorInPlaceOfAnswer(error)) {
        // A refusal (409: the case moved, or a rule of the server's own; 404: disputes are switched off, or the server
        // does not find the case for this reader), a lost answer, or an error in its place: the server's own read is
        // what is true now, and that read's answer decides the words. A case that left the list (GONE: its read was
        // answered 404, because this reader is no longer a party to it or disputes are switched off) has no row to
        // say anything under. A send of theirs whose answer was lost may still have been recorded there (core _act
        // refuses someone who is no longer a party before it looks for a repeat), but they can no longer read it.
        // The stamp is taken now, before the read: a read sent from here on, of the list or of
        // this case, reads the case as it stands after this answer.
        const since = disputes.stamp();
        const fresh = await disputes.refresh(row.id);
        if (current() && fresh !== GONE) {
          // What was typed stays in its form unless a read shows the case moved: a higher version, since every write
          // raises it. A refused answer (409, 404) records nothing: the server refuses before any write, for a version
          // conflict, a rule of its own such as a cap, disputes switched off, or a case it does not find for this
          // reader. So it is left to the version rule: at a higher version the form closes through its version and
          // the case says what was typed was not recorded (above), or that it may have been if an earlier send from it
          // went unanswered; at the same version it stays open, the server's words in the notice; with no read, it is
          // held until one.
          if (fromForm && !refusedHere) {
            // A lost or errored answer does not say whether the step was recorded. At a higher version the step's own
            // write may be what moved the case, so the form closes here and the notice says to check the case. At the
            // same version this step had not been recorded when the case was read, but a write still under way could
            // be recorded after that; when the case could not be read again, it is not known at all. Either way the
            // notice says to check the case first, and the form, still open or already closed by a read that landed
            // while the send was out, is marked so that the words that follow (above) say what was sent may have been
            // recorded.
            if (fresh && fresh.version > row.version) setForm(null);
            else setOpened((was) => was && { ...was, unanswered: true });
          }
          const first = status === 409 ? refusal(error, "The case changed.")
            : status === 404 ? sentence(refusal(error, "The case was not found."))
              : error?.response ? ERRORED : UNKNOWN;
          const read = `${first} ${refusedHere ? "The case was read again; this is where it stands now." : "The case was read again; check it before trying again."}`;
          // onceRead: what this notice becomes once a read sent after the stamp has read the case again (a list read,
          // useDisputes.load, or "Read the case again", useDisputes.refresh). If a list read sent since the stamp is
          // already in place, the case has been read again and the notice says so now.
          said = fresh || disputes.readSince(since) ? { ok: false, text: read }
            : { ok: false, text: `${first} ${NOT_READ_AGAIN}`, onceRead: read, since };
        }
      } else {
        said = { ok: false, text: refusal(error, "This step was refused. Nothing was changed.") };
      }
      return false;
    } finally {
      if (current()) disputes.settle(row.id, said);
    }
  };

  return (
    <div ref={root} data-case={row.id} className="mt-2 border-t border-equine-hairline pt-2" data-testid={`dispute-case-${row.id}`}>
      <CaseDetails row={row} />
      {viewpoint === "reader" && (
        <p className="text-[12.5px] text-equine-inkMuted mt-3" data-testid={`dispute-reader-${row.id}`}>You can read this case. The payer acts on it.</p>
      )}
      {(viewpoint === "payer" || viewpoint === "provider") && (
        <div className="mt-3" data-testid={`dispute-steps-${row.id}`}>
          {viewpoint === "payer"
            ? <PayerSteps row={row} busy={busy} held={held} form={form} setForm={choose} run={run} typed={typed} invoiceStatus={invoiceStatus} />
            : <ProviderSteps row={row} busy={busy} held={held} form={form} setForm={choose} run={run} typed={typed} invoiceStatus={invoiceStatus} visits={ownVisits} />}
        </div>
      )}
      {(notice || step.formClosed) && (
        <p ref={noticeAt} tabIndex={-1} role="status" className={`text-[12.5px] mt-2 ${notice?.ok && !step.formClosed ? "text-equine-ink" : "text-equine-clay"}`}
          data-testid={`dispute-notice-${row.id}`}>{[notice?.text, step.formClosed].filter(Boolean).join(" ")}</p>
      )}
      {held && (
        <button ref={rereadAt} type="button" className="text-[12.5px] underline text-equine-inkMuted mt-1" disabled={readingNow}
          onClick={readAgain} data-testid={`dispute-reread-${row.id}`}>
          {readingNow ? "Reading the case..." : "Read the case again"}
        </button>
      )}
    </div>
  );
}

// One line per case for a list: kind, status in words, what it waits on, who acts next.
export function CaseHeadline({ row, viewpoint, subject, invoiceStatus, reworkStuck }) {
  const [tone, words] = statusOf(row);
  const stage = stageOf(row);
  return (
    <div>
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-[13.5px] text-equine-ink">{KIND_LABEL[row.kind] || String(row.kind || "Dispute").replace(/_/g, " ")}</span>
        {subject && <span className="text-[12.5px] text-equine-inkMuted">· {subject}</span>}
        <StatusPill tone={tone}>{words}</StatusPill>
      </div>
      <div id={`dispute-next-${row.id}`} tabIndex={-1} className="text-[12.5px] text-equine-inkMuted mt-0.5" data-testid={`dispute-next-${row.id}`}>
        {stage ? `${stage}. ` : ""}{nextWords(row, viewpoint, invoiceStatus, reworkStuck)}
      </div>
      <div className="text-[12px] text-equine-inkMuted">
        Opened {when(row.created_at)}{Number(row.disputed_amount) > 0 ? ` · ${dollars(row.disputed_amount)} disputed` : ""}{row.closed_at ? ` · closed ${when(row.closed_at)}` : ""}
      </div>
    </div>
  );
}
