import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { mayHaveSent, newRequestId, refusalText, SEND_UNCONFIRMED } from "../lib/recordWrites";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card } from "./Primitives";

// FF-14-R010 (b): the questions families asked this trainer about one of their lessons, each with an Answer box. The
// server lists only questions this trainer can still answer; the answer goes to the asker as a message linked to the
// question. With the feature off the list answers 404 and nothing shows; a list that can't be read says so.
// FF-14-R010 (c): a question from the person who pays for the agreement says so, since they may be neither the rider
// nor a guardian.
export const ANSWER_REFUSED = "This answer can't be sent here. Your draft is kept.";
export const EMPTY_ANSWER = "Add your answer before sending.";
export const UNREAD = "Lesson questions couldn't be loaded. Try again.";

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
      const unsure = mayHaveSent(err);
      if (!unsure) requestId.current = null;
      setError(unsure ? SEND_UNCONFIRMED : refusalText(err, ANSWER_REFUSED));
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
  const [rows, setRows] = useState(null);   // null: not read, or nothing to show here
  const [unread, setUnread] = useState(false);
  const [notice, setNotice] = useState(null);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setRows(null); setUnread(false); });
  const load = useCallback(() => {
    const current = capture();
    api.get("/trainer/lesson-questions", requestConfig).then(({ data }) => {
      if (!current()) return;
      const read = Array.isArray(data?.questions);
      setRows(read ? data.questions : null); setUnread(!read);
    }).catch((err) => { if (current()) { setRows(null); setUnread(![401, 403, 404].includes(err?.response?.status)); } });
  }, [capture, requestConfig]);
  useEffect(() => { if (!locked) load(); }, [load, locked]);
  if (locked || (!unread && (!rows || (rows.length === 0 && !notice)))) return null;
  const answered = (id) => { setRows((list) => list.filter((row) => row.id !== id)); setNotice("Answer sent."); };
  return <Card className={className} data-testid="lesson-questions">
    <h2 className="font-display text-2xl mb-2">Lesson Questions</h2>
    {notice && <p role="status" className="text-sm">{notice}</p>}
    {unread && <div role="alert" className="text-sm">
      <p>{UNREAD}</p>
      <button type="button" className="btn-secondary mt-2" onClick={load}>Try Again</button>
    </div>}
    {rows?.length > 0 && <ul>{rows.map((row) => <Question key={row.id} row={row} requestConfig={requestConfig} onAnswered={answered} />)}</ul>}
  </Card>;
}
