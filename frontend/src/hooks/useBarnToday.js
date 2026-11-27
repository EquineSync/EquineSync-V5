import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "./useOperationalRecovery";
import { failureKind } from "../lib/readFailure";

// FF-01-R003 (R003-3): the barn's own day, read once for the operating center. GET /tasks/today is the barn's local day
// (task_engine.today_view, FD-27 fenced) and names it (`local_date`, `timezone`), so the cards that need "today" take the
// barn's date from the server, never from the browser's clock (the lead, 23 Nov 2026). Only the newest read counts; a
// change of person or barn (or a seal before a barn switch) clears it.
// read: loading | answered (data, at) | failed (at, retrying) | refused
export default function useBarnToday() {
  const [read, setRead] = useState({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const { user, capture, requestConfig } = useOperationalContext(() => setRead({ status: "loading" }));
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    const current = capture();
    // A retry keeps the read it retries (failed, or answered in a shape a card refused) with its time, marked retrying;
    // the first read, and one after a change of person or barn, start from loading (neither has a time).
    setRead((previous) => (previous.at ? { ...previous, retrying: true } : { status: "loading" }));
    api.get("/tasks/today", requestConfig)
      .then((response) => { if (current()) setRead({ status: "answered", data: response?.data, at: new Date().toISOString() }); })
      .catch((error) => {
        if (!current()) return;
        setRead(failureKind(error) === "refused" ? { status: "refused" } : { status: "failed", at: new Date().toISOString() });
      });
  }, [capture, requestConfig, attempt]);
  return { read, retry, user };
}

// The barn's local date from that read, or null when the read did not give one.
export const barnLocalDate = (read) => {
  const value = read?.status === "answered" ? read.data?.local_date : null;
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : null;
};
