import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";
import { isRow } from "../hooks/useWidgetRead";

// Each picker is mounted for one authenticated planner or selected open work record.
export function useWorkOptions(path, requestConfig, valid, onUnavailable) {
  const [request, setRequest] = useState({ cursor: null });
  const [read, setRead] = useState({ status: "loading", rows: [], next: null });
  useEffect(() => {
    let live = true;
    const { cursor } = request;
    const config = cursor ? { ...requestConfig, params: { cursor } } : requestConfig;
    async function load() {
      try {
        const { data } = await api.get(path, config);
        if (!live) return;
        const next = data?.next_cursor;
        if (!Array.isArray(data?.items) || !data.items.every(row => isRow(row) && valid(row)) ||
          !(next === null || (typeof next === "string" && next && next !== cursor && data.items.length))) {
          throw new Error("Invalid options page");
        }
        setRead(previous => ({ status: "ready", next, rows: cursor ? [...previous.rows, ...data.items] : data.items }));
      } catch (error) {
        if (!live) return;
        const kind = readFailure(error);
        if (kind !== "failed") {
          setRead({ status: kind, rows: [], next: null });
          onUnavailable(kind);
        } else if (error?.response?.status === 409) {
          setRead({ status: "failed", code: 409, rows: [], next: null });
        } else {
          setRead(previous => ({ ...previous, status: "failed" }));
        }
      }
    }
    load();
    return () => { live = false; };
  }, [path, requestConfig, request, valid, onUnavailable]);

  function loadPage() {
    setRead(previous => ({ ...previous, status: "loading" }));
    setRequest({ cursor: read.next });
  }
  function reload() {
    setRead({ status: "loading", rows: [], next: null });
    setRequest({ cursor: null });
  }
  return { ...read, loadPage, reload };
}

export function OptionPages({ read, noun, disabled, pickerRef, emptyMessage, refreshEmpty = true }) {
  const button = useRef(null);
  const emptyStatus = useRef(null);
  const [pendingLabel, setPendingLabel] = useState(null);
  const { status, next, rows } = read;
  const loading = status === "loading";
  const empty = status === "ready" && rows.length === 0 && emptyMessage;
  let action;
  if (status === "failed") action = "Try again";
  if (status === "ready" && next) action = `Load more ${noun.toLowerCase()}`;
  if (empty && refreshEmpty) action = `Refresh ${noun.toLowerCase()}`;

  // Keep the activated control mounted until the read has a focus destination.
  useEffect(() => {
    if (loading || !pendingLabel) return;
    const destination = pickerRef.current || emptyStatus.current;
    const control = button.current;
    if (status === "ready" && !action && control && control.ownerDocument.activeElement === control &&
        destination && !destination.matches(":disabled")) {
      destination.focus();
    }
    setPendingLabel(null);
  }, [action, loading, pendingLabel, pickerRef, status]);

  if (status !== "ready" && status !== "failed" && !loading) return null;
  const label = action || pendingLabel;
  return <>
    {loading && <p role="status">Loading {noun.toLowerCase()}…</p>}
    {status === "failed" && <p role="alert">{noun} could not be loaded.</p>}
    {empty && <p ref={emptyStatus} role={refreshEmpty ? undefined : "status"}
      tabIndex={refreshEmpty ? undefined : -1}>{emptyMessage}</p>}
    {label && <button ref={button} type="button" className="btn-secondary"
      disabled={disabled} aria-disabled={!action || undefined} onClick={() => {
        if (disabled || !action || pendingLabel) return;
        setPendingLabel(action);
        if (empty) read.reload();
        else read.loadPage();
      }}>{label}</button>}
  </>;
}
