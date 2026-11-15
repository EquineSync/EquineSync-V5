// With C47's minor sender policy on, an invitation's send runs after the answer (backend core/invite_holds), so the
// answer always reads "saved" and a real failure only shows once that send has settled. These helpers read that
// settled status from the list, and reload the list once shortly after a send, so a failure is not missed.
import { useCallback, useEffect, useRef } from "react";

export const SETTLE_MS = 4000;
const FAILED = new Set(["error", "failed"]);

export const lastSendStatus = (invite) => {
  const sends = Array.isArray(invite?.sends) ? invite.sends : [];
  return sends.length ? sends[sends.length - 1]?.status ?? null : null;
};

export const sendFailed = (invite) => FAILED.has(lastSendStatus(invite));

// One reload of ``load`` SETTLE_MS after each send; a new send replaces the waiting one, and leaving the page cancels it.
export function useReloadAfterSend(load) {
  const timer = useRef(null);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => () => clearTimeout(timer.current), []);
  return useCallback(() => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => { loadRef.current?.(); }, SETTLE_MS);
  }, []);
}
