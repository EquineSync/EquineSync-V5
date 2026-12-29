import React, { useCallback, useEffect, useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { readFailure } from "../lib/readFailure";
import { sessionIdentity } from "../lib/api";
import SignInAgain from "./SignInAgain";

// A changed horse, session, date or identity cannot reuse the previous answer.
export function useProgramRead(load, refreshVersion = 0) {
  const [attempt, setAttempt] = useState(0);
  const [answer, setAnswer] = useState(null);
  const seen = useRef(false);
  const session = sessionIdentity?.version();
  const { capture, requestConfig, locked } = useOperationalContext(() => setAnswer(null));
  const retry = useCallback(() => setAttempt(value => value + 1), []);
  useEffect(() => {
    if (locked) return undefined;
    let active = true;
    const current = capture();
    load(requestConfig).then(data => {
      if (active && current() && session === sessionIdentity?.version()) {
        seen.current = true;
        setAnswer({ load, attempt, refreshVersion, session, status: "ready", data });
      }
    }).catch(error => {
      if (active && current() && session === sessionIdentity?.version()) setAnswer({ load, attempt, refreshVersion, session, status: readFailure(error),
        off: error?.response?.status === 404 && error.response.data?.detail === "Not found" });
    });
    return () => { active = false; };
  }, [load, attempt, refreshVersion, locked, capture, requestConfig, session]);
  const latest = answer?.load === load && answer?.attempt === attempt && answer?.session === session &&
    answer.refreshVersion === refreshVersion ? answer : { status: "loading" };
  return { ...(locked ? { status: "signedOut" } : latest), retry, seen: seen.current, capture, requestConfig };
}

export function ProgramReadStatus({ read, name, unavailable, hideInitialRefusal = false }) {
  if (read.status === "signedOut") return <SignInAgain testid="program-update" />;
  if (read.status === "refused") return hideInitialRefusal && read.off && !read.seen ? null : <p role="status">{unavailable}</p>;
  if (read.status === "failed") return <div role="alert"><p>{name} could not be loaded.</p>
    <button type="button" className="btn-secondary min-h-[44px]" onClick={read.retry}>Try again</button></div>;
  return <p role="status">Loading {name.toLowerCase()}…</p>;
}

const CADENCE = { after_each_session: "After each session", weekly: "Weekly", none: "None" };
export function Cadence({ value }) {
  return <p>Trainer’s written-update commitment · {CADENCE[value] || "Unavailable"}</p>;
}

// FF-13-R009: the linked goals shared with the owner, as previewed and published. An update without them shows none.
export const goalLine = goals => Array.isArray(goals) ?
  goals.filter(goal => typeof goal === "string" && goal.trim()).join(" · ") : "";
