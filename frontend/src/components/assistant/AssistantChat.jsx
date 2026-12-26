// The in-app AI assistant's chat: the questions and answers of one open conversation, the box to ask in, and Report
// This Answer under each answer. The box is there once the account has allowed its questions to go to the AI provider
// (AssistantPermission.jsx asks); Withdraw Permission under it takes that back. Used by the side panel
// (AssistantPanel.jsx) and the chat's page (pages/AskStead.jsx).
//
// The conversation lives in this component's memory only: nothing is written to the browser's storage, nothing is
// queued, and it is gone when the chat closes (on a phone, when its page is left) or the session ends (sealRecovery
// clears it, so a session ended in another tab leaves nothing on screen). Each question goes with the turns before it
// that fit the server's caps (conversation.js). A report sends that conversation and the answer; the server keeps the
// report.
import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { registerRecoveryLifecycle } from "../../lib/recoveryLifecycle";
import { fmtTime } from "../../lib/api";
import { useAssistantAvailability } from "./AssistantAvailability";
import AssistantPermission from "./AssistantPermission";
import { askQuestion, PLAN_PATH, refusalOf, reportAnswer, withdrawPermission } from "./assistantApi";
import { earlierFor, MAX_QUESTION_CHARS, REPORT_MAX_NOTE_CHARS, reportFor, sourceLinks } from "./conversation";
import {
  ASK_LABEL, ASSISTANT_NAME, CANCEL_LABEL, CHOOSE_PLAN_LABEL, PERMISSION_TITLE, REPORT_ANSWER_LABEL, SEND_REPORT_LABEL,
  WITHDRAW_LABEL,
} from "./assistantNames";

export const INTRO = "Ask about your barn's feed plans and lessons. This conversation is kept only while the chat is open.";
// How long a report is kept is the privacy policy's to say: its 30-day removal waits on the retention job's apply mode.
export const REPORT_INTRO = "This answer and the conversation before it are sent to EquineSync to check.";
export const REPORTED = "Thank you. This answer was reported.";
export const WITHHELD = "Some records about young riders were left out of this answer.";
export const ASKING = "Asking…";
export const DAY_USED = "Today's questions are used up.";
export const NO_ANSWER = "No answer came back. Please try again.";
export const ALLOWED = "You allowed your questions to go to Anthropic.";

const FOCUS = "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-navy";
// A button that reads as a link: underlined words, the full 44px touch height (WCAG 2.5.8 asks 24; the app uses 44).
const LINK_BUTTON = `min-h-[44px] rounded-lg text-sm text-equine-ink underline disabled:opacity-50 ${FOCUS}`;

let nextId = 0;
const newId = () => `turn-${(nextId += 1)}`;

function leftWords({ status, left, mayAsk, resetsAt }) {
  if (status !== "ready") return "";
  if (!mayAsk) {
    const time = resetsAt ? fmtTime(resetsAt) : "";
    return time && time !== "—" ? `${DAY_USED} The daily reset is at ${time}.` : DAY_USED;
  }
  return left === 1 ? "1 question left today." : `${left} questions left today.`;
}

function Sources({ sources, role }) {
  const links = sourceLinks(sources, role);
  if (!links.length) return null;
  return (
    <div className="mt-2 text-sm text-equine-inkMuted" data-testid="assistant-sources">
      <span>Read from: </span>
      {links.map((link, index) => (
        <React.Fragment key={link.key}>
          {index > 0 && ", "}
          {link.to
            ? <Link to={link.to} className="underline text-equine-ink">{link.label}</Link>
            : <span>{link.label}</span>}
        </React.Fragment>
      ))}
    </div>
  );
}

