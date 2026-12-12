import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { GONE, LIST_LIMIT, ROUTE, isServed } from "./disputeWords";

// FF-27-R008: every /disputes route answers 404 while PROVIDER_FEATURES omits
// `disputes` (production). The list read is the probe: nothing about disputes
// shows, and nothing is sent, until it has answered 200 with a list. A refusal
// (402, 403, 404) hides it again; a failed first load says nothing about the
// switch, so it stays hidden; a failed reload after a good one says so.
const HIDDEN = { available: false, items: [], kinds: null, failed: false };

export default function useDisputes() {
  const [state, setState] = useState(HIDDEN);
  const loaded = useRef(false);
  // The step in flight on each case, and the answer it got, kept here rather than in the case
  // view: a view closed and reopened mid-step sees it is still out and cannot send it again.
  const inflight = useRef(new Set());
  const [steps, setSteps] = useState({});
  // List reads, counted as they are sent. A notice that waits for a fresh list (onceRead) keeps the count from when
  // it was set (since), so only a list read sent after it speaks for its case.
  const reads = useRef(0);
  const scope = useOperationalContext(() => {
    loaded.current = false; inflight.current.clear(); setSteps({}); setState(HIDDEN);
  });
  const { capture, requestConfig, locked, user } = scope;

  const load = useCallback(async () => {
    const current = capture();
    reads.current += 1;
    const sent = reads.current;
    try {
      const { data } = await api.get(ROUTE, { ...requestConfig, params: { limit: LIST_LIMIT } });
      if (!current()) return false;
      if (!data || typeof data !== "object" || !Array.isArray(data.items)) throw new Error("Unexpected answer");
      loaded.current = true;
      setState({ available: true, items: data.items.filter(isServed), failed: false,
        kinds: Array.isArray(data.kinds) ? data.kinds : null });
      // The list is every case as the server had it at some moment after this read was sent. A notice that said its
      // case could not be read again carries the words for once it has been (onceRead); a list read sent after that
      // notice was set has read the case again, so the notice stops saying the case may be out of date. One sent
      // before it may have read the case before the refusal, so it changes nothing.
      const waited = (step) => Boolean(step.notice?.onceRead) && step.notice.since < sent;
      setSteps((before) => (Object.values(before).some(waited)
        ? Object.fromEntries(Object.entries(before).map(([id, step]) => [id, waited(step)
          ? { ...step, notice: { ok: step.notice.ok, text: step.notice.onceRead } } : step]))
        : before));
      return true;
    } catch (error) {
      if (!current()) return false;
      const status = error?.response?.status;
      if ([401, 402, 403, 404].includes(status)) { loaded.current = false; setState(HIDDEN); return false; }
      if (loaded.current) setState((before) => ({ ...before, failed: true }));
      return false;
    }
  }, [capture, requestConfig]);

  useEffect(() => { if (!locked) load(); }, [load, locked]);

  // A step's answer is the whole case after the write; put it in place.
  const replace = useCallback((row) => {
    if (!isServed(row)) return;
    setState((before) => ({ ...before, items: before.items.some((item) => item.id === row.id)
      ? before.items.map((item) => (item.id === row.id ? row : item))
      : [row, ...before.items] }));
  }, []);
  const drop = useCallback((id) => {
    setState((before) => ({ ...before, items: before.items.filter((item) => item.id !== id) }));
  }, []);

  // Read one case again (after a 409, the server's own read is what is true now). Answers the case only when it
  // was put in place; GONE when the server says this reader is no longer a party to it, so it left the list; and
  // null when the read failed or answered something that is not a case, so what is shown is as old as before.
  const refresh = useCallback(async (id) => {
    const current = capture();
    try {
      const { data } = await api.get(`${ROUTE}/${id}`, requestConfig);
      if (!current() || !isServed(data)) return null;
      replace(data);
      return data;
    } catch (error) {
      if (!current()) return null;
      if (error?.response?.status === 404) { drop(id); return GONE; }
      return null;
    }
  }, [capture, requestConfig, replace, drop]);

  const claim = useCallback((id) => {
    if (inflight.current.has(id)) return false;
    inflight.current.add(id);
    setSteps((before) => ({ ...before, [id]: { busy: true, notice: null } }));
    return true;
  }, []);
  const settle = useCallback((id, notice) => {
    inflight.current.delete(id);
    const kept = notice?.onceRead ? { ...notice, since: reads.current } : notice;
    setSteps((before) => ({ ...before, [id]: { busy: false, notice: kept } }));
  }, []);

  return {
    ...state, uid: user?.id || null, locked: Boolean(locked),
    load, refresh, replace, drop, capture, requestConfig, steps, claim, settle,
  };
}
