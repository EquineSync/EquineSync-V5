// With C47's minor sender policy on, an invitation's send runs after the answer (backend core/invite_holds), so the
// answer always reads "saved" and a real failure only shows once that send has settled. These helpers read that
// settled status from the list, and reload the list once shortly after a send, so a failure is not missed.
import { useCallback, useEffect, useRef } from "react";

export const SETTLE_MS = 4000;
// A send can still be queued at the first read (it reads "saved"), so the list is read once more, later; the same for
// every address (CodeRabbit on #1516; lead ruling, 15 Nov 2026).
export const LATE_MS = 30000;
const FAILED = new Set(["error", "failed"]);

export const lastSendStatus = (invite) => {
  const sends = Array.isArray(invite?.sends) ? invite.sends : [];
  return sends.length ? sends[sends.length - 1]?.status ?? null : null;
};

export const sendFailed = (invite) => FAILED.has(lastSendStatus(invite));

// Two reloads of ``load`` after each send, at SETTLE_MS and LATE_MS; a new send replaces the waiting ones, and leaving
// the page cancels them.
export function useReloadAfterSend(load) {
  const timers = useRef([]);
  const loadRef = useRef(load);
  loadRef.current = load;
  const clear = () => { timers.current.forEach(clearTimeout); timers.current = []; };
  useEffect(() => clear, []);
  return useCallback(() => {
    clear();
    timers.current = [SETTLE_MS, LATE_MS].map(ms => setTimeout(() => { loadRef.current?.(); }, ms));
  }, []);
}