// Report This Answer, its form, and the line that says it was sent, each in the place of the one before.
function ReportControl({ turn, onChange }) {
  const noteId = useId();
  const introId = useId();
  const report = turn.report || { state: "idle" };
  const shown = report.state === "sending" ? "open" : report.state;
  const form = useRef(null);
  // Where the focus goes in what is shown now: the button, the form's note, or the line that says it was sent. It goes
  // there only when it went with what was shown before, by the rule in `ask` below.
  const place = useRef(null);
  const before = useRef(shown);
  useEffect(() => {
    if (before.current === shown) return;
    before.current = shown;
    if (document.activeElement === document.body) place.current?.focus();
  }, [shown]);

  // Not every press of a button focuses it, and what takes the button's place takes the focus from here.
  const show = (event, next) => { event.currentTarget.focus(); onChange(next); };
  const send = async (event) => {
    event.currentTarget.focus();
    if (report.state === "sending") return;
    onChange({ ...report, state: "sending", error: null });
    try {
      await reportAnswer(reportFor({ sent: turn.sent, answer: turn.text, note: report.note }));
      const at = document.activeElement;
      onChange({ state: "sent", focused: at === document.body || Boolean(form.current?.contains(at)) });
    } catch (error) {
      onChange({ ...report, state: "open", error: refusalOf(error).message });
    }
  };
  return (
    <>
      {shown === "idle" && (
        <button type="button" ref={place} data-testid="assistant-report" onClick={(event) => show(event, { state: "open", note: "" })}
          className={`${LINK_BUTTON} mt-1`}>
          {REPORT_ANSWER_LABEL}
        </button>
      )}
      {shown === "open" && (
        <div ref={form} className="mt-2 rounded-lg border border-equine-graphite/40 p-3" data-testid="assistant-report-form">
          {/* The focus goes past this to the note, so the note is described by it: what is sent is heard before it is. */}
          <p id={introId} className="text-sm text-equine-ink">{REPORT_INTRO}</p>
          <label htmlFor={noteId} className="mt-2 block text-sm text-equine-ink">What was wrong? (optional)</label>
          <textarea id={noteId} ref={place} rows={2} maxLength={REPORT_MAX_NOTE_CHARS} value={report.note || ""}
            readOnly={report.state === "sending"} aria-describedby={introId}
            onChange={(event) => onChange({ ...report, note: event.target.value })}
            className="input-luxe mt-1 w-full" data-testid="assistant-report-note" />
          {report.error && <p role="alert" className="mt-1 text-sm text-equine-clay">{report.error}</p>}
          <div className="mt-2 flex gap-2">
            {/* Not disabled while it is sent: a disabled button would drop the keyboard's place. */}
            <button type="button" onClick={send} aria-disabled={report.state === "sending"} data-testid="assistant-report-send"
              className={`btn-secondary text-sm ${FOCUS}`}>
              {SEND_REPORT_LABEL}
            </button>
            <button type="button" onClick={(event) => show(event, { state: "idle" })} disabled={report.state === "sending"}
              className={`${LINK_BUTTON} px-2`}>
              {CANCEL_LABEL}
            </button>
          </div>
        </div>
      )}
      {/* There from the start and filled when the report is sent, so a person who has moved on hears it. One who was in
          the form is brought to it instead, and it is read from there: said by both, it would be heard twice. */}
      <p ref={shown === "sent" ? place : null} tabIndex={shown === "sent" ? -1 : undefined} role={report.focused ? undefined : "status"} data-testid="assistant-reported"
        className={shown === "sent" ? "mt-2 text-sm text-equine-inkMuted focus:outline-none" : undefined}>
        {shown === "sent" ? REPORTED : ""}
      </p>
    </>
  );
}

