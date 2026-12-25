import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { newRequestId, refusalText } from "../lib/recordWrites";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card } from "./Primitives";

// FF-14-R010 (b): the questions families asked this trainer about one of their lessons, each with an Answer box. The
// server lists only questions addressed to this trainer, not yet answered, about lessons they still teach; the answer
// goes to the asker as a message linked to the question. With the feature off the list answers 404 and nothing shows.
// FF-14-R010 (c): a question from the person who pays for the agreement says so, since they may be neither the rider
// nor a guardian.
export const ANSWER_REFUSED = "This answer can't be sent here. Your draft is kept.";
export const EMPTY_ANSWER = "Add your answer before sending.";

function Question({ row, requestConfig, onAnswered }) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const requestId = useRef(null);
  const fieldId = useId();
  const send = async (event) => {
    event.preventDefault();
    if (!draft.trim()) { setError(EMPTY_ANSWER); return; }
    requestId.current = requestId.current || newRequestId();
    setBusy(true); setError(null);
    try {
      await api.post(`/trainer/lesson-questions/${encodeURIComponent(row.id)}/answer`,
        { request_id: requestId.current, body: draft }, requestConfig);
      onAnswered(row.id);
    } catch (err) {
      setError(refusalText(err, ANSWER_REFUSED));
      setBusy(false);
    }
  };
  return <li className="py-3 hairline" data-testid={`lesson-question-row-${row.id}`}>
    <p className="font-medium">{row.subject || "Question about a lesson"}</p>
    <p className="text-sm text-equine-inkMuted">
      {row.rider_name ? `Rider: ${row.rider_name} · ` : ""}From {row.asked_by || "Family member"}{row.relation === "payer" ? ", who pays for this agreement" : ""}{row.asked_at ? ` · ${fmtDate(row.asked_at)}` : ""}
    </p>
    <p className="mt-1 whitespace-pre-line">{row.body}</p>
    <form className="mt-2" onSubmit={send}>
      <label className="block text-sm font-medium" htmlFor={fieldId}>Your answer</label>
      <textarea id={fieldId} className="input block w-full mt-1" rows={3} maxLength={4000} value={draft}
        onChange={(event) => { setDraft(event.target.value); requestId.current = null; }} />
      {error && <p role="alert" className="mt-1 text-sm">{error}</p>}
      <button type="submit" disabled={busy}
        className="mt-2 text-sm px-3 py-1.5 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover tap-44 disabled:opacity-50">
        Send Answer</button>
    </form>
  </li>;
}

export default function LessonQuestions({ className = "mb-6" }) {
  const [rows, setRows] = useState(null);
  const [notice, setNotice] = useState(null);
  const { capture, requestConfig, locked } = useOperationalContext(() => setRows(null));
  const load = useCallback(() => {
    const current = capture();
    api.get("/trainer/lesson-questions", requestConfig).then(({ data }) => {
      if (current()) setRows(Array.isArray(data?.questions) ? data.questions : false);
    }).catch(() => { if (current()) setRows(false); });
  }, [capture, requestConfig]);
  useEffect(() => { if (!locked) load(); }, [load, locked]);
  if (locked || !Array.isArray(rows) || (rows.length === 0 && !notice)) return null;
  const answered = (id) => { setRows((list) => list.filter((row) => row.id !== id)); setNotice("Answer sent."); };
  return <Card className={className} data-testid="lesson-questions">
    <h2 className="font-display text-2xl mb-2">Lesson Questions</h2>
    {notice && <p role="status" className="text-sm">{notice}</p>}
    {rows.length > 0 && <ul>{rows.map((row) => <Question key={row.id} row={row} requestConfig={requestConfig} onAnswered={answered} />)}</ul>}
  </Card>;
}
