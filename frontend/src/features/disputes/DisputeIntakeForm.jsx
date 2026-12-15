import React, { useRef, useState } from "react";
import { api } from "../../lib/api";
import { FIELD, LinksEditor, cleanLinks } from "./DisputeFields";
import { LINE_KINDS, OPENABLE_KINDS, ROUTE, dollars, errorInPlaceOfAnswer, newOperationId, refusal } from "./disputeWords";
import useFocusMoves from "./useFocusMoves";

// FF-27-R008: the payer raises a dispute about one invoice (POST /disputes), or
// saves it as a draft. The operation_id is the attempt's idempotency key: a retry
// of the same form sends the same key, whether it is sent or saved as a draft, and
// any change to the form makes a new attempt with a new key. To someone still a
// party to the case that key already made, the server answers with that case as
// it stands now (core open_case, _replay). To someone who no longer is (for
// example, a payer designation that ended after the first try), it answers 404
// "Invoice not found", so a replay never shows them the case or what others have
// written in it since (core _replay_if_party). So that 404 does not mean nothing
// was saved: the first try may have made a case this person can no longer see. It
// is shown in the server's words, as every refusal with a sentence is.
// FF-46-R010: given a `visit` instead of an `invoice`, it is a service complaint about
// that horse's part of the visit (core _visit_subject): no other kind, and no lines.
const AMOUNT = /^\d+(?:\.\d{1,2})?$/;
// The server's own words for a bad line amount (core/dispute_cases.py _lines).
const AMOUNT_WORDS = "A disputed amount is a number above zero and at most the line's amount.";
// No answer, or an error in its place (the app server's own 500 as plain text, a gateway's 502 or 504 page):
// neither says whether the case was saved. A 5xx with the server's own sentence is shown in those words.
const NO_ANSWER = "The answer did not arrive";
const ERROR_BACK = "An error came back";
// The same attempt sent again after one of its tries got no answer or an error in place of one, and refused with no
// sentence of the app's (a gateway's 429 page): that try saved nothing, but the earlier one may have saved the case.
const REFUSED_AFTER = "It was refused with no reason given, and an earlier try of this form ended without an answer or with an error";
const INVOICE_WORDS = { one: "dispute", many: "disputes", listed: "it is listed under Disputes below" };
const VISIT_WORDS = { one: "complaint", many: "complaints", listed: "it is shown with this visit, above this form" };
const checking = (first, words) => `${first}. Reading your ${words.many} again...`;
const notKnown = (first, read, words) => (read
  ? `${first}, so it is not known whether the case was saved. Your ${words.many} were read again: if it was saved, ${words.listed}. Sending or saving this form again unchanged never makes a second case.`
  : `${first}, so it is not known whether the case was saved, and your ${words.many} could not be read again to check. Sending or saving this form again unchanged never makes a second case.`);

