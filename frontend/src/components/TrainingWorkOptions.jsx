import React, { useEffect, useState } from "react";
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

export function OptionPages({ read, noun, disabled }) {
  if (read.status === "loading") return <p role="status">Loading {noun.toLowerCase()}…</p>;
  if (read.status === "failed") return <div>
    <p role="alert">{noun} could not be loaded.</p>
    <button type="button" className="btn-secondary" disabled={disabled} onClick={read.loadPage}>Try again</button>
  </div>;
  if (read.status === "ready" && read.next) return <button type="button" className="btn-secondary"
    disabled={disabled} onClick={read.loadPage}>Load more {noun.toLowerCase()}</button>;
  return null;
}
