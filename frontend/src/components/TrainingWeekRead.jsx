import React, { useCallback, useEffect, useState } from "react";
import { readFailure } from "../lib/readFailure";
import SignInAgain from "./SignInAgain";

// A week or a selected record may be overtaken by another date, identity or barn.
export function useWeekRead(load, capture, onSignedOut) {
  const [read, setRead] = useState({ state: "loading" });
  const [attempt, setAttempt] = useState({});
  const retry = useCallback(() => setAttempt(previous => ({ target: previous.target })), []);
  // Refreshing the already displayed week keeps its independent work editor mounted.
  const refresh = useCallback(target => setAttempt({ target, load, capture }), [load, capture]);
  useEffect(() => {
    let live = true;
    const current = capture();
    if (attempt.load === load && attempt.capture === capture) {
      setRead(previous => ({ state: "refreshing", data: previous.data }));
    } else {
      setRead({ state: "loading" });
    }
    load(attempt.target).then(data => {
      if (live && current()) setRead({ state: "ready", data });
    }).catch(error => {
      if (!live || !current()) return;
      const state = readFailure(error);
      if (state === "signedOut") onSignedOut();
      else setRead({ state });
    });
    return () => { live = false; };
  }, [load, capture, onSignedOut, attempt]);
  return { ...read, retry, refresh };
}

export function WeekReadState({ state, name, retry }) {
  if (state === "signedOut") return <SignInAgain testid="training-week" />;
  if (state === "refused") return <p role="status">This view is unavailable.</p>;
  if (state === "loading" || state === "refreshing") return <p role="status">Loading {name}…</p>;
  return <div role="alert">Could not load {name}.{" "}
    <button type="button" className="btn-secondary" onClick={retry}>Try again</button>
  </div>;
}
