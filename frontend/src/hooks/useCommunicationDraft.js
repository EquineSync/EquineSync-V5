import { useEffect, useMemo, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn } from "../lib/api";
import useProtectedDraft from "./useProtectedDraft";

// Explicit online commands only. Restoring a pending receipt never replays it.
export default function useCommunicationDraft({ adapter, subjectId, recordId, sourceVersion, form, setForm, emptyForm, command, receiptPath, onSuccess, label, enabled = true, onLock, onError, validate, onLeaveSubmit, lockForm, onRestored, reviewCompletion = false }) {
  const { user } = useAuth();
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const [pendingCreate, setPending] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [epoch, setEpoch] = useState(0);
  const locked = useRef(false);
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  // reviewCompletion: a form that opens a copy listed for review (an unfinished-confirmation card) is told when the
  // copy it opened was already finished on this account, so it can clear the card instead of offering it again (FF-11-R005).
  const recovery = useProtectedDraft({ adapter, subjectId, recordId, sourceVersion, enabled, reviewCompletion,
    value: { form, pendingCreate }, resetToken: epoch, label,
    // onRestored: every restore, at open or of a copy chosen under Review retained copies (FF-28-R010 PR 1).
    onRestore: saved => { setForm({ ...emptyForm, ...saved.form }); setPending(saved.pendingCreate || null); onRestored?.(saved); },
    onLock: () => { generation.current += 1; locked.current = false; setForm(lockForm || emptyForm); setPending(null); setBusy(false); setError(""); onLock?.(); },
    onDiscard: () => { setForm(emptyForm); setPending(null); setError(""); },
    onSubmit: () => onLeaveSubmit ? onLeaveSubmit() : submit(),
  });
  const finish = async (data, current) => {
    await recovery.complete();
    if (!current()) return false;
    setForm(emptyForm); setPending(null); setEpoch(n => n + 1);
    onSuccess?.(data); return true;
  };
  const check = async () => {
    if (locked.current || !pendingCreate?.request_id) return false;
    locked.current = true; setBusy(true); setError("");
    const version = generation.current; const current = () => version === generation.current;
    try {
      const { data } = await api.get(receiptPath(pendingCreate.request_id), requestContext);
      if (!current()) return false;
      if (data?.state === "rejected") {
        await recovery.preserve({ form, pendingCreate: null });
        if (!current()) return false;
        setPending(null); setError(data.message || "The server declined this action. Review the input before submitting again."); return false;
      }
      if (data?.state !== "completed" || !data?.result?.id) throw new Error("The receipt is not available yet. Your input remains held; check again before sending another action.");
      return await finish(data.result, current);
    } catch (e) { if (current()) setError(e.message || "The receipt is not available yet. Your input remains held."); return false; }
    finally { if (current()) { locked.current = false; setBusy(false); } }
  };
  const submit = async () => {
    if (locked.current) return false;
    if (pendingCreate) return check();
    const validation = validate?.();
    if (validation) { setError(validation); return false; }
    locked.current = true; setBusy(true); setError("");
    const version = generation.current; const current = () => version === generation.current;
    try {
      const pending = { request_id: globalThis.crypto?.randomUUID?.() || `command-${Date.now()}-${Math.random().toString(36).slice(2)}`, state: "unknown" };
      await recovery.preserve({ form, pendingCreate: pending });
      if (!current()) return false;
      setPending(pending);
      const { data } = await command(pending.request_id, requestContext);
      if (!current()) return false;
      if (!data?.id) throw new Error("The command receipt was not returned. Check the original action before trying again.");
      return await finish(data, current);
    } catch (e) {
      if (current() && [400, 403, 404, 409, 422].includes(e?.response?.status) && e?.response?.data?.detail?.code !== "command_pending") {
        try {
          await recovery.preserve({ form, pendingCreate: null });
          if (!current()) return false;
          setPending(null);
        } catch { /* Keep the unresolved private marker if clearing it fails. */ }
      }
      if (current()) { onError?.(e); const detail = e?.response?.data?.detail; setError((typeof detail === "string" ? detail : detail?.message) || e.message || "This action needs confirmation. Check its receipt before trying again."); }
      return false;
    } finally { if (current()) { locked.current = false; setBusy(false); } }
  };
  return { recovery, requestContext, pending: Boolean(pendingCreate), busy, error, submit, check };
}
