import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

// Original input is fetched only on demand and remains in this mounted viewer.
export default function AiOriginalSource({ jobId, source, sourceType, contextKey, authorized = false, locked = false }) {
  const eligible = Boolean(jobId && source?.id && sourceType !== "billing_context" && source?.mime_type === "text/plain" && source?.status === "inline_ready");
  const scope = JSON.stringify([contextKey, jobId, source?.id, source?.sha256, sourceType, authorized, locked, eligible]);
  const currentScope = useRef(scope);
  currentScope.current = scope;
  const epoch = useRef(0);
  const pending = useRef(false);
  const [view, setView] = useState(null);

  useEffect(() => {
    epoch.current += 1; pending.current = false; setView(null);
    return () => { epoch.current += 1; pending.current = false; };
  }, [scope]);

  const currentView = view?.scope === scope ? view : null;
  const available = eligible && authorized && !locked && !currentView?.denied;
  const close = () => {
    epoch.current += 1; pending.current = false; setView(null);
  };
  const open = async () => {
    if (!available || pending.current) return;
    const attempt = ++epoch.current;
    const context = scope;
    const current = () => epoch.current === attempt && currentScope.current === context;
    pending.current = true;
    setView({ scope: context, loading: true });
    try {
      const response = await api.get(`/ai/draft-jobs/${encodeURIComponent(jobId)}/original-source`);
      if (!current()) return;
      const original = response?.data?.source;
      if (!original || original.id !== source.id || original.source_type !== sourceType ||
          original.mime_type !== "text/plain" || original.read_only !== true || original.original !== true ||
          typeof original.text !== "string" || !Number.isInteger(original.byte_size) || original.byte_size < 0 ||
          typeof original.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(original.sha256) ||
          (source.sha256 && original.sha256 !== source.sha256)) {
        setView({ scope: context, message: "The original source could not be verified. Reload the workspace before trying again.", denied: true });
        return;
      }
      setView({ scope: context, text: original.text });
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if ([401, 403, 404].includes(status)) {
        setView({ scope: context, denied: true, message: "Original source access is unavailable. Reload the workspace to check your current access." });
      } else if (status === 409 && error?.response?.data?.detail?.code === "ai_original_source_unavailable") {
        setView({ scope: context, message: "The original text is not available for this draft." });
      } else {
        setView({ scope: context, message: "The original source could not be opened. You can try again." });
      }
    } finally {
      if (current()) pending.current = false;
    }
  };

  if (!eligible || !authorized) return null;
  return <section aria-label="Original source" className="mb-4 rounded-lg border border-equine-cloud p-3 text-[13px]">
    <div className="flex items-center gap-3 flex-wrap">
      <button type="button" className="underline" disabled={!available || currentView?.loading} onClick={open}>View original source</button>
      {(currentView?.loading || typeof currentView?.text === "string") && <button type="button" className="underline" onClick={close}>Close original source</button>}
    </div>
    {locked ? <p role="status" className="mt-2">Original source access is locked. Reload the workspace to check your current access.</p> : <>
      {currentView?.loading && <p role="status" className="mt-2">Opening original source…</p>}
      {currentView?.message && <p role="status" className="mt-2">{currentView.message}</p>}
      {typeof currentView?.text === "string" && <>
        <p className="mt-2 text-equine-inkMuted">Read-only original input. This is source material, not an AI conclusion.</p>
        <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words font-sans" aria-label="Original input text">{currentView.text}</pre>
      </>}
    </>}
  </section>;
}
