// Whether the signed-in person may ask the in-app AI assistant, read once from the server for the person and the barn
// the app is in (GET /api/assistant/chat/availability), and shared by the chat button, the side panel and the chat's
// page. The server decides: the switch (404 while it is off), the account, the payment and the day's counts.
//
// It also says whether the account has allowed its questions to go to the AI provider (``permission``), with the notice
// to show until it has. ``decide`` sends the person's answer and keeps what the server then says.
//
// The read reserves nothing and nothing is stored. It is read again when the person, their role or the barn changes
// (lib/api.js signals each change of who is signed in and which barn is active), and when the connection comes back
// after a read that could not reach the server. A later read that fails leaves an open chat as it is: the next question
// says what the server refuses, and the conversation is not lost to a dropped connection. ``scope`` names that person and barn: the chat is keyed by it, so a
// conversation never outlives the person or barn it was asked in.
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useAuth } from "../../context/AuthContext";
import { activeBarn, sessionIdentity, subscribeAuthorityChanges, tokens } from "../../lib/api";
import { permissionOf, readAvailability, refusalOf } from "./assistantApi";

const Availability = createContext(null);

const OFF = Object.freeze({ status: "off" });
const LOADING = Object.freeze({ status: "loading" });

// Who is signed in and which barn is active, as one string. A re-confirmation of the same session keeps it; another
// person, another barn, or credentials that are gone change it.
function authority() {
  try {
    const identity = sessionIdentity.get();
    return JSON.stringify([identity?.userId || null, activeBarn.get() || identity?.barnId || null,
      Boolean(sessionIdentity.credentialsCurrent() && tokens.getAccess())]);
  } catch {
    return "";
  }
}

// subscribeAuthorityChanges returns its own cleanup; a stand-in that returns none must not break the screen.
function subscribe(listener) {
  const unsubscribe = subscribeAuthorityChanges(listener);
  return typeof unsubscribe === "function" ? unsubscribe : () => {};
}

export function AssistantAvailabilityProvider({ children }) {
  const { user } = useAuth() || {};
  const signedIn = useSyncExternalStore(subscribe, authority);
  const current = signedIn.endsWith(",true]");   // the session's credentials are the ones confirmed (authority())
  // Nothing is read without a confirmed session (a sign-out clears the credentials before the person), nor for an
  // owner who must pay first, who has no product reads.
  const skip = !user?.id || !current || Boolean(user?.payment_required);
  const scope = `${user?.id || ""}|${user?.role || ""}|${signedIn}`;
  const [state, setState] = useState(skip ? OFF : LOADING);
  const generation = useRef(0);

  const read = useCallback(async () => {
    const mine = ++generation.current;
    if (skip) { setState(OFF); return; }
    setState((now) => (now.status === "ready" ? now : LOADING));
    try {
      const { data } = await readAvailability();
      if (mine !== generation.current) return;
      // Only the server's own answer counts: a 200 without it shows nothing.
      const permission = permissionOf(data?.permission);
      if (typeof data?.may_ask !== "boolean" || !permission) { setState(OFF); return; }
      setState({
        status: "ready",
        permission,
        mayAsk: data.may_ask,
        left: Number.isFinite(data.questions_left_today) ? data.questions_left_today : 0,
        resetsAt: typeof data.resets_at === "string" ? data.resets_at : null,
      });
    } catch (error) {
      if (mine !== generation.current) return;
      const refusal = refusalOf(error);
      setState((now) => (now.status === "ready" ? now : refusal.off ? OFF : { status: "refused", refusal }));
    }
  }, [skip]);

  // Another person or barn starts from nothing: the last one's answer is never shown for them.
  useEffect(() => {
    setState(skip ? OFF : LOADING);
    read();
    return () => { generation.current += 1; };
  }, [read, skip, scope]);

  const offline = state.status === "refused" && Boolean(state.refusal?.offline);
  useEffect(() => {
    if (!offline) return undefined;
    const again = () => read();
    window.addEventListener("online", again);
    return () => window.removeEventListener("online", again);
  }, [offline, read]);

  // After an answer: the server's own count of what is left (the answer's usage), with no second read.
  const spend = useCallback((usage) => {
    if (!usage || !Number.isFinite(usage.questions_left_today)) return;
    setState((now) => (now.status !== "ready" ? now : {
      ...now,
      left: usage.questions_left_today,
      mayAsk: usage.questions_left_today > 0,
      resetsAt: typeof usage.resets_at === "string" ? usage.resets_at : now.resetsAt,
    }));
  }, []);
  // The day ran out between the read and a question (the server answered 429).
  const dayUsed = useCallback(() => {
    setState((now) => (now.status !== "ready" ? now : { ...now, mayAsk: false, left: 0 }));
  }, []);

  // The server refused a question for want of the permission (withdrawn on another device, or new words): the notice
  // the last answer brought is shown again. If it is not the current one, allowing it is refused and it is read again.
  // ``since`` is ``standing()`` from when the question was sent: a refusal older than an answer the person has given
  // here, or is giving, changes nothing, and false says so. An answer that failed doesn't count (``decide``).
  const answers = useRef(0);
  const standing = useCallback(() => answers.current, []);
  const askAgain = useCallback((since) => {
    if (answers.current > since) return false;
    setState((now) => (now.status !== "ready" ? now : { ...now, permission: { ...now.permission, given: false } }));
    return true;
  }, []);
  // Allowing or withdrawing: the server's answer to the latest one is what shows, for the person and barn it was asked
  // in, and a read or another answer under way before it is dropped. When the notice is not the current one, or no
  // answer came back (it may have been recorded all the same), where it stands is read again; the refusal is the
  // caller's to show.
  const decide = useCallback(async (request) => {
    const mine = ++generation.current;
    answers.current += 1;
    try {
      const { data } = await request();
      const permission = permissionOf(data);
      if (mine !== generation.current || !permission) return;
      setState((now) => (now.status !== "ready" ? now : { ...now, permission }));
    } catch (error) {
      answers.current -= 1;
      const why = refusalOf(error);
      if (mine === generation.current && (why.askPermission || why.offline)) await read();
      throw error;
    }
  }, [read]);

  const value = useMemo(() => ({ ...state, scope, spend, dayUsed, standing, askAgain, decide }),
    [state, scope, spend, dayUsed, standing, askAgain, decide]);
  return <Availability.Provider value={value}>{children}</Availability.Provider>;
}

const NONE = Object.freeze({
  status: "off", scope: "", spend: () => {}, dayUsed: () => {}, standing: () => 0, askAgain: () => false,
  decide: async () => {},
});

// Outside the provider the assistant is off: nothing shows and nothing is read.
export function useAssistantAvailability() {
  return useContext(Availability) || NONE;
}
