import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

// Pages remount when their author/facility changes. This also fences responses
// after forced expiry, when the surrounding account may not have rerendered yet.
export default function useSetupPageScope(user, barn, onLock) {
  const [locked, setLocked] = useState(false);
  const generation = useRef(0), live = useRef(true), sealed = useRef(false);
  const lockRef = useRef(onLock);
  lockRef.current = onLock;
  const config = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barn }), [user?.id, barn]);
  useEffect(() => {
    live.current = true;
    const remove = registerRecoveryLifecycle({ seal: async () => {
      sealed.current = true; generation.current += 1;
      lockRef.current?.(); setLocked(true); return true;
    } });
    return () => { live.current = false; generation.current += 1; remove(); };
  }, []);
  const capture = useCallback(() => generation.current, []);
  const current = useCallback((attempt) => live.current && !sealed.current && attempt === generation.current, []);
  return { config, capture, current, locked };
}
