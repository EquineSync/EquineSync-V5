import React, { useCallback, useEffect, useRef, useState } from "react";
import { readFailure } from "../lib/readFailure";
import SignInAgain from "./SignInAgain";

function transientReadFailure(error) {
  const status = error?.response?.status;
  if (status) return status === 408 || status === 429 || status >= 500;
  return ["ERR_NETWORK", "ECONNABORTED", "ETIMEDOUT"].includes(error?.code);
}

// A week or a selected record may be overtaken by another date, identity or barn.
export function useWeekRead(load, capture, onSignedOut, { retainOnRefreshFailure = false } = {}) {
  const [read, setRead] = useState({ state: "loading" });
  const generation = useRef(0);
  const [attempt, setAttempt] = useState({ id: 0 });
  const retry = useCallback(() => {
    const id = ++generation.current;
    setRead({ state: "loading" });
    setAttempt(previous => ({ target: previous.target, id }));
  }, []);
  // Refreshing the already displayed week keeps its independent work editor mounted.
  const refresh = useCallback(target => {
    setRead(previous => ({ state: "refreshing", data: previous.data }));
    setAttempt({ target, load, capture, id: ++generation.current });
  }, [load, capture]);
  useEffect(() => {
    let live = true;
    const current = capture();
    const isCurrent = () => live && generation.current === attempt.id && current();
    const refreshing = attempt.load === load && attempt.capture === capture;
    if (!refreshing) setRead({ state: "loading" });
    load(attempt.target).then(data => {
      if (isCurrent()) setRead({ state: "ready", data });
    }).catch(error => {
      if (!current()) return;
      const state = readFailure(error);
      // The visit owns a terminal sign-in result even after its requesting editor closes.
      if (state === "signedOut") onSignedOut();
      if (!live || generation.current !== attempt.id) return;
      if (refreshing && retainOnRefreshFailure && transientReadFailure(error)) {
        setRead(previous => ({ state, data: previous.data }));
      } else {
        setRead({ state });
      }
    });
    return () => { live = false; };
  }, [load, capture, onSignedOut, attempt, retainOnRefreshFailure]);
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
