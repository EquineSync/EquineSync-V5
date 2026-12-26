// What the open chat shows until the person has allowed their questions to go to the AI provider: the server's notice
// (backend core/assistant/permission.py), which names the provider, a link to the Privacy Policy, and the two answers.
// It is asked once for the account; the server keeps the answer and refuses a question without one, so nothing here
// is stored. Not Now closes the chat, and the rest of the app works as before. The policy opens in a tab of its own, so
// a conversation above the notice is still there after reading it.
import React, { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAssistantAvailability } from "./AssistantAvailability";
import { allowAssistant, refusalOf } from "./assistantApi";
import { ALLOW_LABEL, NOT_NOW_LABEL, PERMISSION_TITLE, PRIVACY_POLICY_LABEL } from "./assistantNames";

const FOCUS = "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-equine-navy";

export default function AssistantPermission({ onNotNow, onUnseen }) {
  const { permission, decide } = useAssistantAvailability();
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const titleId = useId();
  const title = useRef(null);
  const notice = useRef(null);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  // The notice is read from its title: when it comes up, and again when its words have changed. It takes the focus only
  // from the notice itself or from what it replaced (the box and its buttons are gone, so the browser has put it on the
  // body). A person working elsewhere is left there, and the chat's status line, which was there before the notice, says
  // the title instead.
  useEffect(() => {
    const at = document.activeElement;
    if (at === document.body || notice.current?.contains(at)) title.current?.focus();
    else onUnseen(true);
    return () => onUnseen(false);
  }, [permission.version, onUnseen]);

  const allow = async (event) => {
    event.currentTarget.focus();   // not every press of a button focuses it, and the box takes the focus from here
    if (sending) return;
    setSending(true); setError(null);
    try {
      await decide(() => allowAssistant(permission.version));
    } catch (failed) {
      if (live.current) setError(refusalOf(failed).message);
    } finally {
      if (live.current) setSending(false);
    }
  };

  return (
    <section ref={notice} aria-labelledby={titleId} className="mt-1 text-equine-ink" data-testid="assistant-permission">
      <h3 id={titleId} ref={title} tabIndex={-1} className="font-display text-lg focus:outline-none">{PERMISSION_TITLE}</h3>
      {permission.notice.map((paragraph) => <p key={paragraph} className="mt-2 text-sm">{paragraph}</p>)}
      <Link to="/privacy" target="_blank" rel="noopener noreferrer" className={`inline-flex min-h-[44px] items-center text-sm underline ${FOCUS}`}>
        {PRIVACY_POLICY_LABEL}
      </Link>
      {error && <p role="alert" className="text-sm text-equine-clay" data-testid="assistant-permission-error">{error}</p>}
      {/* Not disabled while it is sent: a disabled button would drop the keyboard's place. */}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button type="button" onClick={allow} aria-disabled={sending} data-testid="assistant-allow" className={`btn-primary text-sm ${FOCUS}`}>
          {ALLOW_LABEL}
        </button>
        {onNotNow && (
          <button type="button" onClick={onNotNow} disabled={sending} data-testid="assistant-not-now" className={`btn-secondary text-sm ${FOCUS}`}>
            {NOT_NOW_LABEL}
          </button>
        )}
      </div>
    </section>
  );
}