export default function AssistantChat({ autoFocus = true, onClose }) {
  const { user } = useAuth() || {};
  const availability = useAssistantAvailability();
  const { spend, dayUsed, standing, askAgain, decide } = availability;
  const toAllow = availability.status === "ready" && !availability.permission.given;
  const [turns, setTurns] = useState([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState(null);
  const [withdrawing, setWithdrawing] = useState(false);
  const [noticeUnseen, setNoticeUnseen] = useState(false);
  const inputId = useId();
  const leftId = useId();
  const input = useRef(null);
  const askButton = useRef(null);
  const live = useRef(true);
  // The conversation the next answer belongs to: clearing it (a sealed session) makes a late answer land nowhere.
  const conversation = useRef(0);

  const clear = useCallback(() => {
    conversation.current += 1;
    setTurns([]); setDraft(""); setSending(false); setRefusal(null);
  }, []);
  useEffect(() => {
    live.current = true;
    const unregister = registerRecoveryLifecycle({ seal: async () => { clear(); return true; } });
    return () => { live.current = false; conversation.current += 1; if (typeof unregister === "function") unregister(); };
  }, [clear]);
  // The box takes the focus when the chat opens and when it is back after the notice, by the rule in `ask` below.
  useEffect(() => { if (autoFocus && !toAllow && document.activeElement === document.body) input.current?.focus(); }, [autoFocus, toAllow]);

  // A refusal is said beside the box: out of date once the notice takes the box's place, and once the box is back.
  useEffect(() => { setRefusal(null); }, [toAllow]);

  const left = leftWords(availability);
  const blocked = availability.status === "ready" && !availability.mayAsk;   // today's questions are used up

  const ask = async (event) => {
    event?.preventDefault();
    const question = draft.trim();
    if (!question || sending || blocked || withdrawing) return;
    const mine = conversation.current;
    const earlier = earlierFor(turns);
    const since = standing();
    setSending(true); setRefusal(null);
    try {
      const { data } = await askQuestion({ question, earlier });
      if (!live.current || mine !== conversation.current) return;
      spend(data?.usage);   // the question was counted, answered or not
      if (typeof data?.answer !== "string" || !data.answer) { setRefusal({ message: NO_ANSWER }); return; }
      const sent = [...earlier, { role: "user", text: question }];
      setTurns((now) => [...now, { id: newId(), role: "user", text: question },
        { id: newId(), role: "assistant", text: data.answer, sent, sources: data.sources, withheld: data.withheld }]);
      setDraft((now) => (now.trim() === question ? "" : now));   // words typed while it was asked stay
    } catch (error) {
      if (!live.current || mine !== conversation.current) return;
      const why = refusalOf(error);
      setRefusal(why);
      if (why.dailyLimit) dayUsed();
      // The notice takes the box's place, and the question stays for when it is back. After a newer answer from the
      // person here, the refusal is out of date: the question can just be asked again.
      if (why.askPermission && !askAgain(since)) setRefusal({ message: NO_ANSWER });
    } finally {
      if (live.current && mine === conversation.current) {
        setSending(false);
        // Ask is disabled while a question is out, and the focus goes with it: back to the box for the next one. A
        // person who has moved on, on the page beside the chat or in a report's note, is left where they are. (A click
        // on plain page text puts the focus on the body too, so that person counts as still in the chat.)
        const at = document.activeElement;
        if (at === document.body || at === askButton.current) input.current?.focus();
      }
    }
  };
  // Withdrawing while a question is being answered stops it: the server sends nothing more of it.
  const withdraw = async (event) => {
    event.currentTarget.focus();   // not every press of a button focuses it, and the notice takes the focus from here
    if (withdrawing) return;
    setWithdrawing(true); setRefusal(null);
    try {
      await decide(withdrawPermission);
    } catch (error) {
      if (live.current) setRefusal(refusalOf(error));
    } finally {
      if (live.current) setWithdrawing(false);
    }
  };
  const onKeyDown = (event) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) ask(event);
  };
  const changeReport = (id, report) => setTurns((now) => now.map((turn) => (turn.id === id ? { ...turn, report } : turn)));

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="assistant-chat">
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {turns.length === 0 && !toAllow && <p className="text-sm text-equine-inkMuted" data-testid="assistant-intro">{INTRO}</p>}
        {/* A live log, on the page before the first answer, so a screen reader says each turn as it lands, wherever the
            person is. Turns are added and never drawn again, so it says only the new ones; a report the person is making
            is left out of it. */}
        <div role="log" aria-live="polite" aria-label="Conversation">
          {turns.length > 0 && (
            <ol className="flex flex-col gap-4">
              {turns.map((turn) => (
                <li key={turn.id} data-testid={`assistant-turn-${turn.role}`}
                  className={turn.role === "user" ? "self-end max-w-[85%]" : "max-w-full"}>
                  <p className="text-sm font-semibold text-equine-inkMuted">{turn.role === "user" ? "You" : ASSISTANT_NAME}</p>
                  <div className={turn.role === "user"
                    ? "mt-1 whitespace-pre-wrap rounded-lg bg-equine-soft px-3 py-2 text-equine-ink"
                    : "mt-1 whitespace-pre-wrap text-equine-ink"}>
                    {turn.text}
                  </div>
                  {turn.role === "assistant" && (
                    <>
                      {turn.withheld > 0 && <p className="mt-2 text-sm text-equine-inkMuted">{WITHHELD}</p>}
                      <Sources sources={turn.sources} role={user?.role} />
                      <div aria-live="off"><ReportControl turn={turn} onChange={(report) => changeReport(turn.id, report)} /></div>
                    </>
                  )}
                </li>
              ))}
            </ol>
          )}
        </div>
        {toAllow && <AssistantPermission onNotNow={onClose} onUnseen={setNoticeUnseen} />}
        <div aria-live="polite" className="sr-only" data-testid="assistant-status">
          {sending ? ASKING : noticeUnseen ? PERMISSION_TITLE : ""}
        </div>
      </div>
      {!toAllow && <form onSubmit={ask} className="shrink-0 border-t border-equine-graphite/40 px-4 py-3">
        {refusal && (
          <p role="alert" className="mb-2 text-sm text-equine-clay" data-testid="assistant-refusal">
            {refusal.message}
            {refusal.choosePlan && (
              <> <Link to={PLAN_PATH} className="underline text-equine-ink" data-testid="assistant-choose-plan">{CHOOSE_PLAN_LABEL}</Link></>
            )}
          </p>
        )}
        <label htmlFor={inputId} className="sr-only">Your question</label>
        <textarea id={inputId} ref={input} rows={3} maxLength={MAX_QUESTION_CHARS} value={draft}
          onChange={(event) => setDraft(event.target.value)} onKeyDown={onKeyDown} readOnly={blocked}
          aria-describedby={leftId} placeholder="Ask a question" className="input-luxe w-full" data-testid="assistant-question" />
        <div className="mt-2 flex items-center justify-between gap-3">
          <span id={leftId} className="text-sm text-equine-inkMuted" data-testid="assistant-left">{left}</span>
          <button type="submit" ref={askButton} disabled={sending || blocked || withdrawing || !draft.trim()} data-testid="assistant-ask"
            className={`btn-primary text-sm ${FOCUS}`}>
            {sending ? ASKING : ASK_LABEL}
          </button>
        </div>
        {availability.status === "ready" && (
          <p className="mt-1 text-sm text-equine-inkMuted">
            {ALLOWED}{" "}
            <button type="button" onClick={withdraw} aria-disabled={withdrawing} data-testid="assistant-withdraw" className={LINK_BUTTON}>
              {WITHDRAW_LABEL}
            </button>
          </p>
        )}
      </form>}
    </div>
  );
}
