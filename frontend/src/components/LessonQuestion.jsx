import React, { useEffect, useId, useRef, useState } from "react";
import { api } from "../lib/api";
import { mayHaveSent, newRequestId, refusalText, SEND_UNCONFIRMED } from "../lib/recordWrites";

// FF-14-R010 (b): Ask Trainer about one use on My Lessons. The server says whether this reader may ask now (can_ask)
// and reads their latest question's state (question). A question goes only to the trainer who teaches the lesson; the
// server decides who else receives it by the minor and guardian rules. A refusal is one sentence and keeps the draft; a
// send whose answer was lost says so, and the same words sent again are stored once.
export const QUESTION_STATE = {
  open: "Question open",
  answered: "Answered",
  not_answered: "Not answered: the trainer you asked no longer teaches this lesson",
};
export const REFUSED = "This question can't be sent here. Your draft is kept.";
export const EMPTY = "Add your question before sending.";

export default function LessonQuestion({ allowanceId, use, requestConfig }) {
  const [sent, setSent] = useState(false);
  const [writing, setWriting] = useState(false);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const requestId = useRef(null);   // kept only while a send may have been stored, so its retry is stored once
  const field = useRef(null);
  const fieldId = useId();
  useEffect(() => { if (writing) field.current?.focus(); }, [writing]);
  const lessonId = use?.lesson?.id;
  const words = QUESTION_STATE[sent ? "open" : use?.question];
  const canAsk = !sent && use?.can_ask === true && typeof lessonId === "string" && typeof allowanceId === "string";
  if (!words && !canAsk) return null;

  const send = async (event) => {
    event.preventDefault();
    if (!draft.trim()) { setError(EMPTY); return; }
    requestId.current = requestId.current || newRequestId();
    setBusy(true); setError(null);
    try {
      await api.post("/my-lessons/questions", { request_id: requestId.current, allowance_id: allowanceId, lesson_id: lessonId,
        body: draft }, requestConfig);
      setSent(true); setWriting(false); setDraft(""); requestId.current = null;
    } catch (err) {
      const unsure = mayHaveSent(err);
      if (!unsure) requestId.current = null;
      setError(unsure ? SEND_UNCONFIRMED : refusalText(err, REFUSED));
    } finally {
      setBusy(false);
    }
  };

  return <div className="mt-1" data-testid={`lesson-question-${lessonId}`}>
    {words && <p className="text-sm" role={sent ? "status" : undefined}>{words}</p>}
    {canAsk && !writing && <button type="button" onClick={() => setWriting(true)}
      className="mt-1 text-sm px-3 py-1.5 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover tap-44">
      Ask Trainer</button>}
    {canAsk && writing && <form className="mt-2" onSubmit={send}>
      <label className="block text-sm font-medium" htmlFor={fieldId}>Your question</label>
      <p className="text-sm text-equine-inkMuted" id={`${fieldId}-hint`}>It goes to the trainer who teaches this lesson.</p>
      <textarea ref={field} id={fieldId} aria-describedby={`${fieldId}-hint`} className="input block w-full mt-1" rows={3} maxLength={4000}
        value={draft} onChange={(event) => { setDraft(event.target.value); requestId.current = null; }} />
      {error && <p role="alert" className="mt-1 text-sm">{error}</p>}
      <div className="mt-2 flex items-center gap-3">
        <button type="submit" disabled={busy}
          className="text-sm px-3 py-1.5 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover tap-44 disabled:opacity-50">
          Send Question</button>
        <button type="button" className="text-sm underline tap-44" onClick={() => { setWriting(false); setError(null); }}>Cancel</button>
      </div>
    </form>}
  </div>;
}
