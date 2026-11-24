import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";

// FF-01-R006 (R006-1b): one widget's own read, with its as-of. The read is one of:
// loading | answered (rows, at) | refused (code) | signedOut | failed (at; rows and since kept from the last answer).
// - A refused read (403/404) hides the widget, as a refused refresh removes its rows.
// - A 401 means the sign-in has ended: the rows are cleared, with no stale note, and the widget says to sign in again.
// - A failed refresh never wipes the rows shown: they stay, with the time they are from.
// - An answer `pick` cannot read (it returns null) is a failed read, never "none".
// Only the newest read is applied. `config` is passed to the request only when given; it must be stable (memoised).
// A new path or config (another horse) starts again from loading, so one horse's rows are never shown as another's; a
// `load` kept from before (a refresh after a decision on the last horse) neither reads nor writes.
const failedFrom = (previous, at) => ({
  status: "failed", at, rows: previous.rows || null,
  since: previous.status === "answered" ? previous.at : previous.since || null,
});

// A list answer a widget can show: an array of rows, each a record with its own id, whose shown fields (`shown`) are in
// their own shape. Anything else is a failed read, never a render crash.
export const isRecord = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);
export const isRow = (row) => isRecord(row) && typeof row.id === "string" && row.id.length > 0;
export const isText = (value) => value == null || typeof value === "string";             // shown as text, or absent
export const isTextList = (value) => value == null || (Array.isArray(value) && value.every((item) => typeof item === "string"));
export const listWhere = (shown) => (data) => (Array.isArray(data?.items) && data.items.every((row) => isRow(row) && shown(row))
  ? data.items : null);
export const listOf = listWhere(() => true);

export default function useWidgetRead(path, pick, config) {
  const [read, setRead] = useState({ status: "loading" });
  const seq = useRef(0);
  const shown = useRef(0);      // the newest read whose word on the rows is shown: its answer, or their removal
  const scope = useRef(null);   // the read now shown: this path and config
  const load = useMemo(() => {
    const token = {};
    const run = () => {
      if (scope.current !== token) return Promise.resolve();   // a path or config no longer shown
      const mine = ++seq.current;
      setRead((previous) => (previous.status === "failed" ? { ...previous, retrying: true } : previous));
      return (config === undefined ? api.get(path) : api.get(path, config)).then(
        (response) => {
          if (mine !== seq.current || scope.current !== token) return;
          const rows = pick(response?.data);
          const at = new Date().toISOString();
          if (rows) shown.current = mine;
          setRead((previous) => (rows ? { status: "answered", rows, at } : failedFrom(previous, at)));
        },
        (error) => {
          if (scope.current !== token) return;
          const kind = readFailure(error);
          // A plain failure is said only by the newest read. A refusal or an ended sign-in removes the rows unless a
          // newer read's answer or removal is already shown: it is never lost behind a newer read that merely failed.
          if (kind === "failed" ? mine !== seq.current : mine < shown.current) return;
          if (kind !== "failed") shown.current = mine;
          const at = new Date().toISOString();
          setRead((previous) => (kind === "signedOut" ? { status: "signedOut" }
            : kind === "refused" ? { status: "refused", code: error?.response?.status }
            : { ...failedFrom(previous, at), code: error?.response?.status }));
        });
    };
    run.token = token;
    return run;
  }, [path, pick, config]);
  useEffect(() => {
    scope.current = load.token;
    setRead({ status: "loading" });
    load();
    return () => { seq.current += 1; scope.current = null; };   // a read on its way is never applied after this
  }, [load]);
  // The lead (24 Nov 2026): a row whose decision the server has just confirmed is known to be decided. It is dropped
  // at once, whatever the refresh then does; the other rows stay, and a failed refresh keeps them as they now are.
  const drop = useCallback((id) => {
    setRead((previous) => (Array.isArray(previous.rows)
      ? { ...previous, rows: previous.rows.filter((row) => row.id !== id) } : previous));
  }, []);
  return [read, load, drop];
}
