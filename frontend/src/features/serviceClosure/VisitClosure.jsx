import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, money } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { readFailure } from "../../lib/readFailure";
import { dayLabel, refusal } from "../../lib/providerVisits";
import { MAX_QUESTION, MONEY_WORDS, SERVICE_WORDS, closurePath, invoiceStatus, questionPath, unclear } from "../../lib/serviceClosure";
import ReadProblem from "../../components/ReadProblem";
import SignInAgain from "../../components/SignInAgain";
import { FIELD } from "../disputes/DisputeFields";   // the same field as the complaint form below it

// FF-46-R008: Service & Payment for one horse's part of a provider's visit, opened from its row on the owner side's
// Provider Visits panel. The service state and the money state are read together and shown side by side, each as the
// server says it (GET .../closure); neither is worked out from the other. Ask a Question sends the visit's provider a
// message naming the visit (POST .../question), for the owner and for a minor owner's guardian alike. A concern is
// raised with R010's complaint form, the one complaint control on the row (VisitComplaints), so this view has none.
const WHAT = "This visit's service and payment";

export default function VisitClosure({ horseId, visit }) {
  const testid = `owner-visit-closure-${visit.id}`;
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(null);   // "refused" | "failed" | "signedOut"
  const [retrying, setRetrying] = useState(false);
  const [asking, setAsking] = useState(false);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState(null);
  const [sent, setSent] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setData(null); setAsking(false); setText(""); setSent(false); });
  const readNo = useRef(0);
  const gate = useRef(false);   // one question at a time: a second press while one is out sends nothing

  const load = useCallback(async () => {
    const current = capture();
    const n = ++readNo.current;
    try {
      const { data: body } = await api.get(closurePath(horseId, visit.id), requestConfig);
      if (current() && n === readNo.current) { setData(body); setFailed(null); }
    } catch (err) {
      if (!current() || n !== readNo.current) return;
      const kind = readFailure(err);
      if (kind !== "failed") setData(null);   // refused or signed out: nothing read before is shown any more
      setFailed(kind);
    }
  }, [horseId, visit.id, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const retry = async () => { setRetrying(true); try { await load(); } finally { setRetrying(false); } };

  const send = async (event) => {
    event.preventDefault();
    if (gate.current) return;
    const body = text.trim();
    if (!body) { setProblem({ text: "Write your question." }); return; }
    gate.current = true;
    const current = capture();
    setSending(true); setProblem(null);
    try {
      await api.post(questionPath(horseId, visit.id), { text: body }, requestConfig);
      if (!current()) return;
      setText(""); setAsking(false); setSent(true);
    } catch (err) {
      if (!current()) return;
      // An answer that never came back may still have sent it, so it is never sent again from here.
      setProblem(unclear(err) ? { text: "We couldn't confirm your question was sent. Check your Inbox before sending it again." }
        : err?.response?.status === 401 ? { text: "Sign in again to send your question." }
          : { text: refusal(err, "Your question could not be sent.") });
    } finally {
      gate.current = false;
      if (current()) setSending(false);
    }
  };

  const invoices = data?.money?.invoices || [];
  return (
    <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-soft/45 p-3" data-testid={testid}>
      <h3 className="text-sm font-semibold text-equine-ink">Service & Payment</h3>
      {failed === "signedOut" ? <SignInAgain testid={testid} />
        : failed === "refused" ? <ReadProblem kind="refused" what={WHAT} testid={testid} />
          : !data ? (failed ? <ReadProblem kind="failed" what={WHAT} testid={testid} onRetry={retry} retrying={retrying} />
            : <div role="status" className="text-sm text-equine-inkMuted py-2" data-testid={`${testid}-loading`}>Loading…</div>)
            : (
              <>
                {failed && <ReadProblem kind="failed" stale what={WHAT} testid={testid} onRetry={retry} retrying={retrying} />}
                <dl className="mt-2 grid gap-2 text-sm sm:grid-cols-2">
                  <div>
                    <dt className="text-equine-inkMuted">Service</dt>
                    <dd className="text-equine-ink" data-testid={`${testid}-service`}>{SERVICE_WORDS[data.service?.state] || "See the visit above."}</dd>
                  </div>
                  <div>
                    <dt className="text-equine-inkMuted">Payment</dt>
                    <dd className="text-equine-ink" data-testid={`${testid}-money`}>{MONEY_WORDS[data.money?.state] || "See My Bills."}</dd>
                    {invoices.length > 0 && (
                      <ul className="mt-1 space-y-0.5" data-testid={`${testid}-invoices`}>
                        {invoices.map((invoice) => (
                          <li key={invoice.id} className="text-equine-ink" data-testid={`${testid}-invoice-${invoice.id}`}>
                            {/* A due date only while nothing is on its way to pay it. */}
                            {[money(invoice.total), invoiceStatus(invoice), invoiceStatus(invoice) === "Unpaid" && invoice.due_date ? `Due ${dayLabel(invoice.due_date)}` : null]
                              .filter(Boolean).join(" · ")}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </dl>
                <p className="mt-2 text-sm text-equine-inkMuted">
                  Each is its own record: an unpaid bill doesn't reopen the service, and a closed service doesn't mark a bill paid.
                </p>
                {data.money?.state === "open" && (
                  <Link to="/my-bills" className="underline underline-offset-4 text-equine-ink inline-flex items-center min-h-[44px]" data-testid={`${testid}-bills`}>Open My Bills</Link>
                )}
                {!asking ? (
                  <button type="button" className="btn-secondary min-h-[44px] mt-2 block" data-testid={`${testid}-ask`}
                    onClick={() => { setAsking(true); setProblem(null); setSent(false); }}>Ask a Question</button>
                ) : (
                  <form className="mt-2 grid gap-2" onSubmit={send} data-testid={`${testid}-question`}>
                    <label htmlFor={`${testid}-question-text`} className="text-sm text-equine-ink">
                      Your question to {visit.provider_name || "the provider"} about this visit
                    </label>
                    <textarea id={`${testid}-question-text`} rows={3} maxLength={MAX_QUESTION} value={text} disabled={sending}
                      className={FIELD}
                      onChange={(event) => setText(event.target.value)} data-testid={`${testid}-question-text`} />
                    {problem && <p role="alert" className="text-sm text-equine-clay" data-testid={`${testid}-question-problem`}>{problem.text}</p>}
                    <div className="flex gap-2 flex-wrap">
                      <button type="submit" className="btn-primary min-h-[44px]" disabled={sending} data-testid={`${testid}-question-send`}>
                        {sending ? "Sending…" : "Send Question"}
                      </button>
                      <button type="button" className="btn-secondary min-h-[44px]" disabled={sending}
                        onClick={() => { setAsking(false); setProblem(null); }}>Cancel</button>
                    </div>
                  </form>
                )}
                {sent && (
                  <p role="status" className="mt-2 text-sm text-equine-ink" data-testid={`${testid}-question-sent`}>
                    Sent to the provider. Their reply comes to your Inbox.
                  </p>
                )}
              </>
            )}
    </div>
  );
}
