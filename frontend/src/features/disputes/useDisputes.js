import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { GONE, LIST_LIMIT, ROUTE, isServed } from "./disputeWords";

// FF-27-R008: every /disputes route answers 404 while PROVIDER_FEATURES omits
// `disputes` (production). The list read is the probe: nothing about disputes
// shows, and nothing is sent, until it has answered 200 with a list. A refusal
// (402, 403, 404) hides it again; a failed first load says nothing about the
// switch, so it stays hidden (available) with `failed` set, for a screen that knows
// the switch is on some other way; a failed reload after a good one says so.
// listRead: the number of the latest list read that is in place (0: none). A screen that took a stamp at some moment
// compares the two to say, as it draws, whether the list has been read since.
const HIDDEN = { available: false, items: [], kinds: null, failed: false, listRead: 0 };
// Every write to a case raises its version (core/dispute_cases._act, core/invoice_disputes), so of two reads of one
// case the higher version is the newer, whichever answered last.
const newerThan = (shown, row) => Boolean(shown) && shown.version > row.version;

// wanted: false until the screen has a reason to read them; nothing is sent before that.
export default function useDisputes(wanted = true) {
  const [state, setState] = useState(HIDDEN);
  // The step in flight on each case, and the answer it got, kept here rather than in the case
  // view: a view closed and reopened mid-step sees it is still out and cannot send it again.
  const inflight = useRef(new Set());
  const [steps, setSteps] = useState({});
  // Reads, of the list and of one case alike, counted as they are sent. A notice that waits for a read (onceRead)
  // carries the count from when its step's refusal arrived (since, taken by the case view), so only a read sent after
  // that speaks for its case: one sent before it may have read the case before the step it is about.
  const reads = useRef(0);
  // Reads can answer out of order (a list read sent before a step and answered after it). So: a list is put in place
  // only if no list read sent after it already has been (applied); a case keeps its newer version (newerThan); a case
  // a step's, an intake's or a re-read's answer put in place is not removed by a list read that was already out then (placed); and
  // a case the server said this reader is no party to is not put back by one (left). Each stamp is the number of
  // reads sent at that moment, so "sent after" is a larger number.
  const applied = useRef(0);
  const placed = useRef({});
  const left = useRef({});
  const scope = useOperationalContext(() => {
    inflight.current.clear(); setSteps({}); setState(HIDDEN);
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
      if (sent < applied.current) return true;   // a list read sent after this one is already in place
      applied.current = sent;
      const listed = data.items.filter(isServed);
      const kinds = Array.isArray(data.kinds) ? data.kinds : null;
      setState((before) => {
        const shown = new Map(before.items.map((item) => [item.id, item]));
        const rows = listed.filter((row) => !(left.current[row.id] >= sent))
          .map((row) => (newerThan(shown.get(row.id), row) ? shown.get(row.id) : row));
        const brought = new Set(rows.map((row) => row.id));
        const kept = before.items.filter((item) => !brought.has(item.id) && placed.current[item.id] >= sent);
        return { available: true, items: [...kept, ...rows], failed: false, kinds, listRead: sent };
      });
      // The list is every case as the server had it at some moment after this read was sent. A notice that said its
      // case could not be read again carries the words for once it has been (onceRead) and the count of reads (of the
      // list or of one case) sent when its step's refusal arrived (since). A list read sent after that has read the
      // case again, so the notice stops saying the case may be out of date. One sent before it may have read the case
      // before the refusal, so it changes nothing.
      const waited = (step) => Boolean(step.notice?.onceRead) && step.notice.since < sent;
      setSteps((before) => (Object.values(before).some(waited)
        ? Object.fromEntries(Object.entries(before).map(([id, step]) => [id, waited(step)
          ? { ...step, notice: { ok: step.notice.ok, text: step.notice.onceRead } } : step]))
        : before));
      return true;
    } catch (error) {
      if (!current()) return false;
      if (sent < applied.current) return true;   // what is shown was read after this read was sent
      const status = error?.response?.status;
      if ([401, 402, 403, 404].includes(status)) { applied.current = sent; setState(HIDDEN); return false; }
      setState((before) => ({ ...before, failed: true }));
      return false;
    }
  }, [capture, requestConfig]);

  useEffect(() => { if (!locked && wanted) load(); }, [load, locked, wanted]);

  // A step's answer is the whole case after the write; put it in place, unless a newer read of it already is.
  const replace = useCallback((row) => {
    if (!isServed(row)) return;
    placed.current[row.id] = reads.current;
    setState((before) => {
      const shown = before.items.find((item) => item.id === row.id);
      if (newerThan(shown, row)) return before;
      return { ...before, items: shown ? before.items.map((item) => (item.id === row.id ? row : item)) : [row, ...before.items] };
    });
  }, []);
  const drop = useCallback((id) => {
    left.current[id] = reads.current;
    setState((before) => ({ ...before, items: before.items.filter((item) => item.id !== id) }));
  }, []);

  // Read one case again (after a 409, the server's own read is what is true now). Answers the case only when it
  // was put in place; GONE when the server says this reader is no longer a party to it, so it left the list; and
  // null when the read failed or answered something that is not a case, so what is shown is as old as before.
  // A 404 is also what every /disputes route answers while disputes are switched off, so after one the list is read
  // again: if the switch is off, that read is answered 404 too and the section goes (load); if not, the list comes
  // back without this case.
  const refresh = useCallback(async (id) => {
    const current = capture();
    reads.current += 1;
    const sent = reads.current;
    try {
      const { data } = await api.get(`${ROUTE}/${id}`, requestConfig);
      if (!current() || !isServed(data)) return null;
      replace(data);
      // The case has been read again: a notice that waited for a read sent after its stamp says so now (as a list read
      // does in load), which also lifts the case view's hold. A read sent before that stamp changes nothing: it may
      // have read the case before the step the notice is about. A step's own re-read finds no such notice: claim()
      // cleared it.
      setSteps((before) => (before[id]?.notice?.onceRead && before[id].notice.since < sent
        ? { ...before, [id]: { ...before[id], notice: { ok: before[id].notice.ok, text: before[id].notice.onceRead } } }
        : before));
      return data;
    } catch (error) {
      if (!current()) return null;
      if (error?.response?.status === 404) { drop(id); load(); return GONE; }
      return null;
    }
  }, [capture, requestConfig, replace, drop, load]);

  const claim = useCallback((id) => {
    if (inflight.current.has(id)) return false;
    inflight.current.add(id);
    setSteps((before) => ({ ...before, [id]: { busy: true, notice: null } }));
    return true;
  }, []);
  const settle = useCallback((id, notice) => {
    inflight.current.delete(id);
    setSteps((before) => ({ ...before, [id]: { busy: false, notice } }));
  }, []);
  // A form closed with typed text in it by the case moving (a read, or a step that is not the form's own): the case
  // view's words for it, shown with the case's notice until the next step on the case (claim and settle put that
  // step's own state in place).
  const formClosed = useCallback((id, words) => {
    setSteps((before) => ({ ...before, [id]: { busy: false, notice: null, ...before[id], formClosed: words } }));
  }, []);
  // For a notice that waits for a read: the stamp to take when the refusal arrives, and whether a list read sent after
  // that stamp is already in place.
  const stamp = useCallback(() => reads.current, []);
  const readSince = useCallback((since) => applied.current > since, []);

  return {
    ...state, uid: user?.id || null, locked: Boolean(locked),
    load, refresh, replace, drop, capture, requestConfig, steps, claim, settle, stamp, readSince, formClosed,
  };
}
