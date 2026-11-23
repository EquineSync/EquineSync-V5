import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { failureKind } from "../lib/readFailure";

// FF-01-R006 (R006-1b): one widget's own read, with its as-of. The read is one of:
// loading | answered (rows, at) | refused (code) | failed (at; rows and since kept from the last answer).
// - A refused read (403/404) hides the widget, as a refused refresh removes its rows.
// - A failed refresh never wipes the rows shown: they stay, with the time they are from.
// - An answer `pick` cannot read (it returns null) is a failed read, never "none".
// Only the newest read is applied. `config` is passed to the request only when given; it must be stable (memoised).
// A new path or config (another horse) starts again from loading, so one horse's rows are never shown as another's.
const failedFrom = (previous, at) => ({
  status: "failed", at, rows: previous.rows || null,
  since: previous.status === "answered" ? previous.at : previous.since || null,
});

export default function useWidgetRead(path, pick, config) {
  const [read, setRead] = useState({ status: "loading" });
  const seq = useRef(0);
  const load = useCallback(() => {
    const mine = ++seq.current;
    setRead((previous) => (previous.status === "failed" ? { ...previous, retrying: true } : previous));
    return (config === undefined ? api.get(path) : api.get(path, config)).then(
      (response) => {
        if (mine !== seq.current) return;
        const rows = pick(response?.data);
        const at = new Date().toISOString();
        setRead((previous) => (rows ? { status: "answered", rows, at } : failedFrom(previous, at)));
      },
      (error) => {
        if (mine !== seq.current) return;
        const at = new Date().toISOString();
        setRead((previous) => (failureKind(error) === "refused"
          ? { status: "refused", code: error?.response?.status } : { ...failedFrom(previous, at), code: error?.response?.status }));
      });
  }, [path, pick, config]);
  useEffect(() => {
    setRead({ status: "loading" });
    load();
    return () => { seq.current += 1; };   // a read still on its way is never applied after the widget leaves
  }, [load]);
  return [read, load];
}
