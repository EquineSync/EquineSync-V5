import React, { useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "./useOperationalRecovery";

export const newProgramKey = () => globalThis.crypto?.randomUUID?.() || `program-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// Keep the exact version, body and request ID together if a reply is lost.
export function useProgramCommand(refresh, onExpiry) {
  const scope = useOperationalContext();
  const pending = useRef(null);
  const inFlight = useRef(false);
  const [status, setStatus] = useState("");
  const send = async () => {
    if (!pending.current || inFlight.current || scope.locked) return;
    const current = scope.capture();
    inFlight.current = true;
    setStatus("saving");
    try {
      const { path, body } = pending.current;
      const { data } = await api.post(path, body, scope.requestConfig);
      if (!current()) return;
      const definition = path.startsWith("/rider-programs");
      const id = definition ? data?.program_id : data?.enrollment_id;
      const version = definition ? data?.revision : data?.version;
      if (typeof id !== "string" || !id || !Number.isSafeInteger(version) || version < 1) {
        setStatus("uncertain");
        return;
      }
      pending.current = null;
      refresh();
    } catch (error) {
      if (!current()) return;
      const code = error?.response?.status;
      if (code === 401) { scope.lock(); onExpiry(); }
      if ([400, 401, 403, 404, 409, 422].includes(code)) pending.current = null;
      setStatus([401, 403, 404].includes(code) ? "refused" : code === 409 ? "stale" : pending.current ? "uncertain" : "invalid");
    } finally {
      inFlight.current = false;
    }
  };
  const save = (path, fields) => {
    if (pending.current || scope.locked || status === "stale") return;
    pending.current = { path, body: { ...fields, request_id: newProgramKey() } };
    send();
  };
  return { save, retry: send, status, refused: scope.locked || status === "refused", blocked: ["saving", "uncertain", "stale"].includes(status) };
}

export function ProgramCommandStatus({ command, refresh }) {
  switch (command.status) {
    case "saving": return <p role="status">Saving…</p>;
    case "uncertain": return <p role="alert">Save unconfirmed. <button type="button" onClick={command.retry}>Retry original save</button></p>;
    case "stale": return <p role="alert">The record changed. <button type="button" onClick={refresh}>Discard pending changes and refresh</button></p>;
    case "invalid": return <p role="alert">Changes were not saved. Check the selected level, step names and required horsemanship categories.</p>;
    default: return null;
  }
}