export default function DisputeIntakeForm({ invoice, visit, disputes, onDone, onCancel }) {
  const words = visit ? VISIT_WORDS : INVOICE_WORDS;
  const kinds = OPENABLE_KINDS.filter(([kind]) => !Array.isArray(disputes.kinds) || disputes.kinds.includes(kind));
  const [kind, setKind] = useState(visit ? "service_complaint" : kinds[0]?.[0] || "invoice_dispute");
  const [chosen, setChosen] = useState({});   // invoice line index -> amount typed ("" = the whole line)
  const [summary, setSummary] = useState("");
  const [links, setLinks] = useState([]);
  const [busy, setBusy] = useState(false);
  // The form is turned off while it is sent. If it is still here after that, focus goes to the notice that says why.
  const { root, move } = useFocusMoves({ send: busy });
  // Words, or, when it is not known whether the case was saved, { first, since, checking }: which first sentence, the
  // count of reads (of the list or of one case) sent when that answer came (disputes.stamp), and whether the form's
  // own read is still out. Its words are made as the form draws, from whether a list read sent since then is in place: so a
  // notice that said the disputes could not be read again says they were once a later Try again has read them.
  const [notice, setNotice] = useState(null);
  const gate = useRef(false);
  // The attempt: its form, its operation_id, and whether one of its tries got no answer or an error in place of one.
  const attempt = useRef({ key: null, id: null, unanswered: false });

  const items = Array.isArray(invoice?.items) ? invoice.items : [];
  const lineKind = LINE_KINDS.includes(kind);
  const picked = lineKind ? Object.keys(chosen).map(Number).sort((a, b) => a - b) : [];
  const ready = summary.trim().length > 0 && (kind !== "invoice_dispute" || picked.length > 0) && !busy;
  const t = (name) => `dispute-intake-${name}-${(visit || invoice).id}`;
  const noticeWords = !notice || typeof notice === "string" ? notice
    : notice.checking ? checking(notice.first, words) : notKnown(notice.first, disputes.listRead > notice.since, words);

  const toggle = (index) => setChosen((before) => {
    const next = { ...before };
    if (index in next) delete next[index]; else next[index] = "";
    return next;
  });

  const send = async (draft) => {
    if (gate.current || !ready) return;
    const bad = picked.some((index) => {
      const typed = String(chosen[index] || "").trim();
      if (!typed) return false;
      const lineAmount = Number(items[index]?.amount) || 0;
      return !AMOUNT.test(typed) || !(Number(typed) > 0) || Number(typed) > lineAmount;
    });
    if (bad) { setNotice(AMOUNT_WORDS); return; }
    const body = {
      kind, ...(visit ? { visit_id: visit.id, horse_id: visit.horse_id } : { invoice_id: invoice.id }), summary: summary.trim(),
      lines: picked.map((index) => (String(chosen[index] || "").trim() ? { index, amount: Number(String(chosen[index]).trim()) } : { index })),
      links: cleanLinks(links),
    };
    const key = JSON.stringify(body);   // not `draft`: a lost draft followed by a send is the same attempt
    if (attempt.current.key !== key) attempt.current = { key, id: newOperationId(), unanswered: false };
    gate.current = true;
    const current = disputes.capture();
    move((said) => said, "send");
    setBusy(true); setNotice(null);
    try {
      const { data } = await api.post(ROUTE, { ...body, draft, operation_id: attempt.current.id }, disputes.requestConfig);
      if (!current()) return;
      attempt.current = { key: null, id: null, unanswered: false };
      disputes.replace(data);
      onDone(data);
    } catch (error) {
      if (!current()) return;
      const unanswered = !error?.response || errorInPlaceOfAnswer(error);
      if (unanswered) attempt.current.unanswered = true;
      if (unanswered || (attempt.current.unanswered && refusal(error, null) === null)) {
        // The case may have been saved: read the list again before another send is offered, and say so. A refusal
        // with no sentence is never "Nothing was sent" once a try of this attempt got no answer or an error.
        const first = !unanswered ? REFUSED_AFTER : error?.response ? ERROR_BACK : NO_ANSWER;
        const since = disputes.stamp();
        setNotice({ first, since, checking: true });
        await disputes.load();
        if (current()) setNotice({ first, since });
        return;
      }
      setNotice(refusal(error, "The case could not be saved. Nothing was sent."));
      if (error.response.status === 409) disputes.load();   // a case on these lines may already be open: show it
    } finally {
      if (current()) { gate.current = false; setBusy(false); }
    }
  };

  return (
    <form className="mt-3 rounded-lg border border-equine-hairline bg-equine-soft/45 p-4 grid gap-3" data-testid={t("form")}
      onSubmit={(event) => { event.preventDefault(); send(false); }}>
      <p className="text-[12.5px] text-equine-inkMuted">
        EquineSync records the {words.one} and each step; it does not decide it. {kind === "service_complaint"
          ? "The provider answers and may offer remedies; you accept or decline each one, and close the complaint when it is settled."
          : "The provider answers and may propose an outcome; you accept it or appeal, and an appeal goes back to the same provider."} No one is notified: the provider sees it when they open their disputes.
      </p>
      {!visit && (
        <fieldset className="grid gap-1.5" disabled={busy}>
          <legend className="label-eyebrow-muted mb-1">What kind of dispute</legend>
          {kinds.map(([value, label, help]) => (
            <label key={value} className="flex items-start gap-2 text-[13px] text-equine-ink">
              <input type="radio" name={`dispute-kind-${invoice.id}`} value={value} checked={kind === value} onChange={() => setKind(value)} data-testid={t(`kind-${value}`)} />
              <span>{label}<span className="block text-[12px] text-equine-inkMuted">{help}</span></span>
            </label>
          ))}
        </fieldset>
      )}
      {lineKind && (
        <fieldset className="grid gap-1.5" disabled={busy} data-testid={t("lines")}>
          <legend className="label-eyebrow-muted mb-1">{kind === "invoice_dispute" ? "Which lines (at least one)" : "Which lines (optional)"}</legend>
          {items.length === 0 && <p className="text-[12.5px] text-equine-inkMuted">This invoice lists no lines.</p>}
          {items.map((item, index) => (
            <div key={index} className="flex flex-wrap items-center gap-2 text-[13px] text-equine-ink">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={index in chosen} onChange={() => toggle(index)} data-testid={t(`line-${index}`)} />
                {item?.description || `Line ${index + 1}`} · {dollars(item?.amount)}
              </label>
              {index in chosen && (
                <input className={`${FIELD} !w-44`} inputMode="decimal" placeholder="Whole line" aria-label={`Disputed amount for line ${index + 1}`}
                  value={chosen[index]} onChange={(event) => setChosen((before) => ({ ...before, [index]: event.target.value }))} data-testid={t(`amount-${index}`)} />
              )}
            </div>
          ))}
          <p className="text-[12.5px] text-equine-inkMuted">
            Leave the amount blank to dispute the whole line. While the case is open, named lines pause the provider&apos;s automatic payment reminders for this invoice. A case does not stop payment: the invoice can still be paid.
          </p>
        </fieldset>
      )}
      <label className="text-[12.5px] text-equine-inkMuted">{visit ? "Describe what went wrong" : "Describe what is disputed"}
        <textarea className={FIELD} rows={3} maxLength={2000} value={summary} disabled={busy} onChange={(event) => setSummary(event.target.value)} data-testid={t("summary")} />
      </label>
      <div>
        <div className="label-eyebrow-muted mb-1">Linked records (optional)</div>
        <LinksEditor value={links} onChange={setLinks} disabled={busy} testid={t("links")} />
        <p className="text-[12px] text-equine-inkMuted mt-1">The {visit ? "visit" : "invoice"} is linked for you. Records you link stay marked as not verified.</p>
      </div>
      {noticeWords && <p ref={root} tabIndex={-1} role="alert" className="text-[12.5px] text-equine-clay" data-testid={t("notice")}>{noticeWords}</p>}
      <div className="flex flex-wrap gap-3 items-center">
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready} data-testid={t("send")}>{busy ? "Sending..." : "Send to the provider"}</button>
        <button type="button" className="btn-secondary text-[12px]" disabled={!ready} onClick={() => send(true)} data-testid={t("draft")}>Save as draft</button>
        <button type="button" className="text-[12.5px] underline text-equine-inkMuted" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
      <p className="text-[12px] text-equine-inkMuted">{visit ? "Only you see a draft, until you send it." : "A draft is yours alone and holds nothing until you send it."}</p>
    </form>
  );
}
