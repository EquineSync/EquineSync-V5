import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn } from "../lib/api";

// Only authenticated metadata is discovered. Each private journal still
// reauthorizes its exact record/version before releasing a working key.
export default function useOwnerUpdateRecoveryContexts(adapter, horseId) {
  const { user } = useAuth();
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const [items, setItems] = useState([]);
  const [error, setError] = useState("");
  const generation = useRef(0);
  useEffect(() => registerRecoveryLifecycle({ seal: () => { generation.current += 1; setItems([]); setError(""); return true; } }), []);
  useEffect(() => {
    const version = ++generation.current;
    (async () => {
      try {
        let after = null; let drafts = [];
        do {
          const { data } = await api.get(`/recovery-drafts?adapter=${adapter}${after ? `&after=${encodeURIComponent(after)}` : ""}`, requestContext);
          if (version !== generation.current) return;
          if (!Array.isArray(data?.drafts)) return;
          drafts.push(...data.drafts);
          after = data.has_more ? data.next_after : null;
        } while (after);
        const rows = [];
        for (const context of drafts) {
          if (horseId && context.subject_id !== horseId) continue;
          const { data } = await api.get(`/owner-updates/${encodeURIComponent(context.record_id)}`, requestContext);
          if (version !== generation.current) return;
          if (data?.updated_at && data.updated_at !== context.source_version) rows.push({ ...data, updated_at: context.source_version, recoveryOnly: true });
        }
        setItems(rows);
      } catch { if (version === generation.current) setError("Retained update receipts could not be checked. Keep any unfinished input and retry this page before sending it again."); }
    })();
    return () => { generation.current += 1; };
  }, [adapter, horseId, requestContext]);
  const remove = useCallback(id => setItems(old => old.filter(row => row.id !== id)), []);
  return { items, error, remove };
}
